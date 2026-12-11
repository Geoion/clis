"""
Read-only shell history helpers for completion ranking.

Reads ``~/.zsh_history`` (extended or plain) and falls back to
``~/.bash_history``. Never writes — execution write-back is a separate feature.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

# zsh EXTENDED_HISTORY: ``: 1690000000:0;git status``
_ZSH_EXTENDED = re.compile(r"^:\s*\d+:\d+;(.*)$")


@dataclass
class HistoryIndex:
    """Frequency maps derived from the user's history file(s)."""

    # Full command line → count (most recent lines weigh the same for v1)
    commands: Counter = field(default_factory=Counter)
    # First token (command name) → count
    first_words: Counter = field(default_factory=Counter)
    source: str = ""
    loaded: int = 0

    def score_command(self, name: str) -> int:
        return int(self.first_words.get(name, 0))

    def score_line_prefix(self, prefix: str) -> List[Tuple[str, int]]:
        """Return (full_line, count) whose line startswith prefix, sorted by count."""
        if not prefix:
            return []
        hits = [(cmd, n) for cmd, n in self.commands.items() if cmd.startswith(prefix)]
        hits.sort(key=lambda x: (-x[1], x[0]))
        return hits


_CACHE: Optional[HistoryIndex] = None
_CACHE_MTIME: float = -1.0
_CACHE_PATH: str = ""


def history_paths() -> List[Path]:
    """Candidate history files in preference order."""
    home = Path.home()
    env_hist = os.environ.get("HISTFILE", "").strip()
    paths: List[Path] = []
    if env_hist:
        paths.append(Path(env_hist).expanduser())
    paths.extend(
        [
            home / ".zsh_history",
            home / ".bash_history",
            home / ".history",
        ]
    )
    # Deduplicate while preserving order
    seen = set()
    out: List[Path] = []
    for p in paths:
        key = str(p)
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def parse_history_line(raw: str) -> Optional[str]:
    """Normalize one history line to a command string, or None to skip."""
    line = raw.rstrip("\n")
    if not line or line.startswith("#"):
        return None
    m = _ZSH_EXTENDED.match(line)
    if m:
        line = m.group(1)
    line = line.strip()
    if not line:
        return None
    return line


def _iter_history_commands(path: Path, max_lines: int = 20000) -> Iterable[str]:
    """Yield commands from a history file (tail-biased read)."""
    try:
        # Read as binary then decode loosely — zsh history may contain latin-1
        data = path.read_bytes()
    except OSError:
        return
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", errors="replace")

    lines = text.splitlines()
    if len(lines) > max_lines:
        lines = lines[-max_lines:]

    # zsh may use backslash-newline continuation; join simply for v1
    buf = ""
    for line in lines:
        if buf:
            buf = buf + "\n" + line
            if line.endswith("\\"):
                buf = buf[:-1]
                continue
            cmd = parse_history_line(buf)
            buf = ""
            if cmd:
                yield cmd
            continue
        if line.endswith("\\") and not _ZSH_EXTENDED.match(line):
            buf = line[:-1]
            continue
        cmd = parse_history_line(line)
        if cmd:
            yield cmd


def load_history_index(
    force: bool = False,
    paths: Optional[List[Path]] = None,
) -> HistoryIndex:
    """
    Load and cache a HistoryIndex from the first readable history file.

    Cache invalidates when the source file mtime changes.
    """
    global _CACHE, _CACHE_MTIME, _CACHE_PATH

    candidates = paths if paths is not None else history_paths()
    chosen: Optional[Path] = None
    mtime = -1.0
    for p in candidates:
        try:
            if p.is_file():
                chosen = p
                mtime = p.stat().st_mtime
                break
        except OSError:
            continue

    if chosen is None:
        return HistoryIndex(source="")

    if (
        not force
        and _CACHE is not None
        and _CACHE_PATH == str(chosen)
        and _CACHE_MTIME == mtime
    ):
        return _CACHE

    index = HistoryIndex(source=str(chosen))
    for cmd in _iter_history_commands(chosen):
        index.commands[cmd] += 1
        first = cmd.split(None, 1)[0] if cmd.split(None, 1) else ""
        # Strip leading path for first-word scoring: /usr/bin/git → git still useful;
        # keep basename for ranking executables
        if first:
            base = Path(first).name
            index.first_words[base] += 1
            if base != first:
                index.first_words[first] += 1
        index.loaded += 1

    _CACHE = index
    _CACHE_MTIME = mtime
    _CACHE_PATH = str(chosen)
    return index


def clear_history_cache() -> None:
    """Reset module cache (tests)."""
    global _CACHE, _CACHE_MTIME, _CACHE_PATH
    _CACHE = None
    _CACHE_MTIME = -1.0
    _CACHE_PATH = ""
