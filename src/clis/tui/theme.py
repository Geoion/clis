"""
Terminal appearance helpers for transparent / light-dark adaptive TUI.

Default theme is ``textual-ansi`` so the terminal's own background (including
transparency in Warp/iTerm) shows through. Alt+T in the app cycles
ansi → dark → light.
"""

from __future__ import annotations

import os
from typing import Literal, Optional

Appearance = Literal["dark", "light", "unknown"]


def detect_appearance() -> Appearance:
    """
    Best-effort detect whether the terminal is dark or light.

    Uses COLORFGBG (xterm-compatible): ``foreground;background`` where
    background 0–7 ≈ dark palette, 8–15 ≈ light.
    """
    colorfgbg = os.environ.get("COLORFGBG", "")
    if ";" in colorfgbg:
        try:
            _fg, bg = colorfgbg.split(";")[:2]
            bg_i = int(bg.strip())
            if 0 <= bg_i <= 7:
                return "dark"
            if 8 <= bg_i <= 15:
                return "light"
        except ValueError:
            pass

    theme = (os.environ.get("TERM_THEME") or os.environ.get("ITERM_PROFILE") or "").lower()
    if "light" in theme or "solarized light" in theme:
        return "light"
    if "dark" in theme:
        return "dark"

    return "unknown"


def preferred_textual_theme(appearance: Optional[Appearance] = None) -> str:
    """
    Choose initial Textual theme name.

    Always prefers ``textual-ansi`` for transparency + terminal palette follow.
    ``appearance`` is reserved for future auto dark/light without ANSI.
    """
    _ = appearance or detect_appearance()
    return "textual-ansi"


def user_message_background(
    theme_name: Optional[str] = None,
    appearance: Optional[Appearance] = None,
) -> str:
    """
    Fill behind a sent user message.

    ANSI themes follow Claude Code's dark-ansi / light-ansi tokens. Dark and
    light Textual themes use Claude Code's rgb greys.
    """
    name = theme_name or preferred_textual_theme()
    look = appearance or detect_appearance()
    if name == "textual-light":
        return "#f0f0f0"
    if name == "textual-ansi" and look == "light":
        return "ansi_white"
    if name == "textual-dark":
        return "#373737"
    return "ansi_bright_black"
