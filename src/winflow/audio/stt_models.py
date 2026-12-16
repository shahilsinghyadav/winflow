"""Helpers for on-device speech-to-text models and local whisper.cpp checks."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import httpx


def local_stt_status(spec: str) -> dict[str, Any]:
    """Return install/runtime status for a local speech spec (parakeet:v3, whisper:small, etc.)."""
    if spec == "whisper-local":
        try:
            r = httpx.get("http://127.0.0.1:8178/", timeout=1.0, trust_env=False)
            return {"installed": True, "ready": r.status_code < 500, "note": "Local whisper-server reachable"}
        except Exception:
            return {
                "installed": False,
                "ready": False,
                "note": "Start whisper-server on http://127.0.0.1:8178/v1/audio/transcriptions",
            }
    try:
        from freefall.audio import local_speech

        if not local_speech.is_local(spec):
            return {"installed": True, "ready": True, "note": "Cloud STT"}
        prob = local_speech.problem(spec)
        return {
            "installed": prob is None,
            "ready": prob is None,
            "note": prob or "Downloaded and ready on this PC",
        }
    except Exception as exc:
        return {"installed": False, "ready": False, "note": str(exc)}


def install_local_stt_model(spec: str) -> tuple[bool, str]:
    """Install a pinned local speech model via `freefall speech-model install`."""
    try:
        res = subprocess.run(
            [sys.executable, "-m", "freefall", "speech-model", "install", spec],
            capture_output=True,
            text=True,
            timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode == 0, out or ("Installed" if res.returncode == 0 else "Install failed")
    except Exception as exc:
        return False, str(exc)


def remove_local_stt_model(spec: str) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            [sys.executable, "-m", "freefall", "speech-model", "remove", spec],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (res.stdout + "\n" + res.stderr).strip()
        return res.returncode == 0, out or "Removed"
    except Exception as exc:
        return False, str(exc)
