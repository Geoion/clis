"""Terminal appearance helpers for transparent / light-dark adaptive TUI."""

from __future__ import annotations

import os
from typing import Literal, Optional

Appearance = Literal["dark", "light", "unknown"]


def detect_appearance() -> Appearance:
    """
    Best-effort detect whether the terminal is dark or light.

    Uses COLORFGBG (common in xterm-compatible terminals):
    ``foreground;background`` where background 0–7 ≈ dark, 8–15 ≈ light.
    """
    colorfgbg = os.environ.get("COLORFGBG", "")
    if ";" in colorfgbg:
        try:
            _fg, bg = colorfgbg.split(";")[:2]
            bg_i = int(bg.strip())
            # 0-7 typically dark palette slots; 8-15 light
            if 0 <= bg_i <= 7:
                return "dark"
            if 8 <= bg_i <= 15:
                return "light"
        except ValueError:
            pass

    # macOS Terminal / some apps
    theme = (os.environ.get("TERM_THEME") or os.environ.get("ITERM_PROFILE") or "").lower()
    if "light" in theme or "solarized light" in theme:
        return "light"
    if "dark" in theme:
        return "dark"

    return "unknown"


def preferred_textual_theme(appearance: Optional[Appearance] = None) -> str:
    """
    Choose a Textual theme name.

    ``textual-ansi`` keeps ANSI colors so the terminal's own background
    (including transparency) shows through.
    """
    appearance = appearance or detect_appearance()
    # ANSI theme = best transparency + follows terminal palette
    return "textual-ansi"
