"""Lightweight TUI smoke tests (no full interactive session)."""

from __future__ import annotations

import asyncio

from clis import __version__
from clis.tui.app import ClisApp
from clis.tui.commands import list_help, search_commands, search_slash
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import collect_context_tags
from clis.tui.widgets.status_bar import StatusBar
from clis.tui.splash import WELCOME_STEPS, welcome_plain
from clis.tui.widgets.transcript import render_tool_text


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


def test_status_bar_keeps_turn_timing():
    bar = StatusBar()
    bar.update_status(state="idle", timing="model 1.00s · tools 0.20s · pack 0.01s")
    assert bar._timing.startswith("model 1.00s")
    assert "tools 0.20s" in str(bar.renderable)


def test_format_turn_timing():
    from clis.utils.timing import format_turn

    text = format_turn(10, 2500, 300)
    assert text == "model 2.50s · tools 0.30s · pack 0.01s"


def test_help_lists_commands():
    text = list_help()
    assert "/session" in text
    assert "Enter send" in text
    assert "Type /" in text


def test_search_commands():
    all_cmds = search_commands("")
    assert any(c.name == "model" for c in all_cmds)
    matches = search_commands("mod")
    assert matches and matches[0].name == "model"


def test_tool_card_matches_omp_fallback():
    from rich.console import Console

    body = "\n".join(f"line {i}" for i in range(1, 16))
    renderable = render_tool_text(
        "read_file",
        {"path": "src/app.py"},
        body,
        pending=False,
        success=True,
        expanded=False,
        frame="✔",
        width=80,
    )
    console = Console(width=80, record=True, force_terminal=True, highlight=False)
    with console.capture() as capture:
        console.print(renderable)
    out = capture.get()
    assert "╭─── read_file" in out
    assert "path=src/app.py" in out
    assert "Output" in out
    assert "showing 10 of 15" in out
    assert "⌃O" in out
    assert "line 15" in out
    assert "line 5" not in out
    assert "╰─── read_file" in out


def test_slash_completes_effort_and_config():
    effort = search_slash("/effort ")
    assert [item.name for item in effort] == ["off", "low", "medium", "high"]
    assert search_slash("/thinking h")[0].text == "/thinking high"
    keys = search_slash("/config set ")
    assert any(item.name == "model.reasoning_effort" for item in keys)
    assert any(item.name == "model.hide_thinking" for item in keys)
    values = search_slash("/config set model.hide_thinking ")
    assert [item.name for item in values] == ["true", "false"]


def test_welcome_mark_draws_then_rests():
    first = welcome_plain("0.1.0", 0)
    last = welcome_plain("0.1.0", WELCOME_STEPS - 1)
    assert first.count("█") < last.count("█")
    assert "█████  █████  ███  █████" in last
    assert "v0.1.0" in last
    assert "Enter" in last
    assert "████████████" not in last
    placed = welcome_plain("0.1.0", WELCOME_STEPS - 1, width=60)
    pads = []
    for line in placed.splitlines():
        if "█" not in line:
            continue
        pads.append(len(line) - len(line.lstrip(" ")))
    assert len(pads) == 5
    assert len(set(pads)) == 1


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


def test_slash_opens_command_list():
    """Typing / lists commands; Tab completes; Enter runs one without a model turn."""

    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            suggest = app.query_one("#command-suggest")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("/")
            await pilot.pause()
            assert composer.mode == "agent"
            assert composer._slash_open
            assert suggest.has_class("-visible")
            assert composer._slash_matches[0].name == "help"

            await pilot.press("down")
            await pilot.pause()
            assert composer._slash_index == 1
            highlighted = composer._slash_matches[1].name

            await pilot.press("tab")
            await pilot.pause()
            assert composer.input.text == f"/{highlighted}"

            composer.clear_input()
            await pilot.pause()
            for key in ("/", "v", "e", "r", "s", "i", "o", "n"):
                await pilot.press(key)
            await pilot.pause()
            assert composer._slash_matches[0].name == "version"
            await pilot.press("enter")
            await pilot.pause()
            assert not app._turn_active
            assert composer.input.text == ""
            blob = "\n".join(str(child.render()) for child in app.query_one("#messages").children)
            assert __version__ in blob

            for key in ("/", "z", "z", "z"):
                await pilot.press(key)
            await pilot.press("enter")
            await pilot.pause()
            assert not app._turn_active
            blob = "\n".join(str(child.render()) for child in app.query_one("#messages").children)
            assert "Unknown command" in blob

    asyncio.run(_t())


def test_composer_stays_on_agent():
    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("tab")
            await pilot.pause(0.1)
            assert composer.mode == "agent"

    asyncio.run(_t())


def test_composer_key_bindings():
    """Esc clears the agent input and Ctrl+C quits."""

    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("a", "b")
            await pilot.press("escape")
            await pilot.pause()
            if composer.input.text.strip():
                await pilot.press("escape")
                await pilot.pause()
            assert composer.input.text.strip() == ""

            await pilot.press("ctrl+c")
            await pilot.pause()
            assert not app.is_running

    asyncio.run(_t())
