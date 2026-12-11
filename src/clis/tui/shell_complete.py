"""
CLIS-owned shell completer (option C).

Completes:
  - command names from PATH (+ history first-word boost)
  - file / directory paths (cwd, absolute, ``~/``, ``./``)
  - optional full-line suggestions from history when the line is a prefix

Does not spawn interactive zsh. Tab stays reserved for mode switching;
call this from Ctrl+Space in shell mode.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Set, Tuple

from clis.tui.shell_history import HistoryIndex, load_history_index

# Cache PATH executables briefly so Ctrl+Space stays snappy
_PATH_CACHE: List[str] = []
_PATH_CACHE_AT: float = 0.0
_PATH_CACHE_TTL = 60.0


@dataclass(frozen=True)
class ShellCompletion:
    """One completion candidate."""

    # Text that replaces the current token
    replacement: str
    # Label shown in the suggest panel
    display: str
    kind: str  # command | path | history
    score: int = 0


def _token_at_end(line: str) -> Tuple[str, str]:
    """
    Split ``line`` into (before_token, token) where token is the last shell word.

    Simple whitespace split — no quote parsing in v1.
    """
    if not line:
        return "", ""
    # Keep trailing spaces ⇒ empty token (complete fresh arg / command)
    if line[-1:].isspace():
        return line, ""
    i = len(line) - 1
    while i >= 0 and not line[i].isspace():
        i -= 1
    return line[: i + 1], line[i + 1 :]


def _is_command_position(before: str) -> bool:
    """True when the token is likely a command name (start of pipeline segment)."""
    s = before.rstrip()
    if not s:
        return True
    # After pipe / logic / semicolon / newline ⇒ new command
    for sep in ("&&", "||", "|", ";", "\n", "&"):
        if s.endswith(sep):
            return True
    # First word of the line
    return False


def _looks_like_path(token: str) -> bool:
    if not token:
        return False
    return (
        token.startswith((".", "/", "~"))
        or "/" in token
        or token in (".", "..")
    )


def list_path_executables(force: bool = False) -> List[str]:
    """Return unique executable basenames found on PATH."""
    global _PATH_CACHE, _PATH_CACHE_AT
    now = time.monotonic()
    if not force and _PATH_CACHE and (now - _PATH_CACHE_AT) < _PATH_CACHE_TTL:
        return _PATH_CACHE

    names: Set[str] = set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        try:
            root = Path(entry)
            if not root.is_dir():
                continue
            for child in root.iterdir():
                try:
                    if child.is_file() and os.access(child, os.X_OK):
                        names.add(child.name)
                except OSError:
                    continue
        except OSError:
            continue

    _PATH_CACHE = sorted(names)
    _PATH_CACHE_AT = now
    return _PATH_CACHE


def clear_path_cache() -> None:
    global _PATH_CACHE, _PATH_CACHE_AT
    _PATH_CACHE = []
    _PATH_CACHE_AT = 0.0


def _expand_path_prefix(token: str, cwd: str) -> Tuple[Path, str]:
    """
    Map a path token to (directory_to_list, name_prefix).

    Examples:
      ``src/cl`` → (cwd/src, "cl")
      ``~/Pro`` → (home, "Pro")
      ``/usr/b`` → (/usr, "b")
    """
    home = str(Path.home())
    raw = token
    if raw.startswith("~/"):
        expanded = home + raw[1:]
    elif raw == "~":
        return Path(home), ""
    elif raw.startswith("~"):
        # ~user — leave unsupported in v1; treat as literal under cwd
        expanded = os.path.join(cwd, raw)
    elif raw.startswith("/"):
        expanded = raw
    else:
        expanded = os.path.join(cwd, raw)

    # If token ends with sep, list that directory with empty prefix
    if token.endswith(("/", os.sep)):
        return Path(expanded), ""

    path = Path(expanded)
    return path.parent, path.name


def _format_path_completion(token: str, full_path: Path, cwd: str) -> str:
    """Rebuild the replacement string preserving ~/ or relative style."""
    is_dir = full_path.is_dir()
    suffix = "/" if is_dir else ""

    try:
        home = Path.home().resolve()
        resolved = full_path.resolve()
    except OSError:
        home = Path.home()
        resolved = full_path

    if token.startswith("~/") or token == "~":
        try:
            rel = resolved.relative_to(home)
            return "~/" + str(rel).replace(os.sep, "/") + suffix
        except ValueError:
            pass

    if token.startswith("/"):
        return str(resolved).replace(os.sep, "/") + suffix

    # Relative to cwd
    try:
        cwd_path = Path(cwd).resolve()
        rel = resolved.relative_to(cwd_path)
        return str(rel).replace(os.sep, "/") + suffix
    except ValueError:
        return str(full_path).replace(os.sep, "/") + suffix


def complete_paths(token: str, cwd: str, limit: int = 12) -> List[ShellCompletion]:
    """Filesystem completions for ``token``."""
    directory, prefix = _expand_path_prefix(token, cwd)
    out: List[ShellCompletion] = []
    try:
        if not directory.is_dir():
            return out
        entries = list(directory.iterdir())
    except OSError:
        return out

    prefix_l = prefix.lower()
    scored: List[Tuple[int, Path]] = []
    for entry in entries:
        name = entry.name
        if name.startswith(".") and not prefix.startswith("."):
            continue
        if prefix_l and not name.lower().startswith(prefix_l):
            continue
        # Prefer dirs slightly when prefix empty
        score = 2 if entry.is_dir() else 1
        if name.lower() == prefix_l:
            score += 10
        scored.append((score, entry))

    scored.sort(key=lambda x: (-x[0], x[1].name.lower()))
    for score, entry in scored[:limit]:
        repl = _format_path_completion(token, entry, cwd)
        kind_mark = "dir" if entry.is_dir() else "file"
        out.append(
            ShellCompletion(
                replacement=repl,
                display=f"{repl}  ({kind_mark})",
                kind="path",
                score=score,
            )
        )
    return out


def complete_commands(
    token: str,
    history: Optional[HistoryIndex] = None,
    limit: int = 12,
) -> List[ShellCompletion]:
    """PATH + history-boosted command name completions."""
    history = history or load_history_index()
    token_l = token.lower()
    scored: List[Tuple[int, str]] = []
    for name in list_path_executables():
        if token_l and not name.lower().startswith(token_l):
            continue
        hist = history.score_command(name)
        score = 1000 + hist
        if name.lower() == token_l:
            score += 500
        scored.append((score, name))

    scored.sort(key=lambda x: (-x[0], x[1]))
    out: List[ShellCompletion] = []
    for score, name in scored[:limit]:
        mark = f"  ★{history.score_command(name)}" if history.score_command(name) else ""
        out.append(
            ShellCompletion(
                replacement=name,
                display=f"{name}{mark}  (cmd)",
                kind="command",
                score=score,
            )
        )
    return out


def complete_history_lines(
    line: str,
    history: Optional[HistoryIndex] = None,
    limit: int = 5,
) -> List[ShellCompletion]:
    """Suggest full history lines that start with the current buffer."""
    history = history or load_history_index()
    prefix = line.strip()
    if len(prefix) < 2:
        return []
    out: List[ShellCompletion] = []
    for cmd, count in history.score_line_prefix(prefix)[:limit]:
        if cmd == prefix:
            continue
        out.append(
            ShellCompletion(
                replacement=cmd,
                display=f"{cmd}  (history ×{count})",
                kind="history",
                score=10_000 + count,
            )
        )
    return out


def complete_shell_line(
    line: str,
    cwd: Optional[str] = None,
    limit: int = 10,
    history: Optional[HistoryIndex] = None,
) -> List[ShellCompletion]:
    """
    Main entry: completions for the current shell input line.

    Replacements apply to the last token, except ``history`` kind which
    replaces the entire line.
    """
    cwd = cwd or os.getcwd()
    history = history or load_history_index()
    before, token = _token_at_end(line)

    results: List[ShellCompletion] = []

    # Full-line history suggestions (prefix match on whole buffer)
    if line.strip() and not line[-1:].isspace():
        results.extend(complete_history_lines(line, history=history, limit=4))

    if _looks_like_path(token) or (token and not _is_command_position(before) and "/" in token):
        results.extend(complete_paths(token, cwd, limit=limit))
    elif _is_command_position(before):
        results.extend(complete_commands(token, history=history, limit=limit))
        # Also path if token looks relative
        if token.startswith((".", "/")):
            results.extend(complete_paths(token, cwd, limit=max(3, limit // 2)))
    else:
        # Argument position: prefer paths in cwd
        results.extend(complete_paths(token if token else "", cwd, limit=limit))

    # Dedupe by replacement, keep highest score
    best = {}
    for c in results:
        prev = best.get(c.replacement)
        if prev is None or c.score > prev.score:
            best[c.replacement] = c
    merged = sorted(best.values(), key=lambda c: (-c.score, c.display))
    return merged[:limit]


def apply_completion(line: str, completion: ShellCompletion) -> str:
    """Return ``line`` with the completion applied."""
    if completion.kind == "history":
        return completion.replacement
    before, _token = _token_at_end(line)
    return before + completion.replacement
