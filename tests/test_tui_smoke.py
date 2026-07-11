"""Lightweight TUI smoke tests (no full interactive session)."""

from __future__ import annotations

import asyncio

from clis.tui.app import ClisApp
from clis.tui.commands import list_help, search_commands
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import collect_context_tags
from clis.tui.widgets.status_bar import StatusBar


def test_clis_app_constructs():
    app = ClisApp()
    assert app.TITLE == "CLIS"
    assert app.session.id
    assert app.agent is not None


def test_status_bar_update():
    bar = StatusBar()
    bar.update_status(model="test-model", session_id="abc", cwd="/tmp", state="idle")
    assert bar._model == "test-model"
    assert bar._session_id == "abc"
    assert bar._state == "idle"


def test_help_lists_commands():
    text = list_help()
    assert "/session" in text
    assert "shell" in text
    assert "command" in text


def test_search_commands():
    all_cmds = search_commands("")
    assert any(c.name == "model" for c in all_cmds)
    matches = search_commands("mod")
    assert matches and matches[0].name == "model"


def test_composer_submitted_message_type():
    msg = Composer.Submitted("hello", "agent")
    assert msg.value == "hello"
    assert msg.mode == "agent"


def test_collect_context_tags(tmp_path):
    tags = collect_context_tags(
        cwd=str(tmp_path),
        model="deepseek-v4-flash",
        session_id="abc12345",
    )
    keys = {t.key for t in tags}
    assert "path" in keys
    assert "env" in keys
    assert "version" in keys
    assert all(t.value for t in tags)


def test_composer_shell_agent_tab_toggle():
    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            assert composer.mode == "agent"
            composer.focus_input()
            await pilot.pause()
            # Short tab: wait for timeout without second tab
            await pilot.press("tab")
            await pilot.pause(0.4)
            assert composer.mode == "shell"
            await pilot.press("tab")
            await pilot.pause(0.4)
            assert composer.mode == "agent"

    asyncio.run(_t())


def test_composer_long_tab_enters_command():
    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            composer.focus_input()
            await pilot.pause()
            # Two tabs quickly ≈ long press
            await pilot.press("tab")
            await pilot.press("tab")
            await pilot.pause(0.1)
            assert composer.mode == "command"
            # Short tab leaves command → previous (agent)
            await pilot.press("tab")
            await pilot.pause(0.4)
            assert composer.mode == "agent"

    asyncio.run(_t())


def test_composer_key_bindings():
    """Enter submits in shell mode, Esc clears, Ctrl+C quits."""

    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            composer.mode = "shell"
            composer.focus_input()
            await pilot.pause()

            await pilot.press("e", "c", "h", "o", " ", "1")
            await pilot.press("enter")
            await pilot.pause(0.2)
            assert composer.input.text.strip() == ""

            for _ in range(50):
                if not app._turn_active:
                    break
                await pilot.pause(0.05)
            app._turn_active = False
            composer.busy = False
            composer.focus_input()
            await pilot.press("a", "b")
            await pilot.press("escape")
            await pilot.pause()
            assert composer.input.text.strip() == ""

            await pilot.press("ctrl+c")
            await pilot.pause()
            assert not app.is_running

    asyncio.run(_t())
