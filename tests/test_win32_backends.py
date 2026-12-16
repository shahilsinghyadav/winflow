"""Tests for Win32 DPI, process binding, screen capture, hooks logic, and open resolver."""

from __future__ import annotations

import os
import sys

import pytest

from winflow.win32.capture import ScreenCapturer
from winflow.win32.dpi import enumerate_displays
from winflow.win32.hooks import GlobalInputMonitor, VK_ESCAPE, VK_LCONTROL, VK_SPACE, WM_KEYDOWN, WM_KEYUP, parse_shortcut
from winflow.win32.launcher import open_target
from winflow.win32.windows import TargetBinding, enumerate_windows, process_start_time, verify_binding


def test_displays_and_process_identity() -> None:
    displays = enumerate_displays()
    assert len(displays) >= 1
    assert displays[0].id == 1
    assert displays[0].width > 0 and displays[0].height > 0

    if sys.platform == "win32":
        pid = os.getpid()
        st = process_start_time(pid)
        assert st is not None
        assert verify_binding(TargetBinding(pid=pid, start_time=st))
        assert not verify_binding(TargetBinding(pid=pid, start_time=st + 1))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows capture & window list only")
def test_fullscreen_capture_and_window_list() -> None:
    wins = enumerate_windows()
    assert isinstance(wins, list)
    cap = ScreenCapturer(display_id=1)
    frame = cap.capture(force=True)
    assert frame is not None
    assert frame.jpeg.startswith(b"\xff\xd8")
    assert frame.width > 0 and frame.height > 0


def test_hooks_escape_twice_and_talk_shortcut() -> None:
    events: list[tuple[str, float | None]] = []
    mon = GlobalInputMonitor(
        talk_shortcut="ctrl+space",
        on_escape_once=lambda: events.append(("esc1", None)),
        on_escape_twice=lambda: events.append(("esc2", None)),
        on_talk_down=lambda: events.append(("talk_down", None)),
        on_talk_up=lambda held: events.append(("talk_up", held)),
    )
    mods, vk = parse_shortcut("ctrl+shift+space")
    assert mods == {"ctrl", "shift"} and vk == VK_SPACE

    # Tagged event (OUR_TAG) must be ignored
    assert mon._handle_key(WM_KEYDOWN, VK_ESCAPE, 0x05C7D1FE) is False
    assert events == []

    # Real Esc twice triggers esc1 then esc2
    mon._handle_key(WM_KEYDOWN, VK_ESCAPE, 0)
    mon._handle_key(WM_KEYDOWN, VK_ESCAPE, 0)
    import time

    time.sleep(0.05)
    kinds = [e[0] for e in events]
    assert "esc1" in kinds and "esc2" in kinds

    # Ctrl+Space press & quick tap release passes held duration
    mon._handle_key(WM_KEYDOWN, VK_LCONTROL, 0)
    swallow = mon._handle_key(WM_KEYDOWN, VK_SPACE, 0)
    assert swallow is True
    mon._handle_key(WM_KEYUP, VK_SPACE, 0)
    mon._handle_key(WM_KEYUP, VK_LCONTROL, 0)
    time.sleep(0.05)
    up_ev = [e for e in events if e[0] == "talk_up"]
    assert len(up_ev) == 1 and up_ev[0][1] is not None and up_ev[0][1] < 0.32

    # Drive SendInput mouse moves (OUR_TAG) sync _last_mouse_pt without triggering takeover on 1px hardware jitter
    from winflow.win32.hooks import WM_MOUSEMOVE

    takeovers: list[bool] = []
    mon.on_user_takeover = lambda: takeovers.append(True)
    mon.arm_takeover(True)
    mon._handle_mouse(WM_MOUSEMOVE, 100, 100, 0)
    mon._handle_mouse(WM_MOUSEMOVE, 950, 700, 0x05C7D1FE)  # OUR_TAG
    mon._handle_mouse(WM_MOUSEMOVE, 951, 700, 0)  # tiny 1px real drift
    time.sleep(0.03)
    assert takeovers == []


