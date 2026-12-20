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
    rendered = str(bar.renderable)
    assert bar._model == "test-model"
    assert bar._state == "idle"
    assert "session:" not in rendered
    assert "CLIS" not in rendered
    assert "test-model" in rendered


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
    assert "Enter opens the next option or runs" in text
    assert "Choose other" in text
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
    from clis.tui.commands import SlashContext, menu_footer

    effort = search_slash("/effort ")
    assert [item.name for item in effort.rows] == ["off", "low", "medium", "high"]
    assert effort.question == "Choose a thinking level"
    assert "Enter apply" in menu_footer(effort, effort.rows[0])
    assert search_slash("/thinking h").rows[0].text == "/thinking high"
    keys = search_slash("/config set ")
    assert any(item.name == "model.reasoning_effort" for item in keys.rows)
    assert any(item.name == "model.hide_thinking" for item in keys.rows)
    assert "Choose a setting" in keys.question
    values = search_slash("/config set model.hide_thinking ")
    assert [item.name for item in values.rows] == ["true", "false"]
    commands = search_slash("/")
    effort_row = next(row for row in commands.rows if row.name == "effort")
    assert "Enter next" in menu_footer(commands, effort_row)


def test_slash_options_cover_ports_context_and_restart():
    from clis.tui.commands import OTHER_NAME, SlashContext

    ports = search_slash("/port ")
    assert [item.name for item in ports.rows[:4]] == ["11434", "8080", "8000", "9931"]
    assert ports.rows[-1].name == OTHER_NAME
    assert ports.rows[-1].label == "other"
    current = search_slash("/port ", SlashContext(port="9000"))
    assert any(item.name == "9000" and "current" in item.description for item in current.rows)

    ollama = search_slash("/context ", SlashContext(provider="ollama", context="256k"))
    assert ollama.rows[0].action == "run"
    assert any("current" in item.description for item in ollama.rows if item.name == "256k")
    strata = search_slash("/context 256k ", SlashContext(provider="strata"))
    assert [item.name for item in strata.rows] == ["save", "--restart"]
    assert strata.rows[1].text == "/context 256k --restart"
    assert strata.question == "Save the setting, or relaunch the server"

    kv = search_slash("/kv ", SlashContext(provider="ollama"))
    assert "Only strata uses this" in kv.question
    assert [item.name for item in search_slash("/zzz").rows] == []


def test_slash_live_catalog_and_probe_merge():
    from clis.tui.commands import (
        SlashContext,
        highlight_index,
        live_catalog_kind,
        merge_model_probe,
    )

    assert live_catalog_kind("/model ") == "models"
    assert live_catalog_kind("/model") == ""
    assert live_catalog_kind("/runtime ol") == "runtime"
    assert live_catalog_kind("/config set model.name ") == "models"
    assert live_catalog_kind("/config set provider ") == "runtime"
    assert live_catalog_kind("/resume ") == "sessions"
    assert live_catalog_kind("/effort ") == ""

    listed = search_slash(
        "/model ",
        SlashContext(models=("alpha", "beta"), models_state="ready", model="beta"),
    )
    index, missing = highlight_index(listed.rows, "beta", 0)
    assert not missing and listed.rows[index].name == "beta"
    grown = search_slash(
        "/model ",
        SlashContext(models=("alpha", "beta", "gamma"), models_state="ready", model="beta"),
    )
    index, missing = highlight_index(grown.rows, "beta", index)
    assert not missing and grown.rows[index].name == "beta"

    kept, state, note = merge_model_probe(("alpha", "beta"), ok=False, running=False, models=[])
    assert kept == ("alpha", "beta")
    assert state == "error"
    assert "last list" in note
    failed = search_slash(
        "/model ",
        SlashContext(models=kept, models_state=state, refresh_note=note, model="beta"),
    )
    assert [item.name for item in failed.rows if item.action != "other"] == ["alpha", "beta"]
    assert "last list" in failed.question

    empty = search_slash("/resume ", SlashContext(sessions_loaded=True))
    assert empty.question == "No saved sessions"
    assert empty.footer_override == "Esc back"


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
    assert "model" in keys
    assert "env" not in keys
    assert "version" not in keys
    assert "session" not in keys
    assert "os" not in keys
    assert all(t.value for t in tags)


