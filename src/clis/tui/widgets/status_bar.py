"""Compact status line — transparent, theme-adaptive."""

from typing import Optional

from textual.widgets import Static


class StatusBar(Static):
    """Top status line: model | session | cwd | state."""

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

    def __init__(self, **kwargs):
        super().__init__("", **kwargs)
        self._model = "—"
        self._session_id = "—"
        self._cwd = "—"
        self._state = "idle"
        self._timing = ""

    def update_status(
        self,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        cwd: Optional[str] = None,
        state: Optional[str] = None,
        timing: Optional[str] = None,
    ) -> None:
        if model is not None:
            self._model = model
        if session_id is not None:
            self._session_id = session_id
        if cwd is not None:
            self._cwd = cwd
        if state is not None:
            self._state = state
        if timing is not None:
            self._timing = timing
        short_cwd = self._cwd
        if len(short_cwd) > 40:
            short_cwd = "…" + short_cwd[-39:]
        timing_part = f" [dim]│[/] {self._timing}" if self._timing else ""
        self.update(
            f" [bold cyan]CLIS[/]  "
            f"[dim]│[/] {self._model} "
            f"[dim]│[/] session:{self._session_id} "
            f"[dim]│[/] [dim]{short_cwd}[/] "
            f"[dim]│[/] {self._state}"
            f"{timing_part} "
        )
