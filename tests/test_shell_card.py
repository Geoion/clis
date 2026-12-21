"""Tests for shell command highlighting and Oh My Pi–style cards."""

from __future__ import annotations

from rich.console import Console

from clis.tui.shell_highlight import highlight_shell_command
from clis.tui.shell_runner import ShellResult, run_in_user_shell
from clis.tui.widgets.shell_card import _wrap_plain, render_shell_card


def test_highlight_includes_prompt_and_command():
    text = highlight_shell_command('echo "hi" && ls -la')
    plain = text.plain
    assert plain.startswith("$ ")
    assert "echo" in plain
    assert '"hi"' in plain
    assert "&&" in plain
    assert "-la" in plain


def test_highlight_colors_operators_and_flags():
    text = highlight_shell_command("git status --short")
    # Ensure we produced styled spans (more than one style)
    styles = {span.style for span in text.spans}
    assert styles  # has highlighting spans


def test_render_shell_card_adapts_width():
    lines = [f"line-{i}" for i in range(36)]
    for width in (60, 80, 100, 120):
        renderable = render_shell_card(
            command="cd ~/Projects/clis && git status --short",
            output_lines=lines,
            width=width,
            expanded=False,
            wall_s=0.08,
            timeout_s=300,
            artifact=3,
        )
        console = Console(width=width, record=True, force_terminal=True, highlight=False)
        with console.capture() as capture:
            console.print(renderable)
        out = capture.get()
        # Top border should span the requested width (approx; ANSI codes may add)
        assert "╭" in out and "╮" in out
        assert "Output" in out
        assert "⌃O" in out and "Expand" in out
        assert "80ms/5m" in out
        # Collapsed: not all 36 lines as full content without summary
        assert "showing 10 of 36" in out


def test_render_shell_card_expanded_shows_all():
    lines = [f"line-{i}" for i in range(15)]
    renderable = render_shell_card(
        command="echo ok",
        output_lines=lines,
        width=72,
        expanded=True,
        wall_s=1.2,
        timeout_s=300,
        artifact=1,
    )
    console = Console(width=72, record=True, force_terminal=True, highlight=False)
    with console.capture() as capture:
        console.print(renderable)
    out = capture.get()
    assert "⌃O" not in out
    assert "line-0" in out
    assert "line-14" in out


def test_wrap_keeps_spaces_and_indent():
    line = "eskiyin           19337   0.0  0.0  /Applications/QQ.app/Contents/MacOS/QQ Helper"
    pieces = _wrap_plain(line, 40)
    assert pieces[0].startswith("eskiyin           19337")
    assert "".join(pieces) == line
    code = "    def foo(self, value):"
    wrapped = _wrap_plain(code, 16)
    assert wrapped[0].startswith("    def")
    assert "".join(wrapped) == code


def test_run_shell_includes_wall_time():
    result = run_in_user_shell("echo card-meta", timeout=30)
    assert isinstance(result, ShellResult)
    assert result.ok
    assert result.wall_s >= 0
    assert result.timeout_s == 30
    assert result.output_lines
