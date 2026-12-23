"""Lightweight TUI smoke tests (no full interactive session)."""

from __future__ import annotations

import asyncio

from clis import __version__
from clis.tui.app import ClisApp
from clis.tui.commands import list_help, search_commands, search_slash
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import collect_context_tags
from clis.tui.widgets.prompt_tags import PromptTags
from clis.tui.splash import WELCOME_STEPS, welcome_plain
from clis.tui.widgets.transcript import render_tool_text


def test_clis_app_constructs():
    app = ClisApp()
    assert app.TITLE == "CLIS"
    assert app.session.id
    assert app.agent is not None


def _screen_text(app: ClisApp) -> str:
    strips = list(app.screen._compositor.render_strips())
    return "\n".join(strip.text for strip in strips)


def _prompt_text(app: ClisApp) -> str:
    return str(app.query_one("#prompt-tags-row").renderable)


def test_prompt_tags_update():
    tags = PromptTags()
    tags.update_status(model="test-model", session_id="abc", cwd="/tmp", state="idle")
    rendered = tags._row_markup
    assert tags._model == "test-model"
    assert tags._state == "idle"
    assert "session:" not in rendered
    assert "CLIS" not in rendered
    assert "test-model" in rendered


def test_prompt_tags_paint_on_screen(tmp_path):
    from clis.config import ConfigManager
    from clis.session.models import Session

    async def _t():
        session = Session(id="paint1", cwd=str(tmp_path))
        app = ClisApp(session=session, config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            assert not app.query("#status")
            tags = app.query_one("#prompt-tags", PromptTags)
            prompt = _prompt_text(app)
            assert tags._model in prompt
            assert tags._model in _screen_text(app)
            top = list(app.screen._compositor.render_strips())[0].text
            assert "idle" not in top

    asyncio.run(_t())


def test_prompt_tags_keep_turn_timing():
    tags = PromptTags()
    tags.refresh_tags(cwd="/tmp", model="test-model")
    tags.update_status(state="idle", timing="model 1.00s · tools 0.20s · pack 0.01s")
    assert tags._timing.startswith("model 1.00s")
    assert "tools 0.20s" in tags._row_markup


def test_prompt_tags_spin_while_waiting():
    tags = PromptTags()
    tags.update_status(model="test-model", cwd="/tmp", state="reading ~12k · 3s")
    rendered = tags._row_markup
    assert "reading ~12k · 3s" in rendered
    assert any(frame in rendered for frame in ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"))
    tags.update_status(state="idle")
    idle = tags._row_markup
    assert "idle" not in idle
    assert "⠋" not in idle


def test_prompt_tags_show_wait_elapsed():
    import time

    tags = PromptTags()
    tags.update_status(model="test-model", cwd="/tmp", state="preparing runtime")
    tags._phase_started = time.monotonic() - 4
    tags._render_row()
    rendered = tags._row_markup
    assert "preparing runtime · 4s" in rendered
    tags.update_status(state="reading ~12k · 3s")
    kept = tags._row_markup
    assert "reading ~12k · 3s" in kept
    assert "reading ~12k · 3s ·" not in kept


def test_enter_keeps_runtime_load_status(tmp_path):
    from clis.agent.session_agent import AgentEvent
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        app.run_agent_turn = lambda text: None
        async with app.run_test() as pilot:
            status = app.query_one("#prompt-tags", PromptTags)
            app._runtime_loading = True
            status.update_status(state="loading ollama · loading model · 4s")
            app._start_turn("hello")
            await pilot.pause()
            assert status._state.startswith("loading ollama")
            app._apply_event(
                AgentEvent(type="status", content="starting", meta={"phase": "starting"})
            )
            assert status._state.startswith("loading ollama")
            app._turn_active = False

    asyncio.run(_t())


def test_enter_shows_starting_status(tmp_path):
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        app.run_agent_turn = lambda text: None
        async with app.run_test() as pilot:
            app._start_turn("hello")
            await pilot.pause()
            status = app.query_one("#prompt-tags", PromptTags)
            assert status._state == "starting"
            prompt = _prompt_text(app)
            assert "starting" in prompt
            assert "starting" in _screen_text(app)
            cwd = app.session.cwd or ""
            path_hint = cwd.rstrip("/").rsplit("/", 1)[-1] if cwd else ""
            if path_hint:
                assert prompt.find(path_hint) < prompt.find("starting")
            app._turn_active = False

    asyncio.run(_t())


def test_prompt_tags_keep_wait_state_on_narrow_screen(tmp_path):
    from clis.config import ConfigManager
    from clis.session.models import Session

    async def _t():
        session = Session(id="narrow1", cwd="/Users/eskiyin/Projects/clis")
        app = ClisApp(session=session, config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            status = app.query_one("#prompt-tags", PromptTags)
            status.update_status(
                model="qwen4-35b-a3b-ultra",
                cwd="/Users/eskiyin/Projects/clis",
                state="reading ~1.5k · 1.5k / 256k",
            )
            await pilot.pause()
            prompt = _prompt_text(app)
            assert "reading ~1.5k" in prompt
            assert prompt.find("clis") < prompt.find("reading ~1.5k")
            assert "reading ~1.5k" in _screen_text(app)

    asyncio.run(_t())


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
    names = [c.name for c in all_cmds]
    assert "model" in names
    assert "doctor" in names
    assert "version" in names
    assert "exit" in names
    assert "load-mode" in names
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
    import re

    out = re.sub(r"\x1b\[[0-9;]*m", "", capture.get())
    assert "╭─── read_file" in out
    assert "path=src/app.py" in out
    assert "Output" in out
    assert "showing 10 of 15" in out
    assert "⌃O" in out
    assert "line 15" in out
    assert "line 5" not in out
    assert "╰─── read_file" in out


def test_execute_command_card_highlights_and_keeps_columns():
    import re

    from rich.console import Console

    from clis.tui.widgets.transcript import render_tool_text, tool_body_renderables

    command = "ps aux -H | head -20"
    body = tool_body_renderables({"command": command})
    styles = {span.style for span in body[0].spans}
    assert len(styles) > 1
    assert "ps" in body[0].plain

    row = "eskiyin           19337   0.0  0.0 336487956   4752   ??  S     3:00PM  /Applications/QQ.app/Contents/MacOS/QQ Helper"
    renderable = render_tool_text(
        "execute_command",
        {"command": command},
        row,
        pending=False,
        success=True,
        expanded=True,
        frame="✔",
        width=72,
    )
    console = Console(width=72, record=True, force_terminal=True, highlight=False)
    with console.capture() as capture:
        console.print(renderable)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capture.get())
    assert "eskiyin           19337" in plain
    assert "QQ Helper" in plain


def test_read_file_card_numbers_and_highlights_source():
    import re

    from rich.console import Console

    from clis.tui.widgets.transcript import render_tool_text

    source = "def foo():\n    return 1\n"
    stored = "[tool read_file] success=true path=src/demo.py\n" + source
    renderable = render_tool_text(
        "read_file",
        {"path": "src/demo.py"},
        stored,
        pending=False,
        success=True,
        expanded=True,
        frame="✔",
        width=80,
    )
    console = Console(width=80, record=True, force_terminal=True, highlight=False)
    with console.capture() as capture:
        console.print(renderable)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capture.get())
    assert "[tool read_file]" not in plain
    assert "1 │ def foo():" in plain
    assert "2 │     return 1" in plain


def test_json_tool_output_is_pretty():
    import re

    from rich.console import Console

    from clis.tui.widgets.transcript import render_tool_text

    renderable = render_tool_text(
        "execute_command",
        {"command": "python3 -c 'print(1)'"},
        '{"n":3,"ok":true}',
        pending=False,
        success=True,
        expanded=True,
        frame="✔",
        width=80,
    )
    console = Console(width=80, record=True, force_terminal=True, highlight=False)
    with console.capture() as capture:
        console.print(renderable)
    plain = re.sub(r"\x1b\[[0-9;]*m", "", capture.get())
    assert '"n": 3' in plain
    assert '"ok": true' in plain


def test_assistant_markdown_uses_code_theme():
    from clis.tui.widgets.transcript import TranscriptRow

    row = TranscriptRow("```python\ndef foo():\n    return 1\n```", role="assistant")
    renderable = row.render()
    assert getattr(renderable, "code_theme", "") in ("monokai", "ansi_light")


def test_user_row_keeps_prompt_marker():
    from rich.console import Console

    from clis.tui.widgets.transcript import TranscriptRow

    row = TranscriptRow("split the input from the reply", role="user")
    console = Console(width=60, record=True, highlight=False)
    with console.capture() as capture:
        console.print(row.render())
    plain = capture.get()
    assert "❯" in plain
    assert "split the input from the reply" in plain
    assistant = TranscriptRow("split the input from the reply", role="assistant")
    with console.capture() as capture:
        console.print(assistant.render())
    assert "❯" not in capture.get()


def test_user_message_background_follows_theme():
    from clis.tui.theme import user_message_background

    assert user_message_background("textual-ansi", "dark") == "ansi_bright_black"
    assert user_message_background("textual-ansi", "unknown") == "ansi_bright_black"
    assert user_message_background("textual-ansi", "light") == "ansi_white"
    assert user_message_background("textual-dark", "light") == "#373737"
    assert user_message_background("textual-light", "dark") == "#f0f0f0"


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


def test_extract_selection_copies_dragged_span():
    from types import SimpleNamespace

    from clis.tui.widgets.message_list import extract_selection

    lines = [
        "status bar",
        "  hello world",
        "  second line",
        "composer",
    ]
    region = SimpleNamespace(x=0, y=1, width=20, height=2)
    text = extract_selection(lines, (2, 1), (8, 2), region)
    assert text == "hello world\n  second"


def test_extract_selection_uses_cell_columns_for_wide_text():
    from types import SimpleNamespace

    from clis.tui.widgets.message_list import extract_selection

    lines = ["  复制这段回答"]
    region = SimpleNamespace(x=0, y=0, width=20, height=1)
    # Two leading spaces, then each CJK glyph occupies two cells.
    text = extract_selection(lines, (2, 0), (6, 0), region)
    assert text == "复制"


def test_copy_text_uses_pbcopy(monkeypatch):
    from clis.tui import clipboard

    seen = {}

    def fake_run(argv, input=None, check=False):
        seen["argv"] = argv
        seen["input"] = input
        return None

    monkeypatch.setattr(clipboard.sys, "platform", "darwin")
    monkeypatch.setattr(clipboard.subprocess, "run", fake_run)
    assert clipboard.copy_text("copied body")
    assert seen["argv"] == ["pbcopy"]
    assert seen["input"] == b"copied body"


def test_clis_icon_png_writes(tmp_path, monkeypatch):
    from clis.tui import macos_icon

    monkeypatch.setattr(macos_icon, "get_clis_dir", lambda: tmp_path)
    path = macos_icon._icon_path()
    macos_icon._write_png(path, macos_icon._render_icon(64))
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert path.stat().st_size > 100


def test_transcript_selection_copies_on_ctrl_c(tmp_path, monkeypatch):
    from clis.config import ConfigManager
    from clis.tui.widgets.message_list import MessageList

    copied = {}

    def fake_copy(text, app=None):
        copied["text"] = text
        return True

    monkeypatch.setattr("clis.tui.clipboard.copy_text", fake_copy)

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            messages = app.query_one("#messages", MessageList)
            messages.add_message("assistant", "copy this answer")
            await pilot.pause()
            strips = list(app.screen._compositor.render_strips())
            target = None
            for y, strip in enumerate(strips):
                if "copy this answer" in strip.text:
                    target = (strip.text.find("copy this answer"), y)
                    break
            assert target is not None
            messages._sel_start = target
            messages._sel_end = (target[0] + len("copy this answer"), target[1])
            app.action_ctrl_c()
            assert copied.get("text") == "copy this answer"

    asyncio.run(_t())


def test_transcript_drag_copies_selected_text(tmp_path, monkeypatch):
    from clis.config import ConfigManager
    from clis.tui.widgets.message_list import MessageList

    copied = {}

    def fake_copy(text, app=None):
        copied["text"] = text
        return True

    monkeypatch.setattr("clis.tui.clipboard.copy_text", fake_copy)

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            messages = app.query_one("#messages", MessageList)
            messages.add_message("assistant", "copy this answer from the transcript")
            await pilot.pause()
            strips = list(app.screen._compositor.render_strips())
            target = None
            for y, strip in enumerate(strips):
                if "copy this answer" in strip.text:
                    target = (strip.text.find("copy this answer"), y)
                    break
            assert target is not None
            x, y = target
            ox = x - messages.region.x
            oy = y - messages.region.y
            width = len("copy this answer")
            await pilot.mouse_down(messages, offset=(ox, oy))
            await pilot.hover(messages, offset=(ox + width, oy))
            await pilot.mouse_up(messages, offset=(ox + width, oy))
            await pilot.pause()
            assert messages.selected_text() == "copy this answer"
            app.action_copy_selection()
            assert copied.get("text") == "copy this answer"

    asyncio.run(_t())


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


def _visible_lines(app):
    lines = []
    for strip in app.screen._compositor.render_strips():
        lines.append("".join(segment.text for segment in strip).rstrip())
    return lines


def test_permission_prompt_keeps_choices_on_screen(tmp_path):
    """A long edit preview stays compact so Allow and Deny remain visible."""
    from clis.agent.session_agent import AgentEvent
    from clis.config import ConfigManager
    from clis.tui.widgets.transcript import render_diff_preview

    preview = "\n".join(
        [
            "+8 -0",
            "--- a/branch-status.sh",
            "+++ b/branch-status.sh",
            "@@ -73,11 +73,19 @@",
            " fi",
            "+  # empty repo",
            '+  if ! git -C "$repo" rev-parse --verify -q HEAD >/dev/null; then',
            "+    continue",
            "+  fi",
        ]
        + [f"+  extra {index}" for index in range(12)]
    )
    colored = render_diff_preview(preview)
    styles = {str(span.style) for span in colored.spans}
    assert any("green" in style for style in styles)
    assert any("cyan" in style for style in styles)

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(100, 24)) as pilot:
            app._open_permission(
                AgentEvent(
                    type="permission",
                    content="Apply edit to branch-status.sh?",
                    meta={
                        "tool": "edit_file",
                        "params": {"path": "branch-status.sh"},
                        "preview": preview,
                    },
                )
            )
            await pilot.pause()
            selector = app.query_one("#slash-selector")
            visible = "\n".join(_visible_lines(app))
            assert selector.is_open
            assert "Apply edit to branch-status.sh?" in visible
            assert "DRY RUN" not in visible
            assert "dry_run=true" not in visible
            assert "Allow once" in visible
            assert "Allow session" in visible
            assert "Deny" in visible
            assert "Enter apply" in visible
            assert "No matching option" not in visible
            options = selector.query_one("#selector-options")
            assert options.region.y + options.region.height <= 24
            before = selector.index
            await pilot.press("down")
            await pilot.pause()
            assert selector.index == before + 1

    asyncio.run(_t())


