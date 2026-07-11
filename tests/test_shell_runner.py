"""Tests for user-shell command runner."""

from __future__ import annotations

from clis.tui.shell_runner import resolve_shell_path, run_in_user_shell


def test_resolve_shell_path():
    shell = resolve_shell_path()
    assert shell
    assert "zsh" in shell or "bash" in shell or "sh" in shell or "powershell" in shell.lower()


def test_run_simple_echo():
    result = run_in_user_shell("echo clis-shell-ok", timeout=10)
    assert result.ok
    assert "clis-shell-ok" in result.stdout
    assert result.shell
