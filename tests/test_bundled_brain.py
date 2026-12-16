"""Tests verifying the bundled `freefall` core lives inside `winflow/src` and carries Windows fixes."""

from __future__ import annotations

import asyncio
from pathlib import Path


def test_freefall_imports_from_winflow_src() -> None:
    import freefall
    import winflow

    ff_path = Path(freefall.__file__).resolve()
    wf_path = Path(winflow.__file__).resolve()
    # Both packages resolve from the same self-contained `winflow/src` directory.
    assert ff_path.parents[1] == wf_path.parents[1]
    assert (ff_path.parent / "tested_models.json").is_file()


def test_bundled_windows_app_client_prompt_and_role_fixes() -> None:
    from freefall.brain.loop import TEXT_ROLES
    from freefall.brain.prompt import system_prompt
    from freefall.live.resolve import BUTTON_ROLES, ROLE_WORDS

    win_prompt = system_prompt(platform="windows", app_client=True)
    assert 'open "Name"' in win_prompt
    assert 'open "https://' in win_prompt
    assert "Press win to open Start" not in win_prompt
    assert "alt+tab to switch apps" not in win_prompt

    assert "textfield" in TEXT_ROLES and "document" in TEXT_ROLES
    assert "button" in BUTTON_ROLES
    assert "textfield" in ROLE_WORDS["field"]


def test_bundled_dispatch_report_updates_ignores_missing_cmd_id() -> None:
    from freefall.clock import ActionTiming
    from freefall.server.dispatch import SessionBrain

    emitted: list[tuple[str, dict]] = []

    class DummyExecutor:
        class DummyS:
            async def emit(self, kind: str, **data) -> None:
                emitted.append((kind, data))

        s = DummyS()

    brain = object.__new__(SessionBrain)
    brain.executor = DummyExecutor()  # type: ignore[assignment]
    no_id = ActionTiming(1, 1, "press win", 1.0, 1.0, 1.0, 1.0, 1.0)
    no_id.app_response_t = 2.0
    with_id = ActionTiming(1, 2, 'open "Chrome"', 1.0, 1.0, 1.0, 1.0, 1.0, extra={"cmd_id": "c_000000000001"})
    with_id.app_response_t = 2.5
    brain.timings = [no_id, with_id]

    asyncio.run(brain.report_updates())
    assert [d["cmd_id"] for _, d in emitted] == ["c_000000000001"]
