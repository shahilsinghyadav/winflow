"""Session coordinator tying Win32 capture/UIA/input/hooks, audio, drawings, and Freefall brain together."""

from __future__ import annotations

import asyncio
import queue
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal

from freefall.audio.stt import make_stt
from freefall.audio.utterance import clean_transcript, heard_speech, is_stop
from freefall.config import Config

from ..audio.mic import MicRecorder
from ..audio.tts import PCMStreamer, create_speaker
from ..config import WinflowConfig, load_memory, load_routines, log_activity, normalize_live_provider, save_memory, save_routines
from ..credentials import get_api_key, scrub_secrets
from ..win32.capture import ScreenCapturer, pick_private_display
from ..win32.dpi import cursor_position, enumerate_displays
from ..win32.hooks import GlobalInputMonitor
from ..win32.input import WindowsExecutor
from ..win32.launcher import open_target
from ..win32.uia import UIAClient
from ..win32.windows import TargetBinding, enumerate_windows, find_target, foreground_window_info
from .protocol import (
    MEDIA_AUDIO_IN,
    MEDIA_SCREEN_FRAME,
    MEDIA_VOICE_OUT,
    BrainWsClient,
)
from .supervisor import BrainSupervisor, resolve_stt_spec


class _WinflowSTTConfig(Config):
    """Bridges Winflow's Credential Manager API keys into bundled `freefall.audio.stt.make_stt`."""

    def api_key(self, vendor: str) -> str | None:
        return get_api_key(vendor) or super().api_key(vendor)


