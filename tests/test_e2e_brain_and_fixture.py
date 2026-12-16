"""End-to-end verification: UIA FixtureWindow password shield + Background action + BrainSupervisor dry-run."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from winflow.brain.protocol import MEDIA_SCREEN_FRAME, BrainWsClient
from winflow.brain.supervisor import BrainSupervisor
from winflow.config import WinflowConfig
from winflow.win32.capture import ScreenCapturer
from winflow.win32.dpi import enumerate_displays
from winflow.win32.uia import UIAClient
from winflow.win32.windows import TargetBinding, find_target, process_start_time


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA & capture only")
def test_uia_fixture_password_excluded_and_background_actions() -> None:
    proc = subprocess.Popen([sys.executable, "-m", "winflow.testing.fixture_app"])
    target: TargetBinding | None = None
    try:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            target = find_target("Winflow Fixture")
            if target is not None:
                break
            time.sleep(0.1)

        assert target is not None, "Fixture window did not appear"

        uia = UIAClient()
        elements = []
        tbl = "t0"
        for _ in range(10):
            tbl, elements, _trunc, _unchanged = uia.read_elements(target, (0, 0), (1920, 1080), (1920, 1080))
            if len(elements) >= 2:
                break
            time.sleep(0.1)

        assert tbl.startswith("t")
        assert len(elements) >= 2

        # Critical security check: password field value must NEVER appear in UIA elements
        serialized = repr(elements)
        assert "TOP_SECRET_FIXTURE_TOKEN_987" not in serialized
        assert len(uia.password_rects) >= 1

        # Private mode capture on fixture window produces a valid JPEG
        cap = ScreenCapturer(display_id=1, target=target)
        priv_frame = cap.capture(force=True)
        assert priv_frame is not None and priv_frame.jpeg.startswith(b"\xff\xd8")

        # Locate Name textfield and Search button, type "Jev" and press Search via UIA Background patterns
        name_el = next((e for e in elements if e["role"] == "textfield"), None)
        btn_el = next((e for e in elements if e["role"] == "button" and e.get("title") == "Search"), None)
        assert name_el is not None and btn_el is not None

        ok_t, via_t, err_t = uia.act_element(name_el["n"], "type", text="Jev", target=target)
        assert ok_t and err_t is None and via_t == "ax-value"
        ok_p, via_p, err_p = uia.act_element(btn_el["n"], "press", target=target)
        assert ok_p and err_p is None and via_p == "ax-press"

        # Re-read UIA elements and verify Result label updated to "Results for Jev"
        updated = []
        for _ in range(10):
            _t2, updated, _tr, _un = uia.read_elements(target, (0, 0), (1920, 1080), (1920, 1080))
            if any("Results for Jev" in str(e.get("title", "")) for e in updated):
                break
            time.sleep(0.1)
        assert any("Results for Jev" in str(e.get("title", "")) for e in updated), f"elements={updated}"
    finally:
        if target is not None and target.pid != proc.pid:
            subprocess.run(["taskkill", "/F", "/PID", str(target.pid)], capture_output=True)
        proc.terminate()
        try:
            proc.wait(timeout=3.0)
        except Exception:
            proc.kill()


def test_brain_supervisor_and_fake_dry_run_e2e(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))

    port = _free_port()
    cfg = WinflowConfig(
        brain_url=f"ws://127.0.0.1:{port}/v1/session",
        provider="fake",
        model="demo",
        decider="local",
        auto_start_brain=True,
    )
    sup = BrainSupervisor()
    ok, err = sup.ensure_running(cfg)
    assert ok, err

    received: list[dict] = []
    ready_evt = threading.Event()
    done_evt = threading.Event()

    def on_event(env: dict) -> None:
        received.append(env)
        if env.get("type") == "session.created":
            ready_evt.set()
        elif env.get("type") == "task.updated" and (env.get("data") or {}).get("state") == "done":
            done_evt.set()

    def on_state(st: str, _note: str | None) -> None:
        if st == "connected":
            ws.send_json(
                "session.create",
                {
                    "client": "Winflow/0.1",
                    "platform": "windows",
                    "displays": [d.to_protocol() for d in enumerate_displays()],
                    "modes": ["dry-run", "background", "guide"],
                    "mode": "dry-run",
                    "input_backend": "dry-run",
                    "capture": "screen",
                    "capabilities": ["ax.query", "ax.elements", "live", "voice.out", "draw", "routines"],
                },
            )

    ws = BrainWsClient(cfg.brain_url, on_event=on_event, on_binary=lambda *_: None, on_state=on_state)
    try:
        ws.start()
        assert ready_evt.wait(timeout=8.0), f"session.created not received; received={received}; log={sup.log_path.read_text(errors='ignore')}"

        cap = ScreenCapturer(display_id=1)
        frame = cap.capture(force=True, start_monotonic=ws.session_t0)
        assert frame is not None
        ws.send_binary(MEDIA_SCREEN_FRAME, frame.seq, frame.jpeg)
        ws.send_json(
            "media.frame.meta",
            {
                "seq": frame.seq,
                "width": frame.width,
                "height": frame.height,
                "display": frame.display,
                "scale": frame.scale,
                "captured": frame.captured_ts,
            },
        )
        ws.send_json("client.state", {"held": [], "frontmost_app": None, "pointer": {"x": 100.0, "y": 100.0}})
        ws.send_json("input.text.append", {"text": "hi"})

        deadline = time.monotonic() + 10.0
        acked: set[str] = set()
        while time.monotonic() < deadline and not done_evt.is_set():
            for env in list(received):
                if env.get("type") == "computer.commands":
                    cmds = (env.get("data") or {}).get("cmds") or []
                    batch = []
                    for c in cmds:
                        cid = c["cmd_id"]
                        if cid not in acked:
                            acked.add(cid)
                            batch.append({"cmd_id": cid, "ok": True, "at": ws.clock_ts(), "observed": {"via": "dry-run"}})
                    if batch:
                        ws.send_json("computer.command.results", {"results": batch})
            time.sleep(0.05)

        errors = [e for e in received if e.get("type") == "error"]
        assert not errors, f"unexpected brain errors: {errors}"
        assert done_evt.is_set(), f"task did not finish; received={[e.get('type') for e in received]}"
    finally:
        ws.stop()
        sup.stop()
