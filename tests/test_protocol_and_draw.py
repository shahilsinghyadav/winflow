"""Tests for Winflow protocol framing, Guide mode safety, and overlay draw rules."""

from __future__ import annotations

import json
import sys

from PySide6.QtWidgets import QApplication

from winflow.brain.protocol import decode_media_frame, encode_media_frame, make_envelope
from winflow.win32.dpi import enumerate_displays
from winflow.win32.input import WindowsExecutor
from winflow.win32.uia import UIAClient


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


def test_media_frame_header_roundtrip() -> None:
    payload = b"\xff\xd8\xff\xe0jpegdata"
    raw = encode_media_frame(1, 12.5, 42, payload)
    assert len(raw) == 13 + len(payload)
    decoded = decode_media_frame(raw)
    assert decoded == (1, 12.5, 42, payload)


def test_envelope_json_shape() -> None:
    txt = make_envelope("input.text.append", {"text": "hello"}, msg_id="m1", session_id="s1", ts=1.25)
    parsed = json.loads(txt)
    assert parsed == {"type": "input.text.append", "id": "m1", "session": "s1", "ts": 1.25, "data": {"text": "hello"}}


def test_guide_mode_refuses_mutating_commands() -> None:
    ex = WindowsExecutor(UIAClient())
    disp = enumerate_displays()[0]
    ok, _obs, err = ex.execute("click 100 100", "guide", (1920, 1080), disp, target=None)
    assert ok is False
    assert err and "guide_mode" in err

    ok_open, _obs2, err2 = ex.execute('open "Notepad"', "guide", (1920, 1080), disp, target=None)
    assert ok_open is False
    assert err2 and "guide_mode" in err2

    ok_say, obs_say, _ = ex.execute('say "Click here"', "guide", (1920, 1080), disp, target=None)
    assert ok_say is True
    assert obs_say["via"] == "noop"


def test_overlay_password_field_exclusion() -> None:
    _qapp()
    from winflow.ui.overlay import OverlayController

    events: list[tuple[str, list[str] | None]] = []
    ov = OverlayController(
        on_confirm=lambda _c, _a: None,
        on_draw_event=lambda k, ids: events.append((k, ids)),
        on_answer_insert=lambda _t: None,
    )
    try:
        # Box overlapping password rect at (100, 100, 200, 30) must be skipped
        ov.handle_draw_command(
            {
                "verb": "box",
                "args": {"x": 110, "y": 105, "w": 80, "h": 20},
                "display": {"left": 0, "top": 0, "width": 1920, "height": 1080},
                "frame_size": [1920, 1080],
                "password_rects": [(100, 100, 200, 30)],
            }
        )
        assert len(ov.drawings) == 0

        # Box outside password rect should be drawn
        ov.handle_draw_command(
            {
                "verb": "box",
                "args": {"x": 500, "y": 500, "w": 80, "h": 30, "id": "safe_box"},
                "display": {"left": 0, "top": 0, "width": 1920, "height": 1080},
                "frame_size": [1920, 1080],
                "password_rects": [(100, 100, 200, 30)],
            }
        )
        assert len(ov.drawings) == 1
        assert ov.drawings[0].name == "safe_box"

        ov.clear_drawings(by_user=True)
        assert len(ov.drawings) == 0
        assert events[-1] == ("cleared", ["safe_box"])

        # Siri layover fades in during Listening and responding (say / Thinking)
        from PySide6.QtGui import QGuiApplication

        prim = QGuiApplication.primaryScreen()
        if prim is not None:
            assert ov.canvases[0].geometry() == prim.geometry()

        ov.set_state("Listening")
        ov.mic_level = 0.7
        for _ in range(12):
            ov._tick()
        assert ov.siri_alpha > 0.5
        for c in ov.canvases:
            c.repaint()

        ov.set_state("Idle")
        ov.show_bubble("Opening Notepad now", 3.0)
        ov._tick()
        assert ov.siri_alpha > 0.4
    finally:
        ov.shutdown()


