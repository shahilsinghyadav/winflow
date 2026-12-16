"""Tests for Winflow config, TOML sync, and Windows Credential Manager."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from winflow import config, credentials


def test_config_roundtrip_and_toml_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    cfg = config.WinflowConfig(
        mode="background",
        provider="openrouter",
        model="anthropic/claude-haiku-5.5",
        stt_language="fr",
        app_notes_enabled=False,
        drive_consent=True,
    )
    cfg.save()

    loaded = config.WinflowConfig.load()
    assert loaded.mode == "background"
    assert loaded.provider_spec() == "openrouter:anthropic/claude-haiku-5.5"
    assert loaded.drive_consent is True

    toml_txt = config.freefall_toml_path().read_text(encoding="utf-8")
    assert 'stt_language = "fr"' in toml_txt
    assert "app_notes = false" in toml_txt


def test_routines_and_memory_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    sample = [{"name": "weekly", "plan": {"request": "Run report", "target": "Excel", "steps": [{"action": "plan"}]}}]
    config.save_routines(sample)
    assert config.load_routines() == sample

    config.save_memory("I prefer dark mode.")
    assert config.load_memory() == "I prefer dark mode."


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager only")
def test_credential_manager_roundtrip_and_scrub(monkeypatch: pytest.MonkeyPatch) -> None:
    vendor = "winflow_test_vendor"
    secret = "sk-test-winflow-9988776655443322"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    env = credentials.build_brain_env({})
    assert env["OPENAI_API_KEY"] == secret
    scrubbed_env = credentials.scrub_secrets(f"Auth error with {secret} on endpoint")
    assert secret not in scrubbed_env
    assert "[REDACTED]" in scrubbed_env

    try:
        credentials.set_api_key(vendor, secret)
    except PermissionError:
        pytest.skip("Windows Credential Manager write blocked in current sandbox")
    try:
        assert credentials.get_api_key(vendor) == secret
        assert credentials.has_api_key(vendor)
        scrubbed = credentials.scrub_secrets(f"Auth error with {secret} on endpoint")
        assert secret not in scrubbed
        assert "[REDACTED]" in scrubbed
    finally:
        credentials.delete_api_key(vendor)
        assert credentials.get_api_key(vendor) is None


def test_gemini_speaker_creation_and_config_defaults() -> None:
    from winflow.audio.tts import GeminiSpeaker, create_speaker

    cfg = config.WinflowConfig()
    assert cfg.live_provider == "gemini-live:gemini-2.5-flash-native-audio-preview-12-2025"
    assert cfg.jarvis_persona is True

    sp = create_speaker(
        enabled=True,
        engine="gemini",
        voice="Charon",
        rate=0.5,
        openai_key_fn=lambda: None,
        gemini_key_fn=lambda: "AIzaFakeTestKey1234567890",
    )
    assert isinstance(sp, GeminiSpeaker)
    assert sp.voice == "Charon"
    sp.stop()


def test_retired_gemini_stt_spec_migrates_cleanly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from winflow.brain.supervisor import BrainSupervisor

    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))

    raw_cfg = {"provider": "gemini", "model": "gemini-3.1-flash-lite", "stt_spec": "gemini:gemini-2.5-flash"}
    config.config_path().write_text(json.dumps(raw_cfg), encoding="utf-8")

    loaded = config.WinflowConfig.load()
    assert loaded.stt_spec == config.DEFAULT_GEMINI_STT_SPEC == "gemini:gemini-3.5-flash-lite"

    preset_ids = {p["spec"] for p in config.STT_PRESETS}
    assert "gemini:gemini-3.5-flash-lite" in preset_ids
    assert "gemini:gemini-2.5-flash" not in preset_ids

    launched: list[list[str]] = []

    class DummyProc:
        pid = 99999

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        launched.append(list(cmd))
        return DummyProc()

    monkeypatch.setattr("winflow.brain.supervisor.subprocess.Popen", fake_popen)
    monkeypatch.setattr("winflow.brain.supervisor._assign_job", lambda *_: None)
    monkeypatch.setattr("winflow.brain.supervisor._create_kill_job", lambda: None)
    monkeypatch.setattr("winflow.brain.supervisor.has_api_key", lambda v: v == "gemini")

    sup = BrainSupervisor()
    for spec in ("gemini:gemini-2.5-flash", "auto"):
        launched.clear()
        test_cfg = config.WinflowConfig(provider="gemini", model="gemini-3.1-flash-lite", stt_spec=spec)
        sup._start_locked(test_cfg, "127.0.0.1", 18765, ())
        assert launched
        cmd = launched[0]
        stt_idx = cmd.index("--stt")
        assert cmd[stt_idx + 1] == "gemini:gemini-3.5-flash-lite"

    # Retired live_provider also migrates cleanly on load and in supervisor env
    raw_live_cfg = {"provider": "gemini", "live_provider": "gemini-live:gemini-2.5-flash-native-audio-preview"}
    config.config_path().write_text(json.dumps(raw_live_cfg), encoding="utf-8")
    loaded_live = config.WinflowConfig.load()
    assert loaded_live.live_provider == config.DEFAULT_GEMINI_LIVE_SPEC
    assert config.normalize_live_provider("gemini-live:gemini-2.0-flash-live-001") == config.DEFAULT_GEMINI_LIVE_SPEC