def _transcript(app) -> str:
    return "\n".join(str(child.render()) for child in app.query_one("#messages").children)


def test_slash_opens_command_list(tmp_path):
    """Typing / opens the selector. A thinking choice stays out of the transcript."""
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            selector = app.query_one("#slash-selector")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("/")
            await pilot.pause()
            assert composer.mode == "agent"
            assert selector.is_open
            assert selector.has_focus
            assert selector.matches[0].name == "help"
            footer = str(selector.query_one("#selector-footer").render())
            assert "Enter apply" in footer

            await pilot.press("down")
            await pilot.pause()
            assert selector.index == 1
            assert selector.matches[1].name == "effort"
            await pilot.press("tab")
            await pilot.pause()
            assert selector.draft == "/effort "
            assert [item.name for item in selector.matches] == [
                "off",
                "low",
                "medium",
                "high",
            ]
            title = str(selector.query_one("#selector-title").render())
            assert "Choose a thinking level" in title

            await pilot.press("h", "enter")
            await pilot.pause()
            assert not app._turn_active
            assert "Thinking" not in _transcript(app)
            assert "Thinking" in selector.note

            for _ in range(4):
                if not selector.is_open:
                    break
                await pilot.press("escape")
                await pilot.pause()
            assert not selector.is_open
            for key in ("/", "z", "z", "z"):
                await pilot.press(key)
            await pilot.press("enter")
            await pilot.pause()
            assert selector.is_open
            assert selector.draft == "/zzz"
            assert not app._turn_active
            footer = str(selector.query_one("#selector-footer").render())
            assert "No matching option" in footer or "Unknown command" in selector.note

            await pilot.press("escape")
            await pilot.pause()
            assert not selector.is_open
            assert composer.input.has_focus
            for key in ("/", "v", "e", "r", "s", "i", "o", "n", "enter"):
                await pilot.press(key)
            await pilot.pause()
            assert __version__ in selector.view_body
            assert f"CLIS {__version__}" not in _transcript(app)
            await pilot.press("escape")
            await pilot.pause()
            assert not selector.is_open
            assert composer.input.has_focus

    asyncio.run(_t())


def test_slash_escape_other_and_catalog_refresh(tmp_path):
    """Esc steps back, other accepts a typed value, and a refresh keeps the highlight."""
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            selector = app.query_one("#slash-selector")
            composer.focus_input()
            await pilot.pause()
            for key in ("/", "c", "o", "n", "f", "i", "g", "enter", "s", "e", "t", "enter"):
                await pilot.press(key)
            await pilot.pause()
            assert selector.draft == "/config set "
            assert any(item.name == "model.name" for item in selector.matches)
            await pilot.press("escape")
            await pilot.pause()
            assert selector.draft == "/config "
            await pilot.press("escape")
            await pilot.pause()
            assert selector.draft == "/"
            await pilot.press("escape")
            await pilot.pause()
            assert not selector.is_open
            assert composer.input.text == ""
            assert composer.input.has_focus

            for key in ("/", "p", "o", "r", "t", "enter", "o", "t", "h", "e", "r", "enter"):
                await pilot.press(key)
                await pilot.pause()
            assert selector.draft == "/port " or selector.custom
            assert selector.custom
            footer = str(selector.query_one("#selector-footer").render())
            assert "Type a value" in footer
            for key in ("9", "0", "0", "1", "enter"):
                await pilot.press(key)
            await pilot.pause()
            assert "9001" not in _transcript(app)
            assert "9001" in selector.note or "9001" in selector.view_body

            for _ in range(4):
                if not selector.is_open:
                    break
                await pilot.press("escape")
                await pilot.pause()
            assert not selector.is_open
            for key in ("/", "m", "o", "d", "e", "l", "space"):
                await pilot.press(key)
            await pilot.pause()
            app._stop_live_refresh()
            selector.update_live(
                models=("alpha", "beta"),
                model="",
                models_state="ready",
                refresh_note="Updated just now",
            )
            await pilot.pause()
            await pilot.press("down")
            await pilot.pause()
            assert selector.matches[selector.index].name == "beta"
            selector.update_live(
                models=("alpha", "beta", "gamma"),
                models_state="ready",
                refresh_note="Updated just now",
            )
            await pilot.pause()
            assert selector.matches[selector.index].name == "beta"
            selector.update_live(
                models=("alpha", "gamma"),
                models_state="error",
                refresh_note="Server not running · showing the last list",
            )
            await pilot.pause()
            names = [item.name for item in selector.matches if item.action != "other"]
            assert names == ["alpha", "gamma"]
            assert selector.missing
            footer = str(selector.query_one("#selector-footer").render())
            assert "no longer listed" in footer

    asyncio.run(_t())


