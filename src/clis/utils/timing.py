"""Startup and per-turn timers.

Enabled by ``--debug`` or ``CLIS_TIMING=1``. Marks are always recorded;
they are written only when timing is on.
"""

from __future__ import annotations

import os
import time

_t0 = time.perf_counter()
_marks: list[tuple[str, float]] = [("start", _t0)]
_enabled = os.environ.get("CLIS_TIMING", "") == "1"
_logged = False


def enabled() -> bool:
    return _enabled


def enable() -> None:
    """Turn timing on for this process. ``--debug`` calls this."""
    global _enabled
    _enabled = True


def mark(name: str) -> None:
    """Record a named timestamp. Cheap enough to call on the startup path."""
    _marks.append((name, time.perf_counter()))


def startup_line() -> str:
    """Milliseconds from process start for each recorded mark."""
    base = _marks[0][1]
    parts = [f"{name} {(stamp - base) * 1000:.0f}ms" for name, stamp in _marks]
    return "startup " + " ".join(parts)


def log_startup() -> None:
    """Write the startup line once to the CLIS log."""
    global _logged
    if not _enabled or _logged:
        return
    try:
        from clis.utils.logger import get_logger

        get_logger("clis").info(startup_line())
    except Exception:
        return
    _logged = True


def format_turn(pack_ms: float, model_ms: float, tool_ms: float) -> str:
    """One line: model / tools / pack, in seconds."""
    return (
        f"model {model_ms / 1000:.2f}s"
        f" · tools {tool_ms / 1000:.2f}s"
        f" · pack {pack_ms / 1000:.2f}s"
    )
