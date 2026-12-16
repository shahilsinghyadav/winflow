"""Manages the local `freefall serve` Python brain process inside a Windows Job Object."""

from __future__ import annotations

import ctypes
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from ..config import DEFAULT_GEMINI_STT_SPEC, WinflowConfig, logs_dir, normalize_live_provider, normalize_stt_spec, runs_dir
from ..credentials import build_brain_env, has_api_key, scrub_secrets

DEFAULT_OPENAI_STT_SPEC = "openai:gpt-4o-mini-transcribe"


def resolve_stt_spec(cfg: WinflowConfig) -> str:
    """Resolve effective STT backend spec from Winflow config, keys, and local models."""
    stt_arg = normalize_stt_spec(cfg.stt_spec)
    if stt_arg != "auto":
        return stt_arg
    if has_api_key("openai"):
        return DEFAULT_OPENAI_STT_SPEC
    if cfg.provider == "gemini" or has_api_key("gemini"):
        return DEFAULT_GEMINI_STT_SPEC
    # Prefer any installed on-device speech model automatically when no cloud STT key exists.
    try:
        from freefall.audio import local_speech

        if local_speech.runtime_available():
            for cand in ("parakeet:v3", "whisper:small", "canary:180m-flash", "whisper:turbo"):
                if local_speech.installed(cand):
                    return cand
    except Exception:
        pass
    return ""


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOp", "WriteOp", "OtherOp", "ReadXfer", "WriteXfer", "OtherXfer")]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_kill_job() -> int | None:
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    hjob = kernel32.CreateJobObjectW(None, None)
    if not hjob:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        hjob, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
    ):
        kernel32.CloseHandle(hjob)
        return None
    return int(hjob)


def _assign_job(hjob: int | None, pid: int) -> None:
    if sys.platform != "win32" or not hjob:
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    PROCESS_ALL_ACCESS = 0x001F0FFF
    hp = kernel32.OpenProcess(PROCESS_ALL_ACCESS, False, pid)
    if hp:
        try:
            kernel32.AssignProcessToJobObject(wintypes.HANDLE(hjob), hp)
        finally:
            kernel32.CloseHandle(hp)


def parse_ws_host_port(ws_url: str) -> tuple[str, int]:
    parsed = urllib.parse.urlparse(ws_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "wss" else 8765)
    return host, int(port)


def is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class BrainSupervisor:
    """Starts, monitors, restarts, and stops the local `freefall serve` process."""

    def __init__(self, on_status: Callable[[str], None] | None = None) -> None:
        self._proc: subprocess.Popen | None = None
        self._job: int | None = None
        self._lock = threading.Lock()
        self._managed = False
        self._last_sig: tuple[str, ...] | None = None
        self.owner_token: str | None = None
        self.last_error: str | None = None
        self.on_status = on_status

    @property
    def log_path(self) -> Path:
        return logs_dir() / "brain.log"

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def ensure_running(self, cfg: WinflowConfig, force_restart: bool = False) -> tuple[bool, str | None]:
        """Ensure a brain answers at cfg.brain_url. Starts our own if local and configured."""
        host, port = parse_ws_host_port(cfg.brain_url)
        is_local = host in ("127.0.0.1", "localhost", "::1")

        stt_spec = normalize_stt_spec(cfg.stt_spec)
        live_spec = normalize_live_provider(cfg.live_provider)
        sig = (
            cfg.brain_url,
            cfg.provider_spec(),
            cfg.decider_spec(),
            stt_spec,
            cfg.stt_language,
            live_spec,
            cfg.custom_base_url,
        )

        with self._lock:
            if force_restart and self._managed:
                self._stop_locked()
            elif self._managed and self._proc is not None and self._proc.poll() is None and sig != self._last_sig:
                self._stop_locked()

            if is_port_open(host, port):
                self.last_error = None
                return True, None

            if not cfg.auto_start_brain or not is_local:
                msg = f"No brain answering at {cfg.brain_url}"
                self.last_error = msg
                return False, msg

            return self._start_locked(cfg, host, port, sig)

    def _start_locked(
        self, cfg: WinflowConfig, host: str, port: int, sig: tuple[str, ...]
    ) -> tuple[bool, str | None]:
        self._stop_locked()
        if self._job is None:
            self._job = _create_kill_job()

        cmd = [
            sys.executable,
            "-m",
            "freefall",
            "serve",
            "--host",
            host,
            "--port",
            str(port),
            "--provider",
            cfg.provider_spec(),
            "--decider",
            cfg.decider_spec(),
            "--runs-dir",
            str(runs_dir()),
        ]
        stt_arg = resolve_stt_spec(cfg)
        if stt_arg and stt_arg != "auto":
            cmd.extend(["--stt", stt_arg])
        if cfg.stt_language.strip():
            cmd.extend(["--stt-language", cfg.stt_language.strip()])

        env = build_brain_env()
        self.owner_token = secrets.token_hex(32)
        env["FREEFALL_OWNER_TOKEN"] = self.owner_token
        env["FREEFALL_EXIT_WITH_APP"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        live_arg = normalize_live_provider(cfg.live_provider)
        if live_arg:
            env["FREEFALL_LIVE_PROVIDER"] = live_arg
        if cfg.custom_base_url.strip():
            if cfg.provider == "ollama":
                env["FREEFALL_OLLAMA_BASE_URL"] = cfg.custom_base_url.strip()
            elif cfg.provider == "lmstudio":
                env["FREEFALL_LMSTUDIO_BASE_URL"] = cfg.custom_base_url.strip()
            elif cfg.provider == "openai-compatible":
                env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = cfg.custom_base_url.strip()

        log_file = self.log_path
        log_fp = open(log_file, "a", encoding="utf-8", buffering=1)
        log_fp.write(f"\n--- Winflow starting brain ({cfg.provider_spec()} / {cfg.decider_spec()}) ---\n")

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=log_fp,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=creation_flags,
            )
        except Exception as exc:
            log_fp.close()
            err = scrub_secrets(f"Failed to start brain: {exc}")
            self.last_error = err
            return False, err

        log_fp.close()
        _assign_job(self._job, proc.pid)
        self._proc = proc
        self._managed = True
        self._last_sig = sig

        # Wait up to 15s for WebSocket port readiness
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                tail = self._read_log_tail()
                err = scrub_secrets(f"Brain exited early ({proc.returncode}): {tail}")
                self.last_error = err
                self._managed = False
                return False, err
            if is_port_open(host, port, timeout=0.2):
                self.last_error = None
                return True, None
            time.sleep(0.15)

        err = f"Brain did not open port {port} in 15s. Check {log_file}"
        self.last_error = err
        return False, err

    def _read_log_tail(self, lines: int = 8) -> str:
        try:
            txt = self.log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            return " | ".join(txt[-lines:])
        except Exception:
            return ""

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._managed = False
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._job and sys.platform == "win32":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
                kernel32.CloseHandle(wintypes.HANDLE(self._job))
            except Exception:
                pass
            self._job = None
