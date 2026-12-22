"""Transcript rows.

User text is markdown beside a ❯ marker on a filled bar.
Assistant text is plain markdown.
Tool calls use the same bordered execution frame as shell output.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from rich.console import RenderableType
from rich.markdown import Markdown
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.reactive import reactive
from textual.timer import Timer
from textual.widget import Widget

from clis.tui.code_display import format_tool_output, markdown_code_theme
from clis.tui.shell_highlight import highlight_shell_command
from clis.tui.theme import user_message_background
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
    return [line.plain for line in tool_body_renderables(args)]


def tool_body_renderables(args: Optional[Dict[str, Any]]) -> List[Text]:
    """Highlighted command lines plus remaining key=value arguments."""
    args = args or {}
    command = ""
    for key in ("command", "cmd", "code"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            command = value
            break
    lines: List[Text] = []
    if command:
        highlighted = highlight_shell_command(command.expandtabs(4), include_prompt=False)
        parts = list(highlighted.split("\n", allow_blank=True))
        lines.extend(parts or [highlighted])
    for key, value in args.items():
        if key in ("command", "cmd", "code") or str(key).startswith("_"):
            continue
        lines.append(Text(f"{key}={_scalar(value, _ARG_VALUE)}"))
    return lines


def _diff_line(line: str) -> Text:
    if line[:1] == "+" and line[1:].split(" ", 1)[0].isdigit() and " -" in line:
        return Text(line, style=Style(dim=True))
    if line.startswith("@@"):
        return Text(line, style=Style(color="cyan"))
    if line.startswith(("---", "+++")):
        return Text(line, style=Style(dim=True))
    if line.startswith("+") and not line.startswith("+++"):
        return Text(line, style=Style(color="green"))
    if line.startswith("-") and not line.startswith("---"):
        return Text(line, style=Style(color="red"))
    return Text(line)


def render_diff_preview(preview: str) -> Text:
    """Color a compact unified diff for the transcript and permission prompt."""
    text = Text()
    lines = (preview or "").splitlines()
    for index, line in enumerate(lines):
        if index:
            text.append("\n")
        text.append_text(_diff_line(line))
    return text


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
    preview = str((args or {}).get("_preview") or "")
    visible_args = {k: v for k, v in (args or {}).items() if k != "_preview"}
    body_lines = tool_body_renderables(visible_args)
    if preview:
        body_lines.extend(_diff_line(line) for line in preview.splitlines())
    output_lines = (
        [] if pending else format_tool_output(label, visible_args, output or "", success=success)
    )
    return render_output_frame(
        title=label,
        body=body_lines,
        output_lines=output_lines,
        footer=footer,
        width=width,
        expanded=expanded,
        pending=pending,
        failed=not success and not pending,
    )


def _open_fence(body: str) -> bool:
    """True when a code fence has been opened and not closed."""
    return body.count("```") % 2 == 1


class TranscriptRow(Widget):
    """Markdown prose for a user, assistant, or thinking block.

    While tokens are still arriving the row is plain text. Markdown is parsed
    once, when the row is sealed, so a half-written fence cannot swallow the
    trace or the answer.
    """

    DEFAULT_CSS = """
    TranscriptRow {
        height: auto;
        width: 100%;
        background: transparent;
        color: $foreground;
    }
    """

    def __init__(self, body: str, *, role: str, live: bool = False, **kwargs) -> None:
        super().__init__(**kwargs)
        self.body = body
        self.role = role
        self.live = live

    def on_mount(self) -> None:
        self.apply_user_background()

    def apply_user_background(self) -> None:
        """Paint the Claude Code user-message bar for the active theme."""
        if self.role != "user":
            return
        theme_name = "textual-ansi"
        try:
            theme_name = str(self.app.theme or theme_name)
        except Exception:
            pass
        self.styles.background = user_message_background(theme_name)

    def seal(self) -> None:
        """Stop the live plain-text render and parse markdown once."""
        if not self.live:
            return
        self.live = False
        self.refresh(layout=True)

    def render(self) -> RenderableType:
        thinking = self.role == "thinking"
        style = Style(italic=True, dim=True) if thinking else Style()
        if self.live or _open_fence(self.body or ""):
            body: RenderableType = Text(self.body or "", style=style)
        else:
            body = Markdown(
                self.body or "",
                style=style,
                code_theme=markdown_code_theme(),
                inline_code_theme=markdown_code_theme(),
            )
        if self.role != "user":
            return body
        # Claude Code prefixes the first line with a dim ❯ and a space.
        row = Table.grid(expand=True)
        row.add_column(width=2, no_wrap=True)
        row.add_column(ratio=1)
        row.add_row(Text("❯ ", style=Style(dim=True)), body)
        return row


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