def test_stop_task_sends_nack_and_dismiss_even_before_cmd_id() -> None:
    _qapp()
    from winflow.brain.session import SessionController
    from winflow.config import WinflowConfig

    class FakeWs:
        connected = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, dict]] = []

        def send_json(self, kind: str, data: dict, session_id: str | None = None) -> str:
            self.sent.append((kind, data))
            return "1"

        def stop(self) -> None:
            self.connected = False

    ctrl = SessionController(WinflowConfig())
    try:
        ws = FakeWs()
        ctrl._ws = ws  # type: ignore[assignment]
        ctrl._session_id = "s_test"
        ctrl._on_ws_event({"type": "task.updated", "data": {"task_id": 5, "state": "active", "title": "test", "notes": []}})
        assert ctrl._active_task_id == 5

        errors: list[tuple[str, str]] = []
        ctrl.error_received.connect(lambda c, m: errors.append((c, m)))
        ctrl._on_ws_event({"type": "error", "data": {"code": "bad", "message": "oops"}})
        assert errors == [("bad", "oops")]

        # Stop while _last_cmd_id is still None (brain still thinking)
        ctrl.stop_task()
        kinds = [k for k, _ in ws.sent]
        assert "computer.input.nack" in kinds
        assert "task.dismiss" in kinds
        assert ctrl._active_task_id is None
    finally:
        ctrl.shutdown()


def test_windows_executor_press_reads_keys_list_and_confirm_pill_clamps(monkeypatch) -> None:
    _qapp()
    from PySide6.QtGui import QGuiApplication
    from winflow.ui.overlay import ConfirmationPillWindow

    posted: list[tuple[int, int, int]] = []
    sent_vks: list[tuple[int, int]] = []

    class DummyUser32:
        def PostMessageW(self, hwnd, msg, wparam, lparam):
            posted.append((int(msg), int(wparam), int(lparam)))
            return 1

    ex = WindowsExecutor(UIAClient())
    ex._user32 = DummyUser32()  # type: ignore[assignment]
    monkeypatch.setattr(ex, "_resolve_bg_hwnd", lambda _t: 12345)
    monkeypatch.setattr(ex, "_resolve_bg_focus_child", lambda h: h)
    monkeypatch.setattr(ex, "_verify_drive_target", lambda *_a: None)
    monkeypatch.setattr(ex, "_user_holds_modifier", lambda: False)
    monkeypatch.setattr(ex, "_send_inputs", lambda items: sent_vks.extend((int(i.ki.wVk), int(i.ki.dwFlags)) for i in items))

    disp = enumerate_displays()[0]
    ok_ret, obs_ret, err_ret = ex.execute("press return", "background", (1920, 1080), disp, target=None)
    assert ok_ret is True and err_ret is None and obs_ret["via"] == "pid-events"
    assert [w for _, w, _ in posted] == [0x0D, 0x0D]

    ok_bg_combo, _, err_bg_combo = ex.execute("press ctrl+l", "background", (1920, 1080), disp, target=None)
    assert ok_bg_combo is False and err_bg_combo == "background_focus"

    ok_drv, _, err_drv = ex.execute("press ctrl+l", "drive", (1920, 1080), disp, target=None)
    assert ok_drv is True and err_drv is None
    assert [vk for vk, _ in sent_vks] == [0xA2, 0x4C, 0x4C, 0xA2]

    # Confirmation pill near bottom-right corner must remain inside screen work area
    pill = ConfirmationPillWindow()
    try:
        prim = QGuiApplication.primaryScreen()
        geo = prim.availableGeometry() if prim else None
        if geo is not None:
            pill.show_request("c1", "Press Return", 10.0, pos=(geo.right(), geo.bottom()))
            assert pill.x() >= geo.x()
            assert pill.y() >= geo.y()
            assert pill.x() + pill.width() <= geo.x() + geo.width()
            assert pill.y() + pill.height() <= geo.y() + geo.height()
    finally:
        pill.dismiss()
        pill.close()


