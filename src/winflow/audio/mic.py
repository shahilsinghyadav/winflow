"""Live microphone capture (24 kHz mono PCM16) with RMS meter and EnergyVAD auto end-of-speech."""

from __future__ import annotations

import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

from freefall.audio.vad import EnergyVAD

SAMPLE_RATE = 24000
CHANNELS = 1
CHUNK_FRAMES = 2400  # 100 ms chunks


def list_input_devices() -> list[str]:
    try:
        devs = sd.query_devices()
        return [d["name"] for d in devs if d.get("max_input_channels", 0) > 0]
    except Exception:
        return []


class MicRecorder:
    """Streams 24 kHz mono PCM16 audio chunks, RMS amplitude [0..1], and optional VAD auto-stop."""

    def __init__(
        self,
        on_chunk: Callable[[bytes], None],
        on_level: Callable[[float], None] | None = None,
        on_vad_end: Callable[[bool], None] | None = None,  # heard_speech: bool
        device_name: str = "",
        auto_stop_vad: bool = False,
        hangover_ms: int = 500,
        idle_timeout_s: float = 8.0,
        always_on: bool = False,
        on_utterance: Callable[[bytes], None] | None = None,
        mute_check: Callable[[], bool] | None = None,
        on_speech_state: Callable[[bool], None] | None = None,
    ) -> None:
        self.on_chunk = on_chunk
        self.on_level = on_level
        self.on_vad_end = on_vad_end
        self.device_name = device_name
        self.auto_stop_vad = auto_stop_vad
        self.idle_timeout_s = idle_timeout_s
        self.always_on = always_on
        self.on_utterance = on_utterance
        self.mute_check = mute_check
        self.on_speech_state = on_speech_state
        self._vad = EnergyVAD(
            rate=SAMPLE_RATE,
            hangover_ms=hangover_ms,
            start_ms=90,
            noise_escape_ms=850,
            max_utterance_s=30.0,
        )
        self._speech_started = False
        self._vad_fired = False
        self._started_at = 0.0
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self.active = False
        self.last_error: str | None = None

    def set_auto_stop_vad(self, enabled: bool) -> None:
        self.auto_stop_vad = enabled

    def _reset_vad(self) -> None:
        self._vad._active = False
        self._vad._voiced_samples = 0
        self._vad._silent_samples = 0
        self._vad._steady_samples = 0
        self._vad._peak_db = -120.0
        self._vad._buf = bytearray()
        self._vad._pre = []

    def _process_pcm(self, pcm: bytes, level: float | None = None) -> None:
        if not pcm:
            return
        if self.mute_check and self.mute_check():
            if self.on_level:
                self.on_level(0.0)
            if self._speech_started:
                self._speech_started = False
                if self.on_speech_state:
                    self.on_speech_state(False)
            self._reset_vad()
            return

        if self.on_level:
            if level is None:
                arr = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
                rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0
                level = min(1.0, rms * 6.0)
            self.on_level(level)

        if not self.always_on:
            self.on_chunk(pcm)
            if self.auto_stop_vad and not self._vad_fired:
                for ev in self._vad.feed(pcm, emit_speech=False):
                    if ev.kind == "start":
                        self._speech_started = True
                    elif ev.kind == "end":
                        self._fire_vad_end(True)
                        return
                if not self._speech_started and (time.monotonic() - self._started_at) >= self.idle_timeout_s:
                    self._fire_vad_end(False)
            return

        for ev in self._vad.feed(pcm, emit_speech=False):
            if ev.kind == "start":
                if not self._speech_started:
                    self._speech_started = True
                    if self.on_speech_state:
                        self.on_speech_state(True)
            elif ev.kind == "end":
                was_speaking = self._speech_started
                self._speech_started = False
                if ev.pcm and self.on_utterance is not None:
                    self.on_utterance(ev.pcm)
                if was_speaking and self.on_speech_state:
                    self.on_speech_state(False)

    def start(self) -> bool:
        with self._lock:
            if self.active:
                return True
            self._speech_started = False
            self._vad_fired = False
            self._reset_vad()
            self._started_at = time.monotonic()
            device_idx: int | str | None = None
            if self.device_name:
                for idx, d in enumerate(sd.query_devices()):
                    if d.get("max_input_channels", 0) > 0 and self.device_name in d.get("name", ""):
                        device_idx = idx
                        break

            def _cb(indata, frames, _time_info, status):
                if status:
                    pass
                arr = np.asarray(indata, dtype=np.float32)
                if arr.ndim > 1:
                    arr = arr[:, 0]
                rms = float(np.sqrt(np.mean(np.square(arr)))) if arr.size else 0.0
                pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()
                self._process_pcm(pcm, level=min(1.0, rms * 6.0))

            try:
                self._stream = sd.InputStream(
                    samplerate=SAMPLE_RATE,
                    channels=CHANNELS,
                    dtype="float32",
                    blocksize=CHUNK_FRAMES,
                    device=device_idx,
                    callback=_cb,
                )
                self._stream.start()
                self.active = True
                self.last_error = None
                return True
            except Exception as exc:
                self.last_error = str(exc)
                self._stream = None
                self.active = False
                return False

    def _fire_vad_end(self, heard_speech: bool) -> None:
        if self._vad_fired:
            return
        self._vad_fired = True
        if self.on_vad_end is not None:
            # Never call stream.stop() synchronously from inside PortAudio's callback thread.
            threading.Thread(target=self.on_vad_end, args=(heard_speech,), daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            self.active = False
            self._speech_started = False
            self._reset_vad()
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
        if self.on_level:
            self.on_level(0.0)
