"""Tests for read-only history + CLIS shell completer."""

from __future__ import annotations

from pathlib import Path

from clis.tui.shell_complete import (
    apply_completion,
    clear_path_cache,
    complete_commands,
    complete_paths,
    complete_shell_line,
)
from clis.tui.shell_history import (
    clear_history_cache,
    load_history_index,
    parse_history_line,
)


def test_parse_zsh_extended_history():
    assert parse_history_line(": 1690000000:0;git status") == "git status"
    assert parse_history_line("echo hello") == "echo hello"
    assert parse_history_line("# comment") is None
    assert parse_history_line("") is None


def test_load_history_index_from_file(tmp_path: Path):
    clear_history_cache()
    hist = tmp_path / ".zsh_history"
    hist.write_text(
        ": 1:0;git status\n"
        ": 2:0;git status\n"
        ": 3:0;ls -la\n"
        "echo once\n",
        encoding="utf-8",
    )
    index = load_history_index(force=True, paths=[hist])
    assert index.source == str(hist)
    assert index.first_words["git"] >= 2
    assert index.commands["git status"] == 2
    hits = index.score_line_prefix("git")
    assert hits and hits[0][0].startswith("git")
    clear_history_cache()


def test_complete_paths(tmp_path: Path):
    (tmp_path / "alpha.txt").write_text("a", encoding="utf-8")
    (tmp_path / "beta").mkdir()
    matches = complete_paths("a", cwd=str(tmp_path), limit=10)
    assert any(m.replacement.startswith("alpha") for m in matches)
    dir_matches = complete_paths("b", cwd=str(tmp_path), limit=10)
    assert any(m.replacement.startswith("beta") for m in dir_matches)


def test_complete_commands_prefix():
    clear_path_cache()
    matches = complete_commands("ech", limit=20)
    # Most systems have `echo`
    assert any(m.replacement == "echo" for m in matches)


def test_complete_shell_line_and_apply(tmp_path: Path):
    clear_history_cache()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x", encoding="utf-8")
    line = "ls src/ma"
    matches = complete_shell_line(line, cwd=str(tmp_path), limit=10)
    assert matches
    applied = apply_completion(line, matches[0])
    assert "src/" in applied or "main" in applied


def test_history_boost_in_complete(tmp_path: Path):
    clear_history_cache()
    clear_path_cache()
    hist = tmp_path / "hist"
    # Fake a frequently used first word that exists on PATH
    hist.write_text(": 1:0;echo hello\n" * 5, encoding="utf-8")
    index = load_history_index(force=True, paths=[hist])
    matches = complete_commands("ech", history=index, limit=10)
    assert matches
    echo = next(m for m in matches if m.replacement == "echo")
    assert echo.score > 1000
    clear_history_cache()


def test_ghost_suffix_extends_typed_prefix():
    """Warp-style ghost must be a strict suffix of the applied line."""
    clear_path_cache()
    line = "ech"
    matches = complete_shell_line(line, cwd=".", limit=1)
    assert matches
    full = apply_completion(line, matches[0])
    assert full.startswith(line)
    assert full != line
    suffix = full[len(line) :]
    assert suffix
    assert line + suffix == full
