"""Opening word for the transcript.

Block letters spell CLIS. Letters arrive one at a time, then the version
sits under the word. Every row of the word shares one left edge, so the
letters stay aligned.
"""

from __future__ import annotations

import re

_TAG = re.compile(r"\[[^\]]*\]")

# Five rows each. Widths differ by letter; a gap is inserted when joined.
_LETTERS = (
    ("█████", "█    ", "█    ", "█    ", "█████"),
    ("█    ", "█    ", "█    ", "█    ", "█████"),
    ("███", " █ ", " █ ", " █ ", "███"),
    ("█████", "█    ", "█████", "    █", "█████"),
)
_GAP = "  "
_ROWS = 5
# One step per letter, then the resting frame with the version.
WELCOME_STEPS = len(_LETTERS) + 1

_HINTS = (
    "[dim]Enter[/] send      [dim]Alt+Enter[/] newline",
    "[dim]/[/] commands      [dim]↑↓[/] move      [dim]Tab[/] complete",
    "[dim]Esc[/] cancel      [dim]Ctrl+C[/] clear      [dim]Ctrl+D[/] quit",
    "[dim]Ctrl+T[/] thinking      [dim]Shift+Tab[/] effort      [dim]Alt+T[/] theme",
)


def welcome_plain(version: str, step: int, width: int = 0) -> str:
    """Welcome text with Rich color tags removed."""
    return _TAG.sub("", render_welcome(version, step, width))


def render_welcome(version: str, step: int, width: int = 0) -> str:
    """Rich markup for one frame. ``width`` centers the word when it is known."""
    step = max(0, min(int(step), WELCOME_STEPS - 1))
    shown = min(len(_LETTERS), step + 1)
    resting = step == WELCOME_STEPS - 1
    rows = [_colorize(row, _bright_span(shown, resting)) for row in _plain_rows(shown)]
    if resting:
        art_width = len(_plain_rows(len(_LETTERS))[0])
        label = f"v{version}"
        inner = max(0, (art_width - len(label)) // 2)
        rows.append("")
        rows.append((" " * inner) + f"[dim]{label}[/]")
    if width > 0:
        rows = _place(rows, width)
    return "\n".join([*rows, "", *_HINTS])


def _plain_rows(shown: int) -> list[str]:
    rows: list[str] = []
    for y in range(_ROWS):
        parts: list[str] = []
        for index, letter in enumerate(_LETTERS):
            glyph = letter[y] if index < shown else " " * len(letter[0])
            parts.append(glyph)
        rows.append(_GAP.join(parts))
    return rows


def _letter_spans() -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    x = 0
    for index, letter in enumerate(_LETTERS):
        width = len(letter[0])
        spans.append((x, x + width))
        x += width
        if index < len(_LETTERS) - 1:
            x += len(_GAP)
    return spans


def _bright_span(shown: int, resting: bool) -> tuple[int, int] | None:
    if resting or shown <= 0:
        return None
    return _letter_spans()[shown - 1]


def _colorize(row: str, bright: tuple[int, int] | None) -> str:
    pieces: list[str] = []
    span = max(1, len(row) - 1)
    bright_start, bright_end = bright if bright else (-1, -1)
    for x, ch in enumerate(row):
        if ch == " ":
            pieces.append(ch)
            continue
        t = x / span
        red = round(196 + (32 - 196) * t)
        green = round(132 + (168 - 132) * t)
        blue = round(42 + (118 - 42) * t)
        if bright_start <= x < bright_end:
            red = round(red + (255 - red) * 0.45)
            green = round(green + (244 - green) * 0.45)
            blue = round(blue + (210 - blue) * 0.45)
        pieces.append(f"[rgb({red},{green},{blue})]{ch}[/]")
    return "".join(pieces)


def _place(lines: list[str], width: int) -> list[str]:
    """Shift the whole word by one pad so its rows keep a shared left edge."""
    widest = max((len(_TAG.sub("", line)) for line in lines), default=0)
    pad = max(0, (width - widest) // 2)
    if pad == 0:
        return lines
    prefix = " " * pad
    return [prefix + line for line in lines]