class SessionController(QObject):
    """Qt-friendly controller bridging the WebSocket session, OS backends, and UI."""

    connection_changed = Signal(str, str)  # status, note
    label_changed = Signal(str, str)  # label, detail
    task_updated = Signal(dict)
    say_received = Signal(str)
    error_received = Signal(str, str)
    confirm_requested = Signal(dict)
    confirm_dismissed = Signal()
    ink_draw_received = Signal(dict)
    draw_command_received = Signal(dict)  # parsed draw/answer/clear/erase payload
    point_received = Signal(float, float, str)
    buddy_preview = Signal(float, float, bool)  # x, y, active
    mic_level_changed = Signal(float)
    listening_changed = Signal(bool)
    live_state_changed = Signal(dict)
    live_transcript_received = Signal(dict)
    routine_candidate = Signal(dict)
    notice_received = Signal(str)
    escape_cleared = Signal()
    session_stopped = Signal(str)

    def __init__(self, cfg: WinflowConfig, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.cfg = cfg
        self.supervisor = BrainSupervisor()
        self.uia = UIAClient()
        self.executor = WindowsExecutor(self.uia)
        self.pcm_player = PCMStreamer()
        self.speaker = None
        self._mic: MicRecorder | None = None
        self._ws: BrainWsClient | None = None
        self._hooks: GlobalInputMonitor | None = None

        self._session_id: str | None = None
        self._target: TargetBinding | None = None
        self._capturer: ScreenCapturer | None = None
        self._capture_thread: threading.Thread | None = None
        self._capture_stop = threading.Event()

        self._active_display = enumerate_displays()[0]
        self._last_frame_size = (self._active_display.width, self._active_display.height)
        self._last_frame_seq = 0
        self._audio_seq = 0
        self._audio_bytes = 0
        self._last_cmd_id: str | None = None
        self._active_task_id: int | str | None = None
        self._last_state_sig: tuple[Any, ...] | None = None
        self._pending_confirm_id: str | None = None
        self._abort_flag = threading.Event()
        self._acting = False
        self._live_on = False
        self._live_pending = False
        self._rearm_blocked = False
        self._voice_local = False
        self._routines_supported = False
        self._cmd_lock = threading.Lock()
        self._user_mic_paused = False
        self._always_listen_enabled = False
        self._mic_speaking = False
        self._task_busy = False
        self._stt_busy = False
        self._queue_gen = 0
        self._queue_lock = threading.Lock()
        self._queued_requests: list[str] = []
        self._utterance_queue: queue.Queue[bytes | None] = queue.Queue()
        self._stt_thread: threading.Thread | None = None
        self._toggled_pause_on_down = False

        self.refresh_speaker()
        self._start_hooks()

    def refresh_speaker(self) -> None:
        if self.speaker is not None:
            self.speaker.stop()
        self.speaker = create_speaker(
            enabled=self.cfg.speak_replies,
            engine=self.cfg.tts_engine,
            voice=self.cfg.tts_voice,
            rate=self.cfg.tts_rate,
            openai_key_fn=lambda: get_api_key("openai"),
            gemini_key_fn=lambda: get_api_key("gemini"),
        )

    def _start_hooks(self) -> None:
        if self._hooks is not None:
            self._hooks.stop()
        self._hooks = GlobalInputMonitor(
            talk_shortcut=self.cfg.talk_shortcut,
            pointer_tolerance=self.cfg.pointer_tolerance,
            on_escape_once=self._on_escape_once,
            on_escape_twice=self._on_escape_twice,
            on_user_takeover=self._on_user_takeover,
            on_talk_down=self._on_talk_hotkey_down,
            on_talk_up=self._on_talk_hotkey_up,
        )
        self._hooks.start()

    def update_hooks_config(self) -> None:
        if self._hooks is not None:
            self._hooks.set_talk_shortcut(self.cfg.talk_shortcut)
            self._hooks.set_pointer_tolerance(self.cfg.pointer_tolerance)

    # ------------------------------------------------------------------ Lifecycle
    def connect_session(self, force_restart_brain: bool = False) -> None:
        self.disconnect_session()
        self.connection_changed.emit("connecting", "Starting Winflow brain...")

        def _worker() -> None:
            ok, err = self.supervisor.ensure_running(self.cfg, force_restart=force_restart_brain)
            if not ok:
                self.connection_changed.emit("unreachable", err or "Cannot start brain")
                return

            target = None
            displays = enumerate_displays()
            disp = displays[0]
            if self.cfg.capture_scope == "app" and self.cfg.private_target_app.strip():
                target = find_target(self.cfg.private_target_app.strip())
                if target is None:
                    self.connection_changed.emit(
                        "unreachable",
                        f'Private mode: "{self.cfg.private_target_app}" is not running with a visible window.',
                    )
                    return
                disp = pick_private_display(target, displays, enumerate_windows())

            self._target = target
            self._active_display = disp
            self._capturer = ScreenCapturer(
                display_id=disp.id,
                target=target,
                excluded_apps=self.cfg.excluded_apps,
            )
            self._ws = BrainWsClient(
                self.cfg.brain_url,
                on_event=self._on_ws_event,
                on_binary=self._on_ws_binary,
                on_state=self._on_ws_state,
            )
            self._ws.start()

        threading.Thread(target=_worker, name="winflow-connect", daemon=True).start()

    @property
    def always_listening_active(self) -> bool:
        return bool(self._always_listen_enabled and self._mic and self._mic.active and not self._live_on)

    def _is_drive_always_on(self) -> bool:
        return self.cfg.mode == "drive" and bool(self.cfg.drive_consent)

    def _should_auto_listen_drive(self) -> bool:
        return (
            self._is_drive_always_on()
            and not self._user_mic_paused
            and not self._live_on
            and not self._live_pending
        )

    def disconnect_session(self) -> None:
        self._capture_stop.set()
        if self._capture_thread and self._capture_thread.is_alive():
            self._capture_thread.join(timeout=1.5)
        self._capture_thread = None
        self._stop_stt_worker()
        was_mic_active = bool(self._mic and self._mic.active)
        if self._mic and self._mic.active:
            self._mic.stop()
        self._always_listen_enabled = False
        self._mic_speaking = False
        self._task_busy = False
        if was_mic_active:
            self.listening_changed.emit(False)
        if self._ws is not None:
            self._ws.stop()
            self._ws = None
        self.executor.release_all()
        self._session_id = None
        self._live_on = False
        self._live_pending = False

    def shutdown(self) -> None:
        self.disconnect_session()
        if self.speaker:
            self.speaker.stop()
        self.pcm_player.stop()
        if self._hooks:
            self._hooks.stop()
        self.supervisor.stop()

    # ------------------------------------------------------------------ Actions from UI
    def _dispatch_text(self, clean: str, *, replay: bool = False, routine_only: bool = False) -> None:
        if not clean or not self._ws or not self._ws.connected:
            return
        self._abort_flag.clear()
        log_activity("IN_PROGRESS", f"Task submitted ({self.cfg.mode}): {clean}")
        px, py = cursor_position()
        payload: dict[str, Any] = {"text": clean, "pointer": {"x": float(px), "y": float(py)}}
        if replay:
            payload["replay"] = True
        if routine_only:
            payload["routine_only"] = True
        self._ws.send_json("input.text.append", payload, session_id=self._session_id)

    def send_text(self, text: str, replay: bool = False, routine_only: bool = False) -> None:
        clean = text.strip()
        if not clean or not self._ws or not self._ws.connected:
            return
        if self._task_busy and not replay and not routine_only and self._is_drive_always_on():
            self._enqueue_request_text(clean)
            return
        self._task_busy = True
        self._dispatch_text(clean, replay=replay, routine_only=routine_only)

    def _on_talk_hotkey_down(self) -> None:
        self._toggled_pause_on_down = False
        if self._mic and self._mic.active and not self._live_on:
            if self.always_listening_active:
                self._user_mic_paused = True
                self._toggled_pause_on_down = True
                self.stop_listening(submit=False)
                return
            # Second tap while hands-free listening: stop and process immediately.
            self.stop_listening(submit=True)
            return
        if self._is_drive_always_on():
            self._user_mic_paused = False
            self._toggled_pause_on_down = True
            self.start_listening(always_on=True)
            return
        self.start_listening(auto_stop_vad=False)

    def _on_talk_hotkey_up(self, held_s: float = 1.0) -> None:
        if self._live_on or self._toggled_pause_on_down:
            self._toggled_pause_on_down = False
            return
        if held_s < 0.32 and self._mic and self._mic.active:
            # Quick tap of talk shortcut: switch seamlessly into hands-free VAD auto-stop mode!
            self._mic.set_auto_stop_vad(True)
            return
        self.stop_listening(submit=True)

    def start_listening(self, auto_stop_vad: bool = True, always_on: bool = False) -> None:
        if not self._ws or not self._ws.connected:
            return
        self._abort_flag.clear()
        self._rearm_blocked = False
        use_always_on = bool(always_on) and not (self._live_on or self._live_pending)
        if not use_always_on and self.speaker:
            self.speaker.stop()
        use_vad = bool(auto_stop_vad) and not use_always_on and not (self._live_on or self._live_pending)
        if self._mic and self._mic.active:
            if getattr(self._mic, "always_on", False) == use_always_on:
                if not use_always_on and self._mic.auto_stop_vad != use_vad:
                    self._mic.set_auto_stop_vad(use_vad)
                return
            self.stop_listening(submit=False)
        self._audio_bytes = 0
        self._always_listen_enabled = use_always_on
        self._mic_speaking = False
        if use_always_on:
            self._ensure_stt_worker()

        def _on_chunk(pcm: bytes) -> None:
            if not self._ws or not self._ws.connected:
                return
            if self._live_on:
                self._audio_seq += 1
                self._ws.send_binary(MEDIA_AUDIO_IN, self._audio_seq, pcm)
                return
            # Cap single turn at 120s @ 24kHz * 2 bytes = 5,760,000 bytes
            if self._audio_bytes >= 24000 * 2 * 120:
                self._on_vad_end(True)
                return
            self._audio_bytes += len(pcm)
            self._audio_seq += 1
            self._ws.send_binary(MEDIA_AUDIO_IN, self._audio_seq, pcm)

        def _should_mute() -> bool:
            sp = self.speaker
            return bool(sp is not None and getattr(sp, "speaking", None) and sp.speaking.is_set())

        self._mic = MicRecorder(
            on_chunk=_on_chunk,
            on_level=self.mic_level_changed.emit,
            on_vad_end=self._on_vad_end,
            device_name=self.cfg.mic_device,
            auto_stop_vad=use_vad,
            always_on=use_always_on,
            on_utterance=self._enqueue_utterance if use_always_on else None,
            mute_check=_should_mute if use_always_on else None,
            on_speech_state=self._on_mic_speech_state if use_always_on else None,
        )
        if self._mic.start():
            if use_always_on:
                log_activity("IN_PROGRESS", "Always-on Drive listening active (queued requests enabled)")
                self.listening_changed.emit(True)
                self.label_changed.emit("Working" if self._task_busy else "Idle", "Always listening")
            else:
                log_activity("IN_PROGRESS", f"Listening started (vad={use_vad})")
                self.listening_changed.emit(True)
                self.label_changed.emit("Listening", "")
        else:
            self._always_listen_enabled = False
            self.error_received.emit("mic_error", self._mic.last_error or "Could not open microphone")

    def _on_vad_end(self, heard_speech_flag: bool) -> None:
        if self._live_on or self._live_pending or self._always_listen_enabled:
            return
        if not heard_speech_flag:
            self.stop_listening(submit=False)
            self.label_changed.emit("Idle", "")
            return
        self.stop_listening(submit=True)

    def stop_listening(self, submit: bool = True) -> None:
        was_always_on = self._always_listen_enabled
        self._always_listen_enabled = False
        self._mic_speaking = False
        if self._mic is not None and self._mic.active:
            self._mic.stop()
            self.listening_changed.emit(False)
            if submit and not was_always_on and self._ws and self._ws.connected and not self._live_on:
                self._abort_flag.clear()
                log_activity("IN_PROGRESS", "Audio captured, sending to brain for transcription/execution")
                px, py = cursor_position()
                self._ws.send_json(
                    "input.audio.end",
                    {"pointer": {"x": float(px), "y": float(py)}},
                    session_id=self._session_id,
                )
            elif not self._live_on:
                log_activity("DONE", "Listening paused" if was_always_on else "Listening cancelled")
                if not self._task_busy:
                    self.label_changed.emit("Idle", "")

    # ------------------------------------------------------------------ Drive Always-On Queue & Combiner
    def _ensure_stt_worker(self) -> None:
        if self._stt_thread and self._stt_thread.is_alive():
            return
        self._stt_thread = threading.Thread(target=self._stt_worker, name="winflow-stt-queue", daemon=True)
        self._stt_thread.start()

    def _clear_pending_requests(self) -> None:
        with self._queue_lock:
            self._queue_gen += 1
            self._queued_requests.clear()
        while True:
            try:
                self._utterance_queue.get_nowait()
            except queue.Empty:
                break

    def _stop_stt_worker(self) -> None:
        self._clear_pending_requests()
        if self._stt_thread and self._stt_thread.is_alive():
            self._utterance_queue.put_nowait(None)
            self._stt_thread.join(timeout=1.5)
        self._stt_thread = None

    def _on_mic_speech_state(self, speaking: bool) -> None:
        self._mic_speaking = speaking
        if not self._always_listen_enabled or self._live_on:
            return
        if speaking:
            self.label_changed.emit("Listening", "Listening (queued)" if self._task_busy else "")
            return
        with self._queue_lock:
            qlen = len(self._queued_requests)
        if self._task_busy:
            self.label_changed.emit("Working", f"Queued ({qlen})" if qlen else "")
        else:
            self.label_changed.emit("Thinking" if qlen else "Idle", "Always listening")
            self._try_flush_queue()

    def _enqueue_utterance(self, pcm: bytes) -> None:
        if not pcm or not self._ws or not self._ws.connected or self._live_on:
            return
        self._utterance_queue.put_nowait(pcm)

    def _transcribe_pcm(self, pcm: bytes, loop: asyncio.AbstractEventLoop | None = None) -> str:
        spec = resolve_stt_spec(self.cfg)
        if not spec:
            raise RuntimeError("No speech-to-text backend configured")
        stt_cfg = _WinflowSTTConfig(stt=spec, stt_language=self.cfg.stt_language.strip())
        if self.cfg.provider == "openai-compatible" and self.cfg.custom_base_url.strip():
            stt_cfg.base_urls["openai-compatible"] = self.cfg.custom_base_url.strip()
        stt = make_stt(spec, stt_cfg)
        if getattr(stt, "key_missing", False) is True:
            vendor = spec.split(":", 1)[0]
            raise RuntimeError(f"Missing API key for speech-to-text ({vendor})")
        coro = stt.transcribe(pcm, 24000)
        if loop is not None:
            return loop.run_until_complete(coro)
        return asyncio.run(coro)

    def _enqueue_request_text(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        with self._queue_lock:
            self._queued_requests.append(clean)
            qlen = len(self._queued_requests)
        log_activity("IN_PROGRESS", f"Queued voice request (#{qlen}): {clean}")
        self._try_flush_queue()

    def _try_flush_queue(self) -> bool:
        combined: str | None = None
        batch_count = 0
        latest_added = ""
        pending_count = 0
        with self._queue_lock:
            if not self._queued_requests:
                return False
            speaking_now = bool(self._mic and getattr(self._mic, "_speech_started", False) and self._always_listen_enabled)
            busy = (
                self._task_busy
                or self._stt_busy
                or not self._utterance_queue.empty()
                or speaking_now
            )
            if not busy and self._ws and self._ws.connected:
                batch = list(self._queued_requests)
                self._queued_requests.clear()
                self._task_busy = True
                batch_count = len(batch)
                combined = batch[0] if batch_count == 1 else "; ".join(batch)
            else:
                pending_count = len(self._queued_requests)
                latest_added = self._queued_requests[-1]

        if combined is not None:
            if batch_count > 1:
                log_activity("IN_PROGRESS", f"Combined {batch_count} queued requests: {combined}")
            self.label_changed.emit("Thinking", combined[:80])
            self._dispatch_text(combined)
            return True

        if pending_count > 0:
            self.notice_received.emit(f"Queued ({pending_count}): {latest_added}")
            if self._task_busy:
                self.label_changed.emit("Working", f"Queued ({pending_count})")
        return False

    def _stt_worker(self) -> None:
        from freefall.providers._http import aclose_all

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            while True:
                pcm = self._utterance_queue.get()
                if pcm is None:
                    break
                if not heard_speech(pcm, 24000):
                    self._try_flush_queue()
                    continue
                with self._queue_lock:
                    gen = self._queue_gen
                    self._stt_busy = True
                try:
                    raw = self._transcribe_pcm(pcm, loop=loop)
                except Exception as exc:
                    with self._queue_lock:
                        self._stt_busy = False
                    if gen == self._queue_gen:
                        msg = scrub_secrets(str(exc))
                        log_activity("ERROR", f"stt_error: {msg}")
                        self.error_received.emit("stt_error", msg)
                    self._try_flush_queue()
                    continue

                text = clean_transcript(raw)
                with self._queue_lock:
                    self._stt_busy = False
                    stale = gen != self._queue_gen
                if stale or not text:
                    self._try_flush_queue()
                    continue
                if is_stop(text):
                    log_activity("STOPPED", f"Voice stop command heard: {text}")
                    self._clear_pending_requests()
                    self.stop_task(keep_listening=self._is_drive_always_on() and not self._user_mic_paused)
                    continue
                self._enqueue_request_text(text)
        finally:
            try:
                loop.run_until_complete(aclose_all())
            except Exception:
                pass
            loop.close()

    def toggle_live(self, enable: bool) -> None:
        if not self._ws or not self._ws.connected:
            return
        if enable:
            if self._voice_local:
                msg = "Live mode is off while local speech-to-text is enabled."
                self._live_pending = False
                self.error_received.emit("live_disabled", msg)
                self.live_state_changed.emit({"on": False, "error": msg})
                return
            if self._mic and self._mic.active:
                self.stop_listening(submit=False)
            self._live_pending = True
            self._rearm_blocked = False
            self._abort_flag.clear()
            live_spec = normalize_live_provider(self.cfg.live_provider)
            log_activity("IN_PROGRESS", f"Starting Live mode ({live_spec})")
            self._ws.send_json(
                "live.start",
                {"provider": live_spec, "speak": bool(self.cfg.speak_replies or True)},
                session_id=self._session_id,
            )
        else:
            self._live_pending = False
            self._live_on = False
            self._rearm_blocked = True
            log_activity("DONE", "Stopping Live mode")
            self.stop_listening(submit=False)
            self._ws.send_json("live.stop", {}, session_id=self._session_id)

    def stop_task(self, task_id: int | str | None = None, *, keep_listening: bool = False) -> None:
        self._abort_flag.set()
        self._rearm_blocked = not keep_listening
        self._live_pending = False
        self._clear_pending_requests()
        if not keep_listening:
            if self._is_drive_always_on():
                self._user_mic_paused = True
            if self._mic and self._mic.active:
                self.stop_listening(submit=False)
        if self._pending_confirm_id:
            self.reply_confirm(self._pending_confirm_id, False)
        released = self.executor.release_all()
        if self.speaker:
            self.speaker.stop()
        self.pcm_player.stop()
        if self._hooks:
            self._hooks.arm_takeover(False)
        tid = task_id if task_id is not None else self._active_task_id
        log_activity("STOPPED", f"Stop requested by user (task_id={tid})")
        if self._ws and self._ws.connected:
            # Always send computer.input.nack so the brain cancels even while still thinking before cmd_id exists.
            self._ws.send_json(
                "computer.input.nack",
                {
                    "scope": "escape",
                    "cmd_ids": [self._last_cmd_id] if self._last_cmd_id else [],
                    "released": released,
                },
                session_id=self._session_id,
            )
            if tid is not None:
                self._ws.send_json("task.dismiss", {"task_id": tid}, session_id=self._session_id)
        self._active_task_id = None
        self._task_busy = False
        self.session_stopped.emit("Stopped")

    def reply_confirm(self, confirm_id: str, approved: bool) -> None:
        self._pending_confirm_id = None
        self.confirm_dismissed.emit()
        if self._ws and self._ws.connected:
            self._ws.send_json(
                "confirm.reply",
                {"confirm_id": confirm_id, "approved": bool(approved)},
                session_id=self._session_id,
            )

    def send_draw_event(self, kind: str, ids: list[str] | None = None, by: str = "user") -> None:
        if not self._ws or not self._ws.connected or not self.cfg.drawing_on:
            return
        payload: dict[str, Any] = {"kind": kind, "by": by}
        if ids:
            payload["ids"] = ids[:32]
        self._ws.send_json("draw.event", payload, session_id=self._session_id)

    def insert_answer(self, text: str) -> None:
        if self._ws and self._ws.connected and text.strip():
            self._ws.send_json("answer.insert", {"text": text.strip()[:2000]}, session_id=self._session_id)

    def push_routines(self) -> None:
        if self._ws and self._ws.connected and self._routines_supported:
            self._ws.send_json("routines.set", {"routines": load_routines()}, session_id=self._session_id)

    def push_memory(self) -> None:
        if self._ws and self._ws.connected:
            parts: list[str] = []
            if self.cfg.jarvis_persona:
                parts.append(
                    "Assistant persona: Respond like J.A.R.V.I.S. — calm, crisp, proactive, and concise. "
                    "Use brief natural spoken `say` lines to confirm actions or report answers."
                )
            if self.cfg.memory_enabled:
                mem = load_memory().strip()
                if mem:
                    parts.append(mem)
            txt = "\n\n".join(parts)[:2000]
            self._ws.send_json("memory.set", {"text": txt}, session_id=self._session_id)

    # ------------------------------------------------------------------ Hooks callbacks
    def _on_escape_once(self) -> None:
        self._rearm_blocked = True
        if self.speaker:
            self.speaker.stop()
        if self._mic and self._mic.active and not self._live_on:
            self.stop_listening(submit=False)
        if self._pending_confirm_id:
            self.reply_confirm(self._pending_confirm_id, False)
        self.escape_cleared.emit()

    def _on_escape_twice(self) -> None:
        self._abort_flag.set()
        self._rearm_blocked = True
        self._live_pending = False
        self._clear_pending_requests()
        self._task_busy = False
        if self._is_drive_always_on():
            self._user_mic_paused = True
        if self._mic and self._mic.active:
            self.stop_listening(submit=False)
        if self._pending_confirm_id:
            self.reply_confirm(self._pending_confirm_id, False)
        released = self.executor.release_all()
        if self.speaker:
            self.speaker.stop()
        self.pcm_player.stop()
        if self._hooks:
            self._hooks.arm_takeover(False)
        if self._ws and self._ws.connected:
            self._ws.send_json(
                "computer.input.nack",
                {
                    "scope": "escape",
                    "cmd_ids": [self._last_cmd_id] if self._last_cmd_id else [],
                    "released": released,
                },
                session_id=self._session_id,
            )
        self.session_stopped.emit("Stopped (Esc pressed twice)")

    def _on_user_takeover(self) -> None:
        if self.cfg.mode in ("background", "guide"):
            return
        self._abort_flag.set()
        self._clear_pending_requests()
        self._task_busy = False
        released = self.executor.release_all()
        if self._ws and self._ws.connected:
            self._ws.send_json(
                "computer.input.nack",
                {
                    "scope": "user-input",
                    "cmd_ids": [self._last_cmd_id] if self._last_cmd_id else [],
                    "released": released,
                },
                session_id=self._session_id,
            )
        self.session_stopped.emit("Paused (user took over)")

    # ------------------------------------------------------------------ WS Event handlers
    def _on_ws_state(self, state: str, note: str | None) -> None:
        if state == "connected":
            self._send_session_create()
        elif state in ("unreachable", "off"):
            self._capture_stop.set()
            self.connection_changed.emit(state, scrub_secrets(note or ""))
        else:
            self.connection_changed.emit(state, note or "")

    def _send_session_create(self) -> None:
        assert self._ws is not None
        displays = [d.to_protocol() for d in enumerate_displays()]
        modes = ["dry-run", "background", "guide"]
        if self.cfg.drive_consent:
            modes.append("drive")
        mode = self.cfg.mode if self.cfg.mode in modes else "dry-run"
        caps = ["ax.query", "ax.elements", "live", "voice.out", "routines"]
        if self.cfg.drawing_on:
            caps.append("draw")
            if self.cfg.drawings_visible and self.cfg.capture_scope == "screen":
                caps.append("draw.visible")
        backend = {"dry-run": "dry-run", "background": "uia", "drive": "sendinput", "guide": "guide"}.get(mode, "dry-run")
        payload: dict[str, Any] = {
            "client": "Winflow/0.1",
            "platform": "windows",
            "displays": displays,
            "modes": modes,
            "mode": mode,
            "input_backend": backend,
            "capture": "app" if self._target is not None else "screen",
            "target_app": self._target.exe_name if self._target else None,
            "capabilities": caps,
            "drive_consent": bool(self.cfg.drive_consent),
            "confirmations": bool(self.cfg.confirm_risky),
            "app_notes": bool(self.cfg.app_notes_enabled),
        }
        if self.supervisor.owner_token:
            payload["owner_token"] = self.supervisor.owner_token
        self._ws.send_json("session.create", payload)

    def _on_ws_binary(self, kind: int, _ts: float, _seq: int, payload: bytes) -> None:
        if kind == MEDIA_VOICE_OUT and (self.cfg.speak_replies or self._live_on):
            self.pcm_player.write(payload)

    def _on_ws_event(self, env: dict[str, Any]) -> None:
        kind = env.get("type")
        data = env.get("data") or {}
        if kind == "session.created":
            self._session_id = env.get("session") or data.get("session")
            self._voice_local = bool(data.get("voice_local", False))
            self._routines_supported = bool(data.get("routines", False))
            self._task_busy = False
            self._user_mic_paused = False
            self.connection_changed.emit("connected", "")
            self.push_routines()
            self.push_memory()
            self._start_capture_loop()
            if self._should_auto_listen_drive():
                self.start_listening(always_on=True)
            return

        if kind == "computer.label.updated":
            lbl = str(data.get("label", "Idle"))
            detail = str(data.get("detail", ""))
            if self._always_listen_enabled and lbl == "Listening" and not self._mic_speaking and not self._task_busy:
                lbl = "Idle"
                detail = "Always listening"
            self.label_changed.emit(lbl, detail)
            return

        if kind == "computer.safety.started":
            tgt = data.get("target")
            if isinstance(tgt, dict) and "x" in tgt and "y" in tgt:
                sx, sy = self._frame_to_screen_pt(float(tgt["x"]), float(tgt["y"]))
                self.buddy_preview.emit(float(sx), float(sy), True)
            return

        if kind == "computer.safety.finished":
            if data.get("outcome") == "block" or data.get("withdrawn"):
                self.buddy_preview.emit(0.0, 0.0, False)
            return

        if kind == "confirm.request":
            cid = str(data.get("confirm_id", ""))
            self._pending_confirm_id = cid
            self.confirm_requested.emit(data)
            return

        if kind == "say":
            text = str(data.get("text", "")).strip()
            if text:
                self.say_received.emit(text)
                if self.speaker is not None:
                    self.speaker.speak(text)
            return

        if kind == "ink.draw":
            self.ink_draw_received.emit(data)
            return

        if kind == "task.updated":
            self.task_updated.emit(data)
            state = data.get("state")
            title = data.get("title", "")
            notes = data.get("notes") or []
            last_note = notes[-1] if isinstance(notes, list) and notes else str(notes or "")
            if state in ("active", "queued"):
                self._active_task_id = data.get("task_id")
                self._task_busy = True
                log_activity("IN_PROGRESS", f"Task #{self._active_task_id} ({state}): {title}" + (f" — {last_note}" if last_note else ""))
            else:
                self._active_task_id = None
                self._task_busy = False
                log_activity(str(state).upper() or "DONE", f"Task ({state}): {title}" + (f" — {last_note}" if last_note else ""))
            if state == "done" and isinstance(data.get("routine"), dict):
                self.routine_candidate.emit(data["routine"])
            if state not in ("active", "queued"):
                flushed = self._try_flush_queue()
                if not flushed and self.always_listening_active and not self._mic_speaking:
                    self.label_changed.emit("Idle", "Always listening")
            if state in ("done", "stopped") and (
                self.cfg.jarvis_continuous
                and not self._live_on
                and not self._live_pending
                and not self._rearm_blocked
                and not self._abort_flag.is_set()
                and not self._always_listen_enabled
                and not self._should_auto_listen_drive()
            ):
                threading.Thread(target=self._rearm_jarvis_mic, daemon=True).start()
            return

        if kind == "error":
            code = str(data.get("code", "error"))
            msg = scrub_secrets(str(data.get("message", "")))
            log_activity("ERROR", f"{code}: {msg}")
            if self._active_task_id is None:
                if code in ("key", "auth", "mode"):
                    self._clear_pending_requests()
                    self._task_busy = False
                elif "busy" not in msg.lower():
                    self._task_busy = False
                    self._try_flush_queue()
            self.error_received.emit(code, msg)
            if (
                code == "audio"
                and "no speech" in msg.lower()
                and self.cfg.jarvis_continuous
                and not self._live_on
                and not self._live_pending
                and not self._rearm_blocked
                and not self._abort_flag.is_set()
                and not self._always_listen_enabled
                and not self._should_auto_listen_drive()
            ):
                threading.Thread(target=self._rearm_jarvis_mic, daemon=True).start()
            return

        if kind == "live.state":
            self._live_pending = False
            self._live_on = bool(data.get("on", False))
            self.live_state_changed.emit(data)
            if self._live_on:
                self.start_listening(auto_stop_vad=False)
            else:
                if self._mic and self._mic.active:
                    self.stop_listening(submit=False)
                if self._should_auto_listen_drive():
                    self.start_listening(always_on=True)
            return

        if kind == "live.transcript":
            self.live_transcript_received.emit(data)
            return

        if kind == "ax.query":
            threading.Thread(
                target=self._handle_ax_query,
                args=(str(data.get("query_id", "")),),
                daemon=True,
            ).start()
            return

        if kind == "computer.commands":
            cmds = data.get("cmds") or []
            threading.Thread(target=self._handle_commands, args=(cmds,), daemon=True).start()
            return

    def _rearm_jarvis_mic(self) -> None:
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if self._abort_flag.is_set() or self._rearm_blocked or self._live_on or self._live_pending or not self._ws or not self._ws.connected:
                return
            sp = self.speaker
            if sp is None or not getattr(sp, "speaking", None) or not sp.speaking.is_set():
                break
            time.sleep(0.1)
        time.sleep(0.35)
        if (
            not self._abort_flag.is_set()
            and not self._rearm_blocked
            and not self._live_on
            and not self._live_pending
            and self._ws
            and self._ws.connected
        ):
            self.start_listening(auto_stop_vad=True)

    def _frame_to_screen_pt(self, fx: float, fy: float) -> tuple[int, int]:
        d = self._active_display
        fw, fh = max(1, self._last_frame_size[0]), max(1, self._last_frame_size[1])
        return d.left + int(round(fx * d.width / float(fw))), d.top + int(round(fy * d.height / float(fh)))

    def _handle_ax_query(self, query_id: str) -> None:
        if not self._ws or not self._ws.connected:
            return
        d = self._active_display
        _tbl, elements, _trunc, _unchanged = self.uia.read_elements(
            self._target,
            frame_origin=(d.left, d.top),
            frame_size=self._last_frame_size,
            display_size=(d.width, d.height),
        )
        app_name = self._target.exe_name if self._target else foreground_window_info()[2] or None
        self._ws.send_json(
            "ax.result",
            {
                "query_id": query_id,
                "app": app_name,
                "elements": elements,
                "frame": list(self._last_frame_size),
            },
            session_id=self._session_id,
        )

    def _handle_commands(self, cmds: list[dict[str, Any]]) -> None:
        from freefall.commands import Command, parse_line
        from freefall import draw as ff_draw

        with self._cmd_lock:
            results: list[dict[str, Any]] = []
            mode = self.cfg.mode
            takeover_armed = mode in ("drive", "dry-run")
            if self._hooks and takeover_armed:
                self._hooks.arm_takeover(True)
            try:
                for item in cmds:
                    if self._abort_flag.is_set():
                        break
                    cmd_id = str(item.get("cmd_id", ""))
                    line = str(item.get("line", ""))
                    self._last_cmd_id = cmd_id
                    cmd_mode = str(item.get("mode") or mode)
                    el_ref = item.get("element")
                    el_map = None
                    if isinstance(el_ref, dict) and "n" in el_ref:
                        nv = int(el_ref["n"])
                        pair = self.uia.get_element(nv)
                        el_map = {nv: pair[0].to_protocol() if pair else {"n": nv, "role": "element", "x": 0, "y": 0, "w": 1, "h": 1}}
                    parsed = parse_line(line, elements=el_map)
                    if not isinstance(parsed, Command):
                        parsed = None

                    # Move companion visually to target if present
                    tgt = item.get("target")
                    if isinstance(tgt, dict) and "x" in tgt and "y" in tgt:
                        sx, sy = self._frame_to_screen_pt(float(tgt["x"]), float(tgt["y"]))
                        self.buddy_preview.emit(float(sx), float(sy), True)

                    # Draw & point lines -> overlay
                    if parsed and (parsed.verb in ff_draw.ALL_DRAW_VERBS or parsed.verb in ("point_at", "el_point")):
                        if parsed.verb in ("point_at", "el_point"):
                            sx, sy = (
                                self._frame_to_screen_pt(float(tgt["x"]), float(tgt["y"]))
                                if isinstance(tgt, dict)
                                else cursor_position()
                            )
                            self.point_received.emit(float(sx), float(sy), str(parsed.args.get("label", "")))
                            results.append(
                                {
                                    "cmd_id": cmd_id,
                                    "ok": True,
                                    "at": self._ws.clock_ts() if self._ws else 0.0,
                                    "observed": {"via": "overlay"},
                                }
                            )
                            continue
                        if not self.cfg.drawing_on:
                            results.append(
                                {
                                    "cmd_id": cmd_id,
                                    "ok": False,
                                    "at": self._ws.clock_ts() if self._ws else 0.0,
                                    "error": "draw_paused",
                                }
                            )
                            continue
                        self.draw_command_received.emit(
                            {
                                "line": line,
                                "verb": parsed.verb,
                                "args": parsed.args,
                                "element": item.get("element"),
                                "display": {
                                    "left": self._active_display.left,
                                    "top": self._active_display.top,
                                    "width": self._active_display.width,
                                    "height": self._active_display.height,
                                },
                                "frame_size": list(self._last_frame_size),
                                "password_rects": self.uia.password_rects,
                            }
                        )
                        results.append(
                            {
                                "cmd_id": cmd_id,
                                "ok": True,
                                "at": self._ws.clock_ts() if self._ws else 0.0,
                                "observed": {"via": "overlay"},
                            }
                        )
                        continue

                    ok, obs, err = self.executor.execute(
                        line=line,
                        mode=cmd_mode,
                        frame_size=self._last_frame_size,
                        display=self._active_display,
                        target=self._target,
                        element_ref=item.get("element"),
                        image_payload=item.get("image"),
                        ax_only=bool(item.get("ax_only", False)),
                        abort_check=self._abort_flag.is_set,
                        open_handler=open_target,
                    )
                    res: dict[str, Any] = {
                        "cmd_id": cmd_id,
                        "ok": ok,
                        "at": self._ws.clock_ts() if self._ws else 0.0,
                    }
                    if obs:
                        res["observed"] = obs
                    if err:
                        res["error"] = err
                    log_activity("CMD_OK" if ok else "CMD_FAIL", f"{line} ({cmd_mode}) -> ok={ok}" + (f" err={err}" if err else ""))
                    results.append(res)
                    if self.cfg.speed < 0.4:
                        time.sleep(0.18)
            finally:
                if self._hooks:
                    self._hooks.arm_takeover(False)
            if results and self._ws and self._ws.connected:
                self._ws.send_json("computer.command.results", {"results": results}, session_id=self._session_id)

    # ------------------------------------------------------------------ Capture loop
    def _start_capture_loop(self) -> None:
        self._capture_stop.clear()
        if self._capture_thread and self._capture_thread.is_alive():
            return
        self._capture_thread = threading.Thread(target=self._capture_loop, name="winflow-capture", daemon=True)
        self._capture_thread.start()

    def _capture_loop(self) -> None:
        assert self._capturer is not None
        first = True
        while not self._capture_stop.is_set():
            if self._ws is None or not self._ws.connected:
                break
            frame = self._capturer.capture(force=first, start_monotonic=self._ws.session_t0)
            if frame is not None:
                first = False
                self._last_frame_size = (frame.width, frame.height)
                self._last_frame_seq = frame.seq
                meta: dict[str, Any] = {
                    "seq": frame.seq,
                    "width": frame.width,
                    "height": frame.height,
                    "display": frame.display,
                    "scale": frame.scale,
                    "windows": frame.windows,
                    "captured": frame.captured_ts,
                }
                if frame.region:
                    meta["region"] = list(frame.region)
                # Send binary frame first so it is in the brain's ring before media.frame.meta arrives.
                self._ws.send_binary(MEDIA_SCREEN_FRAME, frame.seq, frame.jpeg, ts=self._ws.clock_ts())
                self._ws.send_json("media.frame.meta", meta, session_id=self._session_id)

                # Protocol rule: ax.elements is only valid when bound to a target app (Private mode).
                if self._target is not None:
                    d = self._active_display
                    tbl, elems, trunc, unchanged = self.uia.read_elements(
                        self._target,
                        frame_origin=(d.left, d.top),
                        frame_size=(frame.width, frame.height),
                        display_size=(d.width, d.height),
                    )
                    ax_payload: dict[str, Any] = {
                        "table": tbl,
                        "frame_seq": frame.seq,
                        "frame": [frame.width, frame.height],
                    }
                    if unchanged:
                        ax_payload["unchanged"] = True
                    else:
                        ax_payload["elements"] = elems
                        if trunc:
                            ax_payload["truncated"] = True
                    self._ws.send_json("ax.elements", ax_payload, session_id=self._session_id)

            # Update client.state on change
            self._emit_client_state()
            time.sleep(0.9 if self._live_on else 0.16)

    def _emit_client_state(self) -> None:
        if not self._ws or not self._ws.connected:
            return
        px, py = cursor_position()
        _hwnd, fg_pid, fg_exe = foreground_window_info()
        if self._target is not None:
            frontmost = self._target.exe_name if fg_pid == self._target.pid else None
        else:
            frontmost = fg_exe or None
        held = self.executor.held_names()
        focus = self.uia.read_focused(self._target, after_cmd=self._last_cmd_id)
        focus_sig = (focus.get("role"), focus.get("title"), focus.get("after_cmd")) if focus else None
        sig = (tuple(held), frontmost, px // 4, py // 4, self.cfg.drive_consent, focus_sig)
        if sig == self._last_state_sig:
            return
        self._last_state_sig = sig
        payload: dict[str, Any] = {
            "held": held,
            "frontmost_app": frontmost,
            "pointer": {"x": float(px), "y": float(py)},
            "drive_consent": bool(self.cfg.drive_consent),
        }
        if focus:
            payload["ax_focus"] = focus
        self._ws.send_json("client.state", payload, session_id=self._session_id)