def test_settings_updates_the_current_value(tmp_path):
    """/settings changes one value and shows the new current value on the list."""
    from clis.config import ConfigManager

    async def _t():
        manager = ConfigManager(tmp_path)
        app = ClisApp(config_manager=manager)
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            selector = app.query_one("#slash-selector")
            composer.focus_input()
            await pilot.pause()
            for key in ("/", "s", "e", "t", "t", "i", "n", "g", "s", "enter"):
                await pilot.press(key)
            await pilot.pause()
            assert selector.draft == "/settings "
            row = next(item for item in selector.matches if item.name == "model.temperature")
            before = row.description
            # Move to temperature and choose the other preset.
            while selector.matches[selector.index].name != "model.temperature":
                await pilot.press("down")
                await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            target = "0.7" if before != "0.7" else "1.0"
            while selector.matches[selector.index].name != target:
                await pilot.press("down")
                await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert selector.draft == "/settings "
            updated = next(item for item in selector.matches if item.name == "model.temperature")
            assert updated.description == target
            assert target not in _transcript(app) or "Set model.temperature" not in _transcript(app)
            assert str(manager.load_llm_config().model.temperature) in (target, str(float(target)))

    asyncio.run(_t())


def test_tree_keeps_the_old_branch(tmp_path):
    """Choosing a user entry restores it. A later send becomes another branch."""
    from clis.config import ConfigManager
    from clis.session.models import Session
    from clis.session.store import SessionStore

    store = SessionStore(base_dir=tmp_path)
    session = Session(cwd=str(tmp_path), id="treebranch01")
    first = session.add_message("user", "first question")
    session.add_message("assistant", "first answer")
    store.save(session)

    async def _t():
        app = ClisApp(session=session, config_manager=ConfigManager(tmp_path))
        app.session_manager.store = store
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            selector = app.query_one("#slash-selector")
            composer.focus_input()
            await pilot.pause()
            for key in ("/", "t", "r", "e", "e", "enter"):
                await pilot.press(key)
            await pilot.pause()
            assert selector.draft == "/tree "
            assert any(item.name == first.id for item in selector.matches)
            while selector.matches[selector.index].name != first.id:
                await pilot.press("down")
                await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert not selector.is_open
            assert composer.input.text == "first question"
            assert "first answer" not in _transcript(app)

            def _run(text: str):
                app.session.add_message("user", text)
                app.session_manager.save(app.session)
                return iter(())

            app.agent.run_turn = _run
            composer.input.load_text("second question")
            await pilot.press("enter")
            await pilot.pause()
            loaded = store.load("treebranch01")
            assert loaded is not None
            contents = [message.content for message in loaded.entries]
            assert "first answer" in contents
            assert "second question" in contents
            parents = {message.content: message.parent_id for message in loaded.entries}
            assert parents["second question"] is None
            assert parents["first answer"] == first.id
            assert [message.content for message in loaded.messages] == ["second question"]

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
    """Esc or Ctrl+C clears a draft. Ctrl+C quits only on the next press when empty."""

    async def _t():
        app = ClisApp()
        async with app.run_test() as pilot:
            composer = app.query_one("#composer")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("a", "b")
            await pilot.press("ctrl+c")
            await pilot.pause()
            assert app.is_running
            assert composer.input.text == ""

            await pilot.press("ctrl+c")
            await pilot.pause()
            assert app.is_running

            await pilot.press("ctrl+c")
            await pilot.pause()
            assert not app.is_running

    asyncio.run(_t())
