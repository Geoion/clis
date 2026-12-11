"""
Lightweight bash/shell command highlighting for ShellCard headers.

Uses Rich Text styles (ANSI-friendly) so commands stay readable on
transparent light/dark TUI backgrounds. Prefer this over full Syntax
panels so the card can wrap to terminal width cleanly.
"""

from __future__ import annotations

import re
from typing import List, Tuple

from rich.style import Style
from rich.text import Text

# Token kinds → Rich styles (theme-friendly ANSI colors)
_STYLES = {
    "prompt": Style(color="green", bold=True),
    "command": Style(color="cyan", bold=True),
    "flag": Style(color="blue"),
    "string": Style(color="yellow"),
    "operator": Style(color="magenta"),
    "redirect": Style(color="red"),
    "comment": Style(color="bright_black", italic=True),
    "variable": Style(color="bright_cyan"),
    "number": Style(color="bright_yellow"),
    "text": Style(),
}

# Operators / shell meta (longest-first for greedy match)
_OPS = sorted(
    [
        "&&",
        "||",
        ">>",
        "<<",
        "|&",
        ";;",
        "$(",
        "${",
        "|",
        ";",
        "&",
        ">",
        "<",
        "(",
        ")",
        "{",
        "}",
        "`",
    ],
    key=len,
    reverse=True,
)

_STRING_RE = re.compile(
    r"""
    (?:'[^']*')           # single-quoted
    |(?:"(?:\\.|[^"\\])*") # double-quoted
    |(?:\$'[^']*')        # $'…'
    """,
    re.VERBOSE,
)
_VAR_RE = re.compile(r"\$\{[^}]+\}|\$[A-Za-z_][A-Za-z0-9_]*|\$\d+|\$[@*#?$!-]")
_FLAG_RE = re.compile(r"^--?[A-Za-z0-9][\w\-.=]*")
_NUM_RE = re.compile(r"^\d+(?:\.\d+)?")


def _classify_op(op: str) -> str:
    if op in (">", "<", ">>", "<<"):
        return "redirect"
    return "operator"


def _tokenize(command: str) -> List[Tuple[str, str]]:
    """Return (kind, lexeme) pairs for a shell command string."""
    tokens: List[Tuple[str, str]] = []
    i = 0
    n = len(command)
    at_command_position = True  # next bare word is a command name

    while i < n:
        ch = command[i]

        # Whitespace
        if ch.isspace():
            j = i + 1
            while j < n and command[j].isspace():
                j += 1
            tokens.append(("text", command[i:j]))
            i = j
            continue

        # Line comment
        if ch == "#":
            tokens.append(("comment", command[i:]))
            break

        # String
        m = _STRING_RE.match(command, i)
        if m:
            tokens.append(("string", m.group(0)))
            i = m.end()
            at_command_position = False
            continue

        # Variable
        m = _VAR_RE.match(command, i)
        if m:
            tokens.append(("variable", m.group(0)))
            i = m.end()
            at_command_position = False
            continue

        # Operators
        matched_op = None
        for op in _OPS:
            if command.startswith(op, i):
                matched_op = op
                break
        if matched_op is not None:
            tokens.append((_classify_op(matched_op), matched_op))
            i += len(matched_op)
            # After && || ; | & — next word is a new command
            if matched_op in ("&&", "||", ";", "|", "|&", "&", "\n"):
                at_command_position = True
            else:
                at_command_position = False
            continue

        # Bare word / flag / number
        j = i
        while j < n and not command[j].isspace() and not any(
            command.startswith(op, j) for op in _OPS
        ):
            # stop before string/var starters handled above — but $ inside word
            if command[j] in ("'", '"', "#"):
                break
            j += 1
        word = command[i:j] if j > i else command[i]
        if j == i:
            tokens.append(("text", ch))
            i += 1
            continue

        if _FLAG_RE.match(word):
            tokens.append(("flag", word))
            at_command_position = False
        elif _NUM_RE.match(word) and not at_command_position:
            tokens.append(("number", word))
            at_command_position = False
        elif at_command_position:
            tokens.append(("command", word))
            at_command_position = False
        else:
            tokens.append(("text", word))
        i = j

    return tokens


def highlight_shell_command(command: str, *, include_prompt: bool = True) -> Text:
    """
    Build a Rich Text with bash-ish highlighting for ``command``.

    Args:
        command: Shell snippet (without leading ``$ ``)
        include_prompt: Prefix with styled ``$ ``
    """
    out = Text()
    if include_prompt:
        out.append("$ ", style=_STYLES["prompt"])
    for kind, lexeme in _tokenize(command):
        out.append(lexeme, style=_STYLES.get(kind, _STYLES["text"]))
    return out