def test_window_return_keeps_composer_and_permission_focus(tmp_path):
    """Returning from another window or tab keeps keys on the input or the selector."""
    from textual.events import AppBlur, AppFocus

    from clis.agent.session_agent import AgentEvent
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(100, 24)) as pilot:
            composer = app.query_one("#composer")
            composer.focus_input()
            await pilot.pause()
            await pilot.press("a")
            await pilot.pause()
            assert composer.input.text == "a"

            await app._on_app_blur(AppBlur())
            await pilot.pause()
            await app._on_app_focus(AppFocus())
            await pilot.pause()
            assert composer.input.has_focus
            await pilot.press("b")
            await pilot.pause()
            assert composer.input.text == "ab"

            await app._on_app_blur(AppBlur())
            await pilot.pause()
            await pilot.click("#messages")
            await pilot.pause()
            assert composer.input.has_focus
            await pilot.press("c")
            await pilot.pause()
            assert composer.input.text == "abc"

            app._open_permission(
                AgentEvent(
                    type="permission",
                    content="Apply edit to note.txt?",
                    meta={
                        "tool": "edit_file",
                        "params": {"path": "note.txt"},
                        "preview": "+1 -0\n+hello",
                    },
                )
            )
            await pilot.pause()
            selector = app.query_one("#slash-selector")
            assert selector.has_focus
            await app._on_app_blur(AppBlur())
            await pilot.pause()
            await pilot.click("#messages")
            await pilot.pause()
            assert selector.has_focus
            before = selector.index
            await pilot.press("down")
            await pilot.pause()
            assert selector.index == before + 1

    asyncio.run(_t())


