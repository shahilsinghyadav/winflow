"""Persistent configuration, per-app notes, routines, and paths for Winflow."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


def appdata_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    path = Path(base) / "Winflow"
    path.mkdir(parents=True, exist_ok=True)
    return path


def local_appdata_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    path = Path(base) / "Winflow"
    path.mkdir(parents=True, exist_ok=True)
    return path


def workspace_root() -> Path | None:
    """Return the `winflow/` project directory when running from source."""
    cand = Path(__file__).resolve().parents[2]
    if (cand / "pyproject.toml").exists() and (cand / "src" / "winflow").exists():
        return cand
    return None


def logs_dir() -> Path:
    if not os.environ.get("PYTEST_CURRENT_TEST") and (root := workspace_root()) is not None:
        path = root / "logs"
    else:
        path = local_appdata_dir() / "Logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def runs_dir() -> Path:
    if not os.environ.get("PYTEST_CURRENT_TEST") and (root := workspace_root()) is not None:
        path = root / "runs"
    else:
        path = local_appdata_dir() / "runs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_activity(status: str, message: str) -> None:
    """Append a timestamped in-progress / done / error line to winflow/logs/winflow.log."""
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{status}] {message}\n"
        with open(logs_dir() / "winflow.log", "a", encoding="utf-8") as fp:
            fp.write(line)
    except Exception:
        pass


def config_path() -> Path:
    return appdata_dir() / "config.json"


def routines_path() -> Path:
    return appdata_dir() / "routines.json"


def memory_path() -> Path:
    return appdata_dir() / "memory.txt"


def freefall_toml_path() -> Path:
    cfg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(cfg) if cfg else Path.home() / ".config"
    path = base / "freefall"
    path.mkdir(parents=True, exist_ok=True)
    return path / "config.toml"


PROVIDER_PRESETS: list[dict[str, str]] = [
    {"id": "fake", "name": "Demo (Offline)", "default_model": "demo", "env": ""},
    {"id": "openrouter", "name": "OpenRouter", "default_model": "anthropic/claude-haiku-5.5", "env": "OPENROUTER_API_KEY"},
    {"id": "openai", "name": "OpenAI", "default_model": "gpt-5.2", "env": "OPENAI_API_KEY"},
    {"id": "anthropic", "name": "Anthropic", "default_model": "claude-sonnet-4-6", "env": "ANTHROPIC_API_KEY"},
    {"id": "gemini", "name": "Google Gemini", "default_model": "gemini-3.1-flash-lite", "env": "GEMINI_API_KEY"},
    {"id": "deepseek", "name": "DeepSeek", "default_model": "deepseek-flash", "env": "DEEPSEEK_API_KEY"},
    {"id": "vercel", "name": "Vercel AI Gateway", "default_model": "openai/gpt-5-mini", "env": "AI_GATEWAY_API_KEY"},
    {"id": "chatgpt", "name": "ChatGPT Plan (Codex CLI)", "default_model": "", "env": ""},
    {"id": "ollama", "name": "Ollama (Local)", "default_model": "qwen2.5vl:7b", "env": ""},
    {"id": "lmstudio", "name": "LM Studio (Local)", "default_model": "local-model", "env": ""},
    {"id": "openai-compatible", "name": "OpenAI-Compatible", "default_model": "default", "env": "OPENAI_API_KEY"},
]

DECIDER_PRESETS: list[dict[str, str]] = [
    {"id": "local", "name": "Local Heuristic (Offline)", "spec": "local"},
    {"id": "openai", "name": "OpenAI Decisions (gpt-6-luna)", "spec": "openai:gpt-6-luna"},
    {"id": "jev-openrouter", "name": "TypeSafe Jev (OpenRouter)", "spec": "jev:openrouter:typesafe/jev-1.14"},
    {"id": "structured", "name": "Structured (Same as Planner)", "spec": "structured"},
    {"id": "nemotron", "name": "Nemotron 3.5 (Local vLLM)", "spec": "nemotron"},
]

DEFAULT_GEMINI_STT_SPEC = "gemini:gemini-3.5-flash-lite"

LEGACY_STT_MIGRATIONS: dict[str, str] = {
    "gemini:gemini-2.5-flash": DEFAULT_GEMINI_STT_SPEC,
}


def normalize_stt_spec(spec: str | None) -> str:
    """Normalize retired STT model specs while keeping user custom specs intact."""
    val = (spec or "").strip() or "auto"
    return LEGACY_STT_MIGRATIONS.get(val, val)


STT_PRESETS: list[dict[str, str]] = [
    {"id": "auto", "name": "Auto (Uses saved key or local model)", "spec": "auto"},
    {"id": "gemini:gemini-3.5-flash-lite", "name": "Gemini 3.5 Flash-Lite Cloud STT (Gemini Key)", "spec": "gemini:gemini-3.5-flash-lite"},
    {"id": "gemini:gemini-3.5-transcribe", "name": "Gemini 3.5 Transcribe Cloud STT (Dedicated ASR)", "spec": "gemini:gemini-3.5-transcribe"},
    {"id": "parakeet:v3", "name": "Parakeet v3 (Free On-Device, 670 MB)", "spec": "parakeet:v3"},
    {"id": "whisper:small", "name": "Whisper Small (Free On-Device, 250 MB)", "spec": "whisper:small"},
    {"id": "canary:180m-flash", "name": "Canary 180m Flash (Free On-Device, 580 MB)", "spec": "canary:180m-flash"},
    {"id": "whisper:turbo", "name": "Whisper Turbo (Free On-Device, 1.1 GB)", "spec": "whisper:turbo"},
    {"id": "whisper-local", "name": "Whisper.cpp Local Server (127.0.0.1:8178)", "spec": "whisper-local"},
    {"id": "openai:gpt-4o-mini-transcribe", "name": "OpenAI Cloud STT", "spec": "openai:gpt-4o-mini-transcribe"},
    {"id": "deepseek:asr", "name": "DeepSeek Cloud ASR", "spec": "deepseek:asr"},
]

DEFAULT_GEMINI_LIVE_SPEC = "gemini-live:gemini-2.5-flash-native-audio-preview-12-2025"

LEGACY_LIVE_MIGRATIONS: dict[str, str] = {
    "gemini-live:gemini-2.5-flash-native-audio-preview": DEFAULT_GEMINI_LIVE_SPEC,
    "gemini-live:gemini-2.0-flash-live-001": DEFAULT_GEMINI_LIVE_SPEC,
}


def normalize_live_provider(spec: str | None) -> str:
    """Normalize retired Live model specs while preserving custom Live providers."""
    val = (spec or "").strip() or DEFAULT_GEMINI_LIVE_SPEC
    return LEGACY_LIVE_MIGRATIONS.get(val, val)


LIVE_PRESETS: list[dict[str, str]] = [
    {"id": "gemini-live:gemini-2.5-flash-native-audio-preview-12-2025", "name": "Gemini Live (2.5 Flash Native Audio 12-2025)"},
    {"id": "gemini-live:gemini-3.1-flash-live-preview", "name": "Gemini Live (3.1 Flash Live Preview)"},
    {"id": "gemini-live:gemini-4-live", "name": "Gemini Live (4 Live)"},
    {"id": "openai-realtime:gpt-4o-realtime-preview", "name": "OpenAI Realtime"},
    {"id": "fake:fixture", "name": "Fake Live (Offline Test)"},
]


@dataclass
class WinflowConfig:
    # Onboarding & setup
    onboarding_complete: bool = False
    disclosure_accepted: bool = False

    # Mode & behavior
    mode: str = "dry-run"  # dry-run | background | drive | guide
    speed: float = 0.5  # 0.0 (careful) .. 1.0 (fast)
    show_buddy: bool = True
    follow_cursor: bool = True
    drawing_on: bool = True
    drawings_visible: bool = False
    cursor_speed: str = "normal"  # slow | normal | fast
    launch_at_login: bool = False

    # Safety
    confirm_risky: bool = True
    countdown_s: int = 10
    drive_consent: bool = False
    pointer_tolerance: str = "normal"  # normal | assistive

    # Brain & models
    brain_url: str = "ws://127.0.0.1:8765/v1/session"
    auto_start_brain: bool = True
    provider: str = "fake"
    model: str = "demo"
    decider: str = "local"
    live_provider: str = "gemini-live:gemini-2.5-flash-native-audio-preview-12-2025"
    custom_base_url: str = ""

    # Voice, TTS & Jarvis
    stt_spec: str = "auto"
    stt_language: str = ""
    speak_replies: bool = False
    tts_engine: str = "system"  # system | gemini | openai
    tts_voice: str = ""
    tts_rate: float = 0.5
    mic_device: str = ""
    jarvis_persona: bool = True
    jarvis_continuous: bool = False

    # Shortcuts
    talk_shortcut: str = "ctrl+space"

    # Privacy
    capture_scope: str = "screen"  # screen | app
    private_target_app: str = ""
    excluded_apps: list[str] = field(default_factory=list)
    app_notes_enabled: bool = True
    memory_enabled: bool = True

    def provider_spec(self) -> str:
        if self.provider == "chatgpt":
            return f"chatgpt:{self.model}" if self.model else "chatgpt:"
        if not self.model:
            return self.provider
        return f"{self.provider}:{self.model}"

    def decider_spec(self) -> str:
        if self.decider == "structured":
            return f"structured:{self.provider_spec()}"
        return self.decider or "local"

    def save(self) -> None:
        p = config_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
        tmp.replace(p)
        self._sync_freefall_toml()

    def _sync_freefall_toml(self) -> None:
        """Keep ~/.config/freefall/config.toml stt_language & app_notes synced."""
        toml_p = freefall_toml_path()
        lines: list[str] = []
        if toml_p.exists():
            try:
                for raw in toml_p.read_text(encoding="utf-8").splitlines():
                    stripped = raw.strip()
                    if stripped.startswith("stt_language") or stripped.startswith("app_notes"):
                        continue
                    lines.append(raw)
            except OSError:
                lines = []
        if self.stt_language.strip():
            lang = self.stt_language.strip().replace('"', "")
            lines.append(f'stt_language = "{lang}"')
        if not self.app_notes_enabled:
            lines.append("app_notes = false")
        toml_p.write_text("\n".join(lines).strip() + ("\n" if lines else ""), encoding="utf-8")

    @classmethod
    def load(cls) -> "WinflowConfig":
        p = config_path()
        if not p.exists():
            return cls()
        try:
            raw: dict[str, Any] = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return cls()
        valid = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid}
        if "stt_spec" in filtered:
            filtered["stt_spec"] = normalize_stt_spec(filtered["stt_spec"])
        if "live_provider" in filtered:
            filtered["live_provider"] = normalize_live_provider(filtered["live_provider"])
        return cls(**filtered)


def load_routines() -> list[dict[str, Any]]:
    p = routines_path()
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_routines(routines: list[dict[str, Any]]) -> None:
    p = routines_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(routines[:32], indent=2), encoding="utf-8")
    tmp.replace(p)


def load_memory() -> str:
    p = memory_path()
    if not p.exists():
        return ""
    try:
        return p.read_text(encoding="utf-8")[:2000]
    except Exception:
        return ""


def save_memory(text: str) -> None:
    p = memory_path()
    p.write_text(text[:2000], encoding="utf-8")