def test_live_toggle_waits_for_live_state_and_keeps_vad_off(monkeypatch) -> None:
    _qapp()
    from winflow.brain.session import SessionController
    from winflow.config import WinflowConfig

    created_vads: list[bool] = []

    class FakeMic:
        active = True

        def __init__(self, on_chunk, on_level=None, on_vad_end=None, device_name="", auto_stop_vad=False, **_kw):
            self.auto_stop_vad = auto_stop_vad
            created_vads.append(bool(auto_stop_vad))

        def start(self):
            self.active = True
            return True

        def stop(self):
            self.active = False

        def set_auto_stop_vad(self, enabled: bool):
            self.auto_stop_vad = enabled

    class FakeWs:
        connected = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, dict]] = []

        def send_json(self, kind: str, data: dict, session_id: str | None = None) -> str:
            self.sent.append((kind, data))
            return "1"

        def stop(self) -> None:
            self.connected = False

    monkeypatch.setattr("winflow.brain.session.MicRecorder", FakeMic)
    ctrl = SessionController(WinflowConfig(live_provider="gemini-live:gemini-2.5-flash-native-audio-preview"))
    try:
        ws = FakeWs()
        ctrl._ws = ws  # type: ignore[assignment]
        ctrl._session_id = "s_live"

        # Enable Live: sends normalized model ID and waits for live.state before starting mic
        ctrl.toggle_live(True)
        assert ctrl._live_pending is True
        assert created_vads == []
        live_msgs = [d for k, d in ws.sent if k == "live.start"]
        assert live_msgs[-1]["provider"] == "gemini-live:gemini-2.5-flash-native-audio-preview-12-2025"

        # When live.state(on=True) arrives, mic starts with auto_stop_vad=False
        ctrl._on_ws_event({"type": "live.state", "data": {"on": True}})
        assert ctrl._live_on is True and ctrl._live_pending is False
        assert created_vads == [False]
    finally:
        ctrl.shutdown()


def test_client_state_emits_when_ax_focus_changes_without_pointer_move(monkeypatch) -> None:
    _qapp()
    from winflow.brain.session import SessionController
    from winflow.config import WinflowConfig

    class FakeWs:
        connected = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, dict]] = []

        def send_json(self, kind: str, data: dict, session_id: str | None = None) -> str:
            self.sent.append((kind, data))
            return "1"

        def stop(self) -> None:
            self.connected = False

    monkeypatch.setattr("winflow.brain.session.cursor_position", lambda: (500, 500))
    monkeypatch.setattr("winflow.brain.session.foreground_window_info", lambda: (1, 99, "chrome"))
    focus_seq = iter(
        [
            {"role": "button", "title": "Compose"},
            {"role": "textfield", "title": "To", "after_cmd": "c_000000000001"},
        ]
    )
    ctrl = SessionController(WinflowConfig())
    try:
        ws = FakeWs()
        ctrl._ws = ws  # type: ignore[assignment]
        ctrl._session_id = "s_focus"
        monkeypatch.setattr(ctrl.uia, "read_focused", lambda *_a, **_kw: next(focus_seq))

        ctrl._emit_client_state()
        ctrl._last_cmd_id = "c_000000000001"
        ctrl._emit_client_state()

        states = [d for k, d in ws.sent if k == "client.state"]
        assert len(states) == 2
        assert states[0]["ax_focus"]["title"] == "Compose"
        assert states[1]["ax_focus"]["title"] == "To"
        assert states[1]["ax_focus"]["after_cmd"] == "c_000000000001"
    finally:
        ctrl.shutdown()