def test_mic_vad_auto_stops_after_speech_pause() -> None:
    import math
    import struct
    import threading
    from winflow.audio.mic import SAMPLE_RATE, MicRecorder

    ended = threading.Event()
    result: list[bool] = []
    rec = MicRecorder(
        on_chunk=lambda _b: None,
        on_vad_end=lambda heard: (result.append(heard), ended.set()),
        auto_stop_vad=True,
        hangover_ms=500,
    )
    # 300 ms loud 440 Hz tone + 700 ms silence at 24 kHz
    tone_samples = [int(14000 * math.sin(2 * math.pi * 440 * i / SAMPLE_RATE)) for i in range(int(SAMPLE_RATE * 0.3))]
    tone_pcm = struct.pack(f"<{len(tone_samples)}h", *tone_samples)
    silence_pcm = b"\x00\x00" * int(SAMPLE_RATE * 0.1)

    for off in range(0, len(tone_pcm), 4800):
        for ev in rec._vad.feed(tone_pcm[off : off + 4800], emit_speech=False):
            if ev.kind == "start":
                rec._speech_started = True
    for _ in range(8):
        for ev in rec._vad.feed(silence_pcm, emit_speech=False):
            if ev.kind == "end":
                rec._fire_vad_end(True)
    assert ended.wait(timeout=1.0)
    assert result == [True]


def test_mic_always_on_captures_multiple_utterances_and_mutes_tts() -> None:
    import math
    import struct
    from winflow.audio.mic import CHUNK_FRAMES, SAMPLE_RATE, MicRecorder

    utterances: list[bytes] = []
    states: list[bool] = []
    vad_ends: list[bool] = []
    levels: list[float] = []
    chunks: list[bytes] = []
    muted = False

    rec = MicRecorder(
        on_chunk=chunks.append,
        on_level=levels.append,
        on_vad_end=lambda heard: vad_ends.append(heard),
        always_on=True,
        on_utterance=utterances.append,
        mute_check=lambda: muted,
        on_speech_state=states.append,
        hangover_ms=500,
        idle_timeout_s=0.05,
    )

    tone_samples = [int(14000 * math.sin(2 * math.pi * 440 * i / SAMPLE_RATE)) for i in range(int(SAMPLE_RATE * 0.3))]
    tone_pcm = struct.pack(f"<{len(tone_samples)}h", *tone_samples)
    silence_chunk = b"\x00\x00" * CHUNK_FRAMES

    def _feed_phrase() -> None:
        chunk_bytes = CHUNK_FRAMES * 2
        for off in range(0, len(tone_pcm), chunk_bytes):
            rec._process_pcm(tone_pcm[off : off + chunk_bytes])
        for _ in range(7):
            rec._process_pcm(silence_chunk)

    # Idle silence longer than idle_timeout_s never triggers auto-stop or on_chunk in always_on mode
    for _ in range(5):
        rec._process_pcm(silence_chunk)
    assert vad_ends == []
    assert chunks == []

    # Utterance 1
    _feed_phrase()
    assert len(utterances) == 1
    assert states == [True, False]

    # TTS echo suppression while mute_check() is True
    muted = True
    _feed_phrase()
    assert len(utterances) == 1
    assert levels[-1] == 0.0

    # Utterance 2 after TTS finishes
    muted = False
    _feed_phrase()
    assert len(utterances) == 2
    assert states == [True, False, True, False]


def test_open_target_dry_run_and_private_mode() -> None:
    ok, obs, err = open_target("example.com", "dry-run")
    assert ok and err is None and obs["opened_app"] == "https://example.com"

    ok_dl, obs_dl, _ = open_target("Downloads", "dry-run")
    assert ok_dl and "Downloads" in obs_dl["opened_app"]

    # Private mode refuses opening external URLs/folders/apps
    bound = TargetBinding(pid=1234, start_time=1, exe_name="notepad")
    ok_priv, _, err_priv = open_target("https://example.com", "dry-run", bound_target=bound)
    assert not ok_priv and err_priv == "off_target_app"
