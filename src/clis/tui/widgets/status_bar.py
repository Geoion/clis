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
        /* One text row plus the bottom rule. height: 1 leaves no room for the text. */
        height: 2;
        background: transparent;
        color: $text-muted;
        padding: 0 1;
        border-bottom: solid $primary 40%;
        overflow: hidden;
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
        self._paint()

    def on_resize(self) -> None:
        self._paint()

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

    def wait_label(self) -> str:
        """Spinner and wait phrase for the prompt strip. Empty while idle."""
        if not self._busy():
            return ""
        return f"{_SPIN[self._frame]} {self._shown_state()}".strip()

    def _shown_state(self) -> str:
        state = self._state or ""
        if not self._busy() or _SECONDS.search(state) or self._phase_started <= 0:
            return state
        elapsed = int(time.monotonic() - self._phase_started)
        if elapsed >= 1:
            return f"{state} · {elapsed}s"
        return state

    def _short_cwd(self, budget: int) -> str:
        cwd = self._cwd or ""
        if budget <= 0 or not cwd:
            return ""
        if len(cwd) <= min(40, budget):
            return cwd
        keep = min(40, budget)
        if keep <= 1:
            return "…"
        return "…" + cwd[-(keep - 1) :]

    def _assemble(
        self, model: str, cwd: str, state: str, timing: str, mark: str
    ) -> tuple[str, str]:
        plain_parts = [f"{mark}{model}" if model else mark.rstrip()]
        markup_parts = [f"{mark}{model}" if model else mark.rstrip()]
        if cwd:
            plain_parts.append(cwd)
            markup_parts.append(f"[dim]{cwd}[/]")
        if state:
            plain_parts.append(state)
            markup_parts.append(state)
        if timing:
            plain_parts.append(timing)
            markup_parts.append(timing)
        plain = " " + " │ ".join(part for part in plain_parts if part) + " "
        markup = " " + " [dim]│[/] ".join(part for part in markup_parts if part) + " "
        return plain, markup

    def _paint(self) -> None:
        state = self._shown_state()
        mark = f"{_SPIN[self._frame]} " if self._busy() else ""
        model = self._model or ""
        timing = self._timing or ""
        cwd = self._short_cwd(40)
        plain, markup = self._assemble(model, cwd, state, timing, mark)
        width = self.size.width
        if width <= 0 or len(plain) <= width:
            self._show(markup)
            return
        # Keep the wait state on screen: shrink the path, then drop timing and model.
        for budget in range(min(40, len(self._cwd or "")), -1, -1):
            cwd = self._short_cwd(budget)
            plain, markup = self._assemble(model, cwd, state, timing, mark)
            if len(plain) <= width:
                self._show(markup)
                return
        plain, markup = self._assemble(model, "", state, "", mark)
        if len(plain) <= width:
            self._show(markup)
            return
        room = max(0, width - len(self._assemble("", "", state, "", mark)[0]))
        model = model[:room]
        plain, markup = self._assemble(model, "", state, "", mark)
        if len(plain) <= width:
            self._show(markup)
            return
        self._show(self._assemble("", "", state, "", mark)[1])

    def _show(self, markup: str) -> None:
        self.update(markup)
        self._sync_prompt_wait()

    def _sync_prompt_wait(self) -> None:
        if not self.is_mounted:
            return
        sync = getattr(self.app, "_sync_prompt_wait", None)
        if callable(sync):
            sync()