def test_drive_always_on_auto_starts_and_combines_queued_requests(tmp_path, monkeypatch) -> None:
    import math
    import struct
    import time
    from winflow.audio.mic import SAMPLE_RATE
    from winflow.brain.session import SessionController
    from winflow.config import WinflowConfig

    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    _qapp()

    created_mics: list[FakeAlwaysMic] = []

    class FakeAlwaysMic:
        def __init__(self, on_chunk, **kw):
            self.always_on = bool(kw.get("always_on", False))
            self.auto_stop_vad = bool(kw.get("auto_stop_vad", False))
            self.on_utterance = kw.get("on_utterance")
            self.mute_check = kw.get("mute_check")
            self.on_speech_state = kw.get("on_speech_state")
            self._speech_started = False
            self.active = False
            created_mics.append(self)

        def start(self) -> bool:
            self.active = True
            return True

        def stop(self) -> None:
            self.active = False

        def set_auto_stop_vad(self, enabled: bool) -> None:
            self.auto_stop_vad = enabled

    class FakeWs:
        connected = True

        def __init__(self) -> None:
            self.sent: list[tuple[str, dict]] = []

        def send_json(self, kind: str, data: dict, session_id: str | None = None) -> str:
            self.sent.append((kind, data))
            return str(len(self.sent))

        def stop(self) -> None:
            self.connected = False

    transcripts = iter(["open chrome", "open mail", "compose email", "stop", "open notepad"])

    class SeqSTT:
        key_missing = False

        async def transcribe(self, pcm: bytes, rate: int) -> str:
            return next(transcripts)

    monkeypatch.setattr("winflow.brain.session.MicRecorder", FakeAlwaysMic)
    monkeypatch.setattr("winflow.brain.session.make_stt", lambda _s, _c: SeqSTT())
    monkeypatch.setattr("winflow.brain.session.cursor_position", lambda: (120, 240))

    cfg = WinflowConfig(mode="drive", drive_consent=True, stt_spec="fake:seq")
    ctrl = SessionController(cfg)
    monkeypatch.setattr(ctrl, "_start_capture_loop", lambda: None)

    def _wait_until(pred, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return
            time.sleep(0.02)
        raise AssertionError("condition not met before timeout")

    tone_samples = [int(14000 * math.sin(2 * math.pi * 440 * i / SAMPLE_RATE)) for i in range(int(SAMPLE_RATE * 0.25))]
    tone_pcm = struct.pack(f"<{len(tone_samples)}h", *tone_samples)

    try:
        ws = FakeWs()
        ctrl._ws = ws  # type: ignore[assignment]
        ctrl._on_ws_event({"type": "session.created", "session": "s_drv", "data": {"voice_local": False, "routines": False}})

        assert len(created_mics) == 1
        assert created_mics[0].always_on is True
        assert ctrl.always_listening_active is True

        # Active task blocks immediate dispatch so spoken requests queue up in order
        ctrl._on_ws_event({"type": "task.updated", "data": {"task_id": 1, "state": "active", "title": "First", "notes": []}})
        assert ctrl._task_busy is True

        notices: list[str] = []
        ctrl.notice_received.connect(notices.append)

        ctrl._enqueue_utterance(tone_pcm)
        ctrl._enqueue_utterance(tone_pcm)
        _wait_until(lambda: len(ctrl._queued_requests) == 2)
        assert [d for k, d in ws.sent if k == "input.text.append"] == []

        # Completing Task 1 combines queued requests in order into one dispatch
        ctrl._on_ws_event({"type": "task.updated", "data": {"task_id": 1, "state": "done", "title": "First", "notes": []}})
        _wait_until(lambda: any(k == "input.text.append" for k, _ in ws.sent))
        submitted = [d["text"] for k, d in ws.sent if k == "input.text.append"]
        assert submitted == ["open chrome; open mail"]
        assert ctrl._task_busy is True

        # Queue another command then issue voice "stop": clears queue, cancels task, keeps Drive mic open
        ctrl._enqueue_utterance(tone_pcm)
        _wait_until(lambda: len(ctrl._queued_requests) == 1)
        ctrl._enqueue_utterance(tone_pcm)
        _wait_until(lambda: any(k == "computer.input.nack" for k, _ in ws.sent))
        assert ctrl._queued_requests == []
        assert ctrl._task_busy is False
        assert ctrl.always_listening_active is True

        # Next utterance executes immediately without re-clicking Mic
        ctrl._enqueue_utterance(tone_pcm)
        _wait_until(lambda: len([k for k, _ in ws.sent if k == "input.text.append"]) == 2)
        submitted = [d["text"] for k, d in ws.sent if k == "input.text.append"]
        assert submitted == ["open chrome; open mail", "open notepad"]

        # Manual Stop stops mic and pauses always-on until user resumes
        ctrl.stop_task()
        assert ctrl.always_listening_active is False
        assert ctrl._user_mic_paused is True
    finally:
        ctrl.shutdown()