def test_composer_empty_line_shows_prompt(tmp_path):
    """The empty composer line reads ❯ / for commands."""
    from clis.config import ConfigManager

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            composer = app.query_one("#composer")
            prompt = str(composer.query_one("#composer-prompt").renderable)
            placeholder = str(composer.query_one("#composer-placeholder").renderable)
            assert "❯" in prompt
            assert placeholder == "/ for commands"
            composer.focus_input()
            await pilot.pause()
            await pilot.press("h")
            await pilot.pause()
            assert composer.input.text == "h"
            assert composer.query_one("#composer-placeholder").display is False
            composer.clear_input()
            await pilot.pause()
            await pilot.press("/")
            await pilot.pause()
            selector = app.query_one("#slash-selector")
            draft = str(selector.query_one("#selector-draft").renderable)
            assert selector.is_open
            assert "❯" in draft
            assert "/" in draft

    asyncio.run(_t())


def test_sent_user_message_uses_filled_bar(tmp_path):
    """A sent user message is a ❯ row on a filled bar."""
    from clis.config import ConfigManager
    from clis.tui.widgets.transcript import TranscriptRow

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            composer = app.query_one("#composer")
            prompt = str(composer.query_one("#composer-prompt").renderable)
            assert "❯" in prompt
            messages = app.query_one("#messages")
            messages.add_message("user", "split the input from the reply")
            messages.add_message("assistant", "the reply stays on the terminal background")
            await pilot.pause()
            user = app.query_one("TranscriptRow.msg-user", TranscriptRow)
            assistant = app.query_one("TranscriptRow.msg-assistant", TranscriptRow)
            from rich.console import Console

            console = Console(width=60, record=True, highlight=False)
            with console.capture() as capture:
                console.print(user.render())
            assert "❯" in capture.get()
            assert user.styles.background != assistant.styles.background
            filled = user.styles.background
            assert filled.hex.lower() in (
                "#808080",
                "#ffffff",
                "#373737",
                "#f0f0f0",
            ) or filled.ansi in (
                7,
                8,
            )

    asyncio.run(_t())


def test_stream_follows_only_while_pinned_to_bottom(tmp_path):
    from clis.config import ConfigManager
    from clis.tui.widgets.message_list import MessageList

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test(size=(80, 24)) as pilot:
            messages = app.query_one("#messages", MessageList)
            for index in range(30):
                messages.add_message("assistant", f"earlier line {index}\n" * 3)
            await pilot.pause()
            assert messages.max_scroll_y > 0
            assert messages._follow_end
            assert messages._at_scroll_end()

            messages.scroll_to(y=0, animate=False, immediate=True)
            await pilot.pause()
            held = messages.scroll_y
            assert held < messages.max_scroll_y
            assert not messages._follow_end

            messages.append_stream("assistant", "new tokens while reading history")
            await pilot.pause()
            assert messages.scroll_y == held
            assert not messages._at_scroll_end()

            messages.scroll_end(animate=False, immediate=True)
            await pilot.pause()
            assert messages._follow_end
            messages.append_stream("assistant", " more tokens after returning")
            await pilot.pause()
            assert messages._at_scroll_end()

    asyncio.run(_t())
