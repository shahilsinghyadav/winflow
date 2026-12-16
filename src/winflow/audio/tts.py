"""Spoken replies (`voice.out`): Windows SAPI5 TTS, Google AI Studio Gemini TTS, and OpenAI TTS."""

from __future__ import annotations

import base64
import queue
import sys
import threading
from typing import Callable

import httpx
import numpy as np
import sounddevice as sd

OPENAI_CLOUD_VOICES = ("alloy", "ash", "coral", "echo", "fable", "nova", "onyx", "sage", "shimmer")
GEMINI_CLOUD_VOICES = ("Charon", "Fenrir", "Orus", "Puck", "Kore", "Aoede", "Zephyr", "Leda", "Autonoe")

SVSFlagsAsync = 1
SVSFPurgeBeforeSpeak = 2


def list_system_voices() -> list[str]:
    if sys.platform != "win32":
        return []
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        voice = win32com.client.Dispatch("SAPI.SpVoice")
        tokens = voice.GetVoices()
        return [tokens.Item(i).GetDescription() for i in range(tokens.Count)]
    except Exception:
        return []


def _play_pcm16_24k(pcm_bytes: bytes, stop_flag: threading.Event) -> None:
    if len(pcm_bytes) < 2 or stop_flag.is_set():
        return
    even = (len(pcm_bytes) // 2) * 2
    samples = np.frombuffer(pcm_bytes[:even], dtype="<i2")
    with sd.OutputStream(samplerate=24000, channels=1, dtype="int16") as out:
        step = 2400  # 100 ms chunks for instant barge-in / Esc stop
        for off in range(0, len(samples), step):
            if stop_flag.is_set():
                break
            out.write(samples[off : off + step])


class SystemSpeaker:
    """Non-blocking Windows SAPI5 speech engine."""

    def __init__(self, voice_name: str = "", rate: float = 0.5) -> None:
        self.voice_name = voice_name
        self.rate = rate
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_flag = threading.Event()
        self._voice_obj = None
        self.speaking = threading.Event()
        self._worker = threading.Thread(target=self._run, name="winflow-sapi-tts", daemon=True)
        self._worker.start()

    def _run(self) -> None:
        if sys.platform != "win32":
            return
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        sp = win32com.client.Dispatch("SAPI.SpVoice")
        if self.voice_name:
            tokens = sp.GetVoices()
            for i in range(tokens.Count):
                tok = tokens.Item(i)
                if self.voice_name.lower() in tok.GetDescription().lower():
                    sp.Voice = tok
                    break
        sp.Rate = int(round((max(0.0, min(1.0, self.rate)) - 0.5) * 12))
        self._voice_obj = sp

        while True:
            text = self._queue.get()
            if text is None:
                break
            if self._stop_flag.is_set():
                continue
            self.speaking.set()
            try:
                sp.Speak(text, SVSFlagsAsync)
                while not self._stop_flag.is_set():
                    if sp.WaitUntilDone(80):
                        break
                if self._stop_flag.is_set():
                    sp.Speak("", SVSFlagsAsync | SVSFPurgeBeforeSpeak)
            except Exception:
                pass
            finally:
                if self._queue.empty():
                    self.speaking.clear()

    def speak(self, text: str) -> None:
        t = " ".join(text.split())
        if not t:
            return
        self._stop_flag.clear()
        self._queue.put(t)

    def stop(self) -> None:
        self._stop_flag.set()
        self.speaking.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        if self._voice_obj is not None:
            try:
                self._voice_obj.Speak("", SVSFlagsAsync | SVSFPurgeBeforeSpeak)
            except Exception:
                pass


class GeminiSpeaker:
    """Google AI Studio Gemini TTS (`gemini-2.5-flash-preview-tts`, 24 kHz PCM16) with SAPI fallback."""

    ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash-preview-tts:generateContent"

    def __init__(
        self,
        api_key_fn: Callable[[], str | None],
        voice: str = "Charon",
        rate: float = 0.5,
        fallback: SystemSpeaker | None = None,
    ) -> None:
        self.api_key_fn = api_key_fn
        self.voice = voice if voice in GEMINI_CLOUD_VOICES else "Charon"
        self.rate = rate
        self.fallback = fallback or SystemSpeaker(rate=rate)
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_flag = threading.Event()
        self.speaking = threading.Event()
        self._worker = threading.Thread(target=self._run, name="winflow-gemini-tts", daemon=True)
        self._worker.start()

    def speak(self, text: str) -> None:
        t = " ".join(text.split())
        if not t:
            return
        self._stop_flag.clear()
        self._queue.put(t)

    def stop(self) -> None:
        self._stop_flag.set()
        self.speaking.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self.fallback.stop()

    def _run(self) -> None:
        while True:
            text = self._queue.get()
            if text is None:
                break
            if self._stop_flag.is_set():
                continue
            key = (self.api_key_fn() or "").strip()
            if not key:
                self.fallback.speak(text)
                continue
            self.speaking.set()
            try:
                pace = "briskly" if self.rate > 0.65 else ("slowly and calmly" if self.rate < 0.35 else "in a calm, crisp British-AI tone")
                payload = {
                    "contents": [{"parts": [{"text": f"Speak {pace}: {text}"}]}],
                    "generationConfig": {
                        "responseModalities": ["AUDIO"],
                        "speechConfig": {
                            "voiceConfig": {
                                "prebuiltVoiceConfig": {"voiceName": self.voice}
                            }
                        },
                    },
                }
                headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
                with httpx.Client(timeout=20.0) as client:
                    resp = client.post(self.ENDPOINT, json=payload, headers=headers)
                    if resp.status_code != 200:
                        self.fallback.speak(text)
                        continue
                    body = resp.json()
                    parts = ((body.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    b64 = ""
                    for part in parts:
                        inline = part.get("inlineData") or part.get("inline_data") or {}
                        if inline.get("data"):
                            b64 = inline["data"]
                            break
                    if not b64:
                        self.fallback.speak(text)
                        continue
                    pcm = base64.b64decode(b64)
                    _play_pcm16_24k(pcm, self._stop_flag)
            except Exception:
                if not self._stop_flag.is_set():
                    self.fallback.speak(text)
            finally:
                if self._queue.empty():
                    self.speaking.clear()


class OpenAISpeaker:
    """Streams OpenAI `gpt-4o-mini-tts` 24 kHz PCM16 audio with automatic SAPI fallback."""

    ENDPOINT = "https://api.openai.com/v1/audio/speech"

    def __init__(
        self,
        api_key_fn: Callable[[], str | None],
        voice: str = "alloy",
        rate: float = 0.5,
        fallback: SystemSpeaker | None = None,
    ) -> None:
        self.api_key_fn = api_key_fn
        self.voice = voice if voice in OPENAI_CLOUD_VOICES else "alloy"
        self.rate = rate
        self.fallback = fallback or SystemSpeaker(rate=rate)
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._stop_flag = threading.Event()
        self.speaking = threading.Event()
        self._worker = threading.Thread(target=self._run, name="winflow-openai-tts", daemon=True)
        self._worker.start()

    def speak(self, text: str) -> None:
        t = " ".join(text.split())
        if not t:
            return
        self._stop_flag.clear()
        self._queue.put(t)

    def stop(self) -> None:
        self._stop_flag.set()
        self.speaking.clear()
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        self.fallback.stop()

    def _run(self) -> None:
        while True:
            text = self._queue.get()
            if text is None:
                break
            if self._stop_flag.is_set():
                continue
            key = (self.api_key_fn() or "").strip()
            if not key:
                self.fallback.speak(text)
                continue
            self.speaking.set()
            try:
                speed = max(0.75, min(1.5, 0.75 + self.rate * 0.75))
                payload = {
                    "model": "gpt-4o-mini-tts",
                    "voice": self.voice,
                    "input": text,
                    "response_format": "pcm",
                    "speed": speed,
                }
                headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
                with httpx.Client(timeout=20.0) as client:
                    with client.stream("POST", self.ENDPOINT, json=payload, headers=headers) as resp:
                        if resp.status_code != 200:
                            self.fallback.speak(text)
                            continue
                        with sd.OutputStream(samplerate=24000, channels=1, dtype="int16") as out:
                            buf = bytearray()
                            for chunk in resp.iter_bytes(4800):
                                if self._stop_flag.is_set():
                                    break
                                buf.extend(chunk)
                                even = (len(buf) // 2) * 2
                                if even >= 2400:
                                    samples = np.frombuffer(bytes(buf[:even]), dtype="<i2")
                                    out.write(samples)
                                    del buf[:even]
                            if not self._stop_flag.is_set() and len(buf) >= 2:
                                even = (len(buf) // 2) * 2
                                out.write(np.frombuffer(bytes(buf[:even]), dtype="<i2"))
            except Exception:
                if not self._stop_flag.is_set():
                    self.fallback.speak(text)
            finally:
                if self._queue.empty():
                    self.speaking.clear()


class PCMStreamer:
    """Plays incoming `voice_out` binary PCM16 24 kHz mono frames from the brain (Live mode)."""

    def __init__(self) -> None:
        self._stream: sd.OutputStream | None = None
        self._lock = threading.Lock()

    def write(self, pcm_bytes: bytes) -> None:
        if len(pcm_bytes) < 2:
            return
        even = (len(pcm_bytes) // 2) * 2
        samples = np.frombuffer(pcm_bytes[:even], dtype="<i2")
        with self._lock:
            if self._stream is None:
                self._stream = sd.OutputStream(samplerate=24000, channels=1, dtype="int16")
                self._stream.start()
            self._stream.write(samples)

    def stop(self) -> None:
        with self._lock:
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None


def create_speaker(
    enabled: bool,
    engine: str,
    voice: str,
    rate: float,
    openai_key_fn: Callable[[], str | None],
    gemini_key_fn: Callable[[], str | None] | None = None,
):
    if not enabled:
        return None
    sys_sp = SystemSpeaker(voice_name=voice if engine == "system" else "", rate=rate)
    if engine == "gemini" and gemini_key_fn is not None:
        return GeminiSpeaker(gemini_key_fn, voice=voice, rate=rate, fallback=sys_sp)
    if engine == "openai":
        return OpenAISpeaker(openai_key_fn, voice=voice, rate=rate, fallback=sys_sp)
    return sys_sp
