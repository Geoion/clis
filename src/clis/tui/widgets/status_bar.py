"""Compact status line — transparent, theme-adaptive."""

from __future__ import annotations

import re
import time
from typing import Any

from textual.widgets import Static

_SPIN = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_QUIET = ("", "idle", "load failed")
_SECONDS = re.compile(r"(?:^| · )\d+s(?: · |$)")


class StatusBar(Static):
    """Top status line: model | cwd | state."""

    DEFAULT_CSS = """
    StatusBar {
        dock: top;
        height: 1;
        background: transparent;
        color: $text-muted;
        padding: 0 1;
        border-bottom: solid $primary 40%;
    }
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__("", **kwargs)
        self._model = "—"
        self._cwd = "—"
        self._state = "idle"
        self._timing = ""
        self._frame = 0
        self._phase_started = 0.0

    def on_mount(self) -> None:
        self.set_interval(0.1, self._tick)

    def update_status(
        self,
        model: str | None = None,
        session_id: str | None = None,
        cwd: str | None = None,
        state: str | None = None,
        timing: str | None = None,
    ) -> None:
        del session_id
        if model is not None:
            self._model = model
        if cwd is not None:
            self._cwd = cwd
        if state is not None:
            if state != self._state:
                self._phase_started = time.monotonic()
            self._state = state
        if timing is not None:
            self._timing = timing
        self._paint()

    def _tick(self) -> None:
        if not self._busy():
            return
        self._frame = (self._frame + 1) % len(_SPIN)
        self._paint()

    def _busy(self) -> bool:
        state = self._state or ""
        if state in _QUIET or state.startswith("shell:") or state.startswith("mode:"):
            return False
        return True

    def _shown_state(self) -> str:
        state = self._state or ""
        if not self._busy() or _SECONDS.search(state) or self._phase_started <= 0:
            return state
        elapsed = int(time.monotonic() - self._phase_started)
        if elapsed >= 1:
            return f"{state} · {elapsed}s"
        return state

    def _paint(self) -> None:
        short_cwd = self._cwd
        if len(short_cwd) > 40:
            short_cwd = "…" + short_cwd[-39:]
        timing_part = f" [dim]│[/] {self._timing}" if self._timing else ""
        mark = f"{_SPIN[self._frame]} " if self._busy() else ""
        self.update(
            f" {mark}{self._model} "
            f"[dim]│[/] [dim]{short_cwd}[/] "
            f"[dim]│[/] {self._shown_state()}"
            f"{timing_part} "
        )
