"""
Terminal capability helpers for TUI lifecycle and Warp compatibility.

``require_tty_or_exit`` blocks launching the TUI when stdin is not a TTY
(pipes should use ``clis -p`` instead).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Optional


@dataclass
class TerminalInfo:
    """Detected terminal environment."""

    name: str
    is_warp: bool
    is_tty: bool
    term_program: str


def is_tty() -> bool:
    """Return True if stdin and stdout are TTYs."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:
        return False


def detect_terminal() -> TerminalInfo:
    """Detect terminal program (Warp, iTerm, etc.)."""
    term_program = os.environ.get("TERM_PROGRAM", "") or os.environ.get("TERM", "") or "unknown"
    name = term_program
    # Warp sets TERM_PROGRAM=WarpTerminal
    is_warp = term_program.lower() in {"warpterminal", "warp"} or bool(
        os.environ.get("WARP_IS_LOCAL_SHELL_SESSION")
    )
    if is_warp:
        name = "Warp"
    return TerminalInfo(
        name=name,
        is_warp=is_warp,
        is_tty=is_tty(),
        term_program=term_program,
    )


def warp_hint_message() -> str:
    """User-facing hint for Warp mouse/scroll reporting."""
    return (
        "Warp detected: for full mouse/scroll support, enable "
        "Settings → Features → Mouse and Scroll Reporting. "
        "Keyboard shortcuts work without it."
    )


def require_tty_or_exit(print_mode: bool = False) -> None:
    """
    Exit with a clear error when TUI is requested without a TTY.

    Args:
        print_mode: If True, allow non-TTY (headless -p path)
    """
    if print_mode:
        return
    if is_tty():
        return
    sys.stderr.write(
        "Error: interactive TUI requires a terminal.\n"
        "Use: clis -p \"your query\" for non-interactive runs.\n"
    )
    sys.exit(1)
