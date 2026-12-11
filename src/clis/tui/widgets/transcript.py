"""Transcript rows.

User and assistant text are plain markdown, with no filled background.
Tool calls use the same bordered execution frame as shell output.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from rich.console import RenderableType
from rich.markdown import Markdown
from rich.style import Style
from rich.text import Text
from textual.reactive import reactive
from textual.timer import Timer
from textual.widget import Widget

from clis.tui.widgets.shell_card import render_output_frame

# Oh My Pi's unicode status spinner (~12.5 fps).
_SPINNER = ("⣾", "⣽", "⣻", "⢿", "⡿", "⣟", "⣯", "⣷")
_COLLAPSED_LINES = 10
_ARG_VALUE = 80


def _scalar(value: Any, limit: int) -> str:
    if isinstance(value, str):
        text = value.replace("\n", " ")
    elif isinstance(value, (int, float, bool)) or value is None:
        text = json.dumps(value)
    elif isinstance(value, list):
        text = f"[{len(value)}]"
    elif isinstance(value, dict):
        text = f"{{{len(value)} keys}}"
    else:
        text = str(value).replace("\n", " ")
    if len(text) > limit:
        return text[: max(1, limit - 1)] + "…"
    return text


def tool_body_lines(args: Optional[Dict[str, Any]]) -> List[str]:
    """Command text when the tool ran a shell snippet, otherwise key=value lines."""
    args = args or {}
    command = ""
    for key in ("command", "cmd", "code"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            command = value
            break
    lines: List[str] = []
    if command:
        lines.extend(command.splitlines())
    for key, value in args.items():
        if key in ("command", "cmd", "code") or str(key).startswith("_"):
            continue
        lines.append(f"{key}={_scalar(value, _ARG_VALUE)}")
    return lines


def render_tool_text(
    name: str,
    args: Optional[Dict[str, Any]],
    output: str,
    *,
    pending: bool,
    success: bool,
    expanded: bool,
    frame: str,
    width: int = 80,
) -> RenderableType:
    """Bordered tool card. No filled background."""
    label = name or "tool"
    if pending:
        footer = f"{label} · {frame}"
    elif not success:
        footer = f"{label} · ✘"
    else:
        footer = label
    body = (output or "").splitlines()
    return render_output_frame(
        title=label,
        body=[Text(line) for line in tool_body_lines(args)],
        output_lines=[] if pending else body,
        footer=footer,
        width=width,
        expanded=expanded,
        pending=pending,
        failed=not success and not pending,
    )


class TranscriptRow(Widget):
    """Markdown prose for a user, assistant, or thinking block."""

    DEFAULT_CSS = """
    TranscriptRow {
        height: auto;
        width: 100%;
        background: transparent;
        color: $foreground;
    }
    """

    def __init__(self, body: str, *, role: str, **kwargs) -> None:
        super().__init__(**kwargs)
        self.body = body
        self.role = role

    def render(self) -> Markdown:
        style = Style(italic=True, dim=True) if self.role == "thinking" else Style()
        return Markdown(self.body or "", style=style)


class ToolCard(Widget):
    """In-place tool execution card. Pending rows spin until finish()."""

    DEFAULT_CSS = """
    ToolCard {
        height: auto;
        width: 100%;
        padding: 0;
        margin: 0 0 1 0;
        background: transparent;
        color: $foreground;
    }
    """

    expanded: reactive[bool] = reactive(False, layout=True)

    def __init__(
        self,
        name: str,
        args: Optional[Dict[str, Any]] = None,
        output: str = "",
        *,
        pending: bool = True,
        success: bool = True,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.tool_name = name or "tool"
        self.args: Dict[str, Any] = dict(args or {})
        self.output = output
        self.pending = pending
        self.success = success
        self._frame = 0
        self._timer: Optional[Timer] = None

    def on_mount(self) -> None:
        if self.pending:
            self._timer = self.set_interval(1 / 12.5, self._spin)

    def on_unmount(self) -> None:
        self._stop()

    def _spin(self) -> None:
        self._frame = (self._frame + 1) % len(_SPINNER)
        self.refresh()

    def _stop(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def finish(self, output: str, success: bool) -> None:
        """Replace the pending row with the settled result."""
        self.output = output
        self.pending = False
        self.success = success
        self._stop()
        self.refresh(layout=True)

    @property
    def has_more(self) -> bool:
        lines = [line for line in self.output.splitlines() if line != ""]
        return len(lines) > _COLLAPSED_LINES

    def on_resize(self) -> None:
        self.refresh(layout=True)

    def get_content_width(self, container, viewport) -> int:  # noqa: ANN001
        return container.width

    def get_content_height(self, container, viewport, width: int) -> int:  # noqa: ANN001
        from rich.console import Console

        renderable = self._card(max(width, 40))
        console = Console(width=max(width, 40), record=True, highlight=False)
        with console.capture() as capture:
            console.print(renderable)
        return max(1, len(capture.get().splitlines() or [""]))

    def _card(self, width: int) -> RenderableType:
        return render_tool_text(
            self.tool_name,
            self.args,
            self.output,
            pending=self.pending,
            success=self.success,
            expanded=self.expanded,
            frame=_SPINNER[self._frame],
            width=width,
        )

    def render(self) -> RenderableType:
        width = self.size.width if self.size.width > 0 else 80
        return self._card(max(40, width))
