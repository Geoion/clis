"""
Oh My Pi execution frame for shell and tool output.

The card is a border only — no filled background:

  ╭─── title ──────────────────────────────────────╮
  │  command or arguments                          │
  ├─── Output ─────────────────────────────────────┤
  │  … (N earlier lines, showing K of T) ⟦⌃O: Expand⟧ │
  │  tail lines…                                   │
  ╰─── name · ⏱️ 80ms/5m ──────────────────────────╯
"""

from __future__ import annotations

from typing import List, Optional

from rich.console import Group, RenderableType
from rich.style import Style
from rich.text import Text
from textual.reactive import reactive
from textual.widget import Widget

from clis.tui.shell_highlight import highlight_shell_command
from clis.tui.shell_runner import DEFAULT_SHELL_TIMEOUT, ShellResult

# Collapsed view: show the last N lines, matching omp's tail.
_COLLAPSED_VISIBLE = 10
_BORDER = Style(dim=True)
_BORDER_ERR = Style(color="red")
_META = Style(dim=True)
_PAD = 2


class ShellCard(Widget):
    """
    Adaptive-width shell result card with highlighted command + collapsible output.

    Mount into MessageList; App binds Ctrl+O → ``toggle_all_shell_cards``.
    """

    DEFAULT_CSS = """
    ShellCard {
        width: 100%;
        height: auto;
        margin: 0 0 1 0;
        padding: 0;
        background: transparent;
    }
    ShellCard:focus {
        background: transparent;
    }
    """

    can_focus = True
    expanded: reactive[bool] = reactive(False, layout=True)

    def __init__(
        self,
        command: str,
        output_lines: Optional[List[str]] = None,
        *,
        exit_code: int = 0,
        wall_s: float = 0.0,
        timeout_s: float = DEFAULT_SHELL_TIMEOUT,
        artifact: int = 1,
        pending: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.command = command
        self.output_lines: List[str] = list(output_lines or [])
        self.exit_code = exit_code
        self.wall_s = wall_s
        self.timeout_s = timeout_s
        self.artifact = artifact
        self.pending = pending

    @classmethod
    def from_result(cls, result: ShellResult, artifact: int = 1, **kwargs) -> "ShellCard":
        """Build a finished card from ShellResult."""
        return cls(
            command=result.command,
            output_lines=result.output_lines,
            exit_code=result.exit_code,
            wall_s=result.wall_s,
            timeout_s=result.timeout_s,
            artifact=artifact,
            pending=False,
            **kwargs,
        )

    @classmethod
    def pending_card(cls, command: str, artifact: int = 1, **kwargs) -> "ShellCard":
        """Placeholder card while the shell command is still running."""
        return cls(
            command=command,
            output_lines=["Running…"],
            exit_code=0,
            wall_s=0.0,
            timeout_s=DEFAULT_SHELL_TIMEOUT,
            artifact=artifact,
            pending=True,
            **kwargs,
        )

    def apply_result(self, result: ShellResult) -> None:
        """Fill in output after the worker finishes."""
        self.command = result.command
        self.output_lines = result.output_lines
        self.exit_code = result.exit_code
        self.wall_s = result.wall_s
        self.timeout_s = result.timeout_s
        self.pending = False
        self.refresh(layout=True)

    def toggle_expanded(self) -> None:
        self.expanded = not self.expanded

    def watch_expanded(self, _expanded: bool) -> None:
        self.refresh(layout=True)

    def on_click(self) -> None:
        # Click toggles expand (also use Ctrl+O globally)
        if not self.pending:
            self.toggle_expanded()

    def on_resize(self) -> None:
        self.refresh(layout=True)

    def get_content_width(self, container, viewport) -> int:  # noqa: ANN001
        return container.width

    def get_content_height(self, container, viewport, width: int) -> int:  # noqa: ANN001
        from rich.console import Console

        renderable = render_shell_card(
            command=self.command,
            output_lines=self.output_lines,
            width=max(width, 40),
            expanded=self.expanded or self.pending,
            exit_code=self.exit_code,
            wall_s=self.wall_s,
            timeout_s=self.timeout_s,
            artifact=self.artifact,
            pending=self.pending,
            border_style=_BORDER_ERR
            if (self.exit_code != 0 and not self.pending)
            else _BORDER,
        )
        console = Console(width=max(width, 40), record=True, file=None, highlight=False)
        with console.capture() as capture:
            console.print(renderable)
        return max(1, len(capture.get().splitlines() or [""]))

    def render(self) -> RenderableType:
        width = self.size.width if self.size.width > 0 else 80
        # Leave room if parent has padding; clamp to a usable minimum
        width = max(40, width)
        border = _BORDER_ERR if (self.exit_code != 0 and not self.pending) else _BORDER
        return render_shell_card(
            command=self.command,
            output_lines=self.output_lines,
            width=width,
            expanded=self.expanded or self.pending,
            exit_code=self.exit_code,
            wall_s=self.wall_s,
            timeout_s=self.timeout_s,
            artifact=self.artifact,
            pending=self.pending,
            border_style=border,
        )


def format_clock(seconds: float) -> str:
    """omp duration: 80ms, 1.2s, 5m."""
    seconds = max(0.0, float(seconds))
    if seconds < 1:
        return f"{int(round(seconds * 1000))}ms"
    if seconds < 60:
        shown = f"{seconds:.1f}".rstrip("0").rstrip(".")
        return f"{shown}s"
    minutes = seconds / 60
    if minutes < 60:
        if abs(minutes - round(minutes)) < 0.05:
            return f"{int(round(minutes))}m"
        shown = f"{minutes:.1f}".rstrip("0").rstrip(".")
        return f"{shown}m"
    hours = minutes / 60
    shown = f"{hours:.1f}".rstrip("0").rstrip(".")
    return f"{shown}h"


def render_output_frame(
    *,
    title: str,
    body: List[Text],
    output_lines: List[str],
    footer: str,
    width: int,
    expanded: bool = False,
    pending: bool = False,
    failed: bool = False,
    collapsed_visible: int = _COLLAPSED_VISIBLE,
) -> RenderableType:
    """Bordered execution card. Width includes the two corner columns."""
    border_style = _BORDER_ERR if failed else _BORDER
    inner = max(10, width - 2)
    content_width = max(8, inner - _PAD)
    lines: List[Text] = [_labeled_edge("╭", "╮", inner, title or "tool", border_style)]
    for block in body:
        for wrapped in _wrap_rich_text(block, content_width):
            lines.append(_content_row(wrapped, inner, border_style))
    lines.append(_labeled_edge("├", "┤", inner, "Output", border_style))
    lines.extend(
        _output_rows(
            output_lines,
            inner,
            content_width,
            border_style,
            expanded=expanded,
            pending=pending,
            collapsed_visible=collapsed_visible,
        )
    )
    lines.append(_labeled_edge("╰", "╯", inner, footer or title or "tool", border_style))
    return Group(*lines)


def render_shell_card(
    command: str,
    output_lines: List[str],
    width: int,
    *,
    expanded: bool = False,
    exit_code: int = 0,
    wall_s: float = 0.0,
    timeout_s: float = DEFAULT_SHELL_TIMEOUT,
    artifact: int = 1,
    pending: bool = False,
    border_style: Optional[Style] = None,
    collapsed_visible: int = _COLLAPSED_VISIBLE,
) -> RenderableType:
    """Shell command card. ``artifact`` is accepted so older callers keep working."""
    del artifact, border_style
    title = command.strip().splitlines()[0] if command.strip() else "shell"
    if pending:
        footer = "shell · running"
    else:
        footer = f"shell · ⏱️ {format_clock(wall_s)}/{format_clock(timeout_s)}"
        if exit_code:
            footer += " · ✘"
    return render_output_frame(
        title=title,
        body=[highlight_shell_command(command, include_prompt=False)],
        output_lines=list(output_lines),
        footer=footer,
        width=width,
        expanded=expanded,
        pending=pending,
        failed=exit_code != 0 and not pending,
        collapsed_visible=collapsed_visible,
    )


def _output_rows(
    output_lines: List[str],
    inner: int,
    content_width: int,
    border_style: Style,
    *,
    expanded: bool,
    pending: bool,
    collapsed_visible: int,
) -> List[Text]:
    rows: List[Text] = []
    body = list(output_lines)
    total = len(body)

    def add(raw: str, style: Optional[Style] = None) -> None:
        for piece in _wrap_plain(raw, content_width):
            rows.append(_content_row(Text(piece, style=style or ""), inner, border_style))

    if pending:
        for raw in body or ["running"]:
            add(raw, _META)
        return rows
    if expanded or total <= collapsed_visible:
        if not body:
            add("(no output)", _META)
        else:
            for raw in body:
                style = None
                if isinstance(raw, str) and raw.startswith("+") and not raw.startswith("+++"):
                    style = Style(color="green")
                elif isinstance(raw, str) and raw.startswith("-") and not raw.startswith("---"):
                    style = Style(color="red")
                add(raw, style)
        return rows
    hidden = total - collapsed_visible
    add(
        f"… ({hidden} earlier lines, showing {collapsed_visible} of {total}) ⟦⌃O: Expand⟧",
        _META,
    )
    for raw in body[-collapsed_visible:]:
        style = None
        if isinstance(raw, str) and raw.startswith("+") and not raw.startswith("+++"):
            style = Style(color="green")
        elif isinstance(raw, str) and raw.startswith("-") and not raw.startswith("---"):
            style = Style(color="red")
        add(raw, style)
    return rows


def _labeled_edge(left: str, right: str, inner: int, label: str, style: Style) -> Text:
    """╭─── title ────╮  and the Output / footer variants."""
    label = " ".join(label.split()) or " "
    prefix = "─── "
    max_label = max(1, inner - len(prefix) - 1)
    if Text(label).cell_len > max_label:
        cut = label
        while cut and Text(cut + "…").cell_len > max_label:
            cut = cut[:-1]
        label = (cut or label[:1]) + "…"
    core = prefix + label + " "
    fill = "─" * max(0, inner - Text(core).cell_len)
    return Text(left + core + fill + right, style=style)


def _content_row(content: Text, inner: int, border_style: Style) -> Text:
    """│  <content padded to inner> │"""
    pad = max(0, inner - _PAD - content.cell_len)
    row = Text()
    row.append("│", style=border_style)
    row.append(" " * _PAD)
    row.append_text(content)
    if pad:
        row.append(" " * pad)
    row.append("│", style=border_style)
    return row


def _wrap_plain(text: str, width: int) -> List[str]:
    if width <= 0:
        return [text]
    if not text:
        return [""]
    # Prefer wrapping on spaces when possible; else hard-wrap
    out: List[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= width:
            out.append(remaining)
            break
        cut = remaining.rfind(" ", 0, width + 1)
        if cut <= 0:
            cut = width
        out.append(remaining[:cut])
        remaining = remaining[cut:].lstrip(" ") if cut < len(remaining) else ""
        if cut == width and remaining.startswith(" "):
            remaining = remaining.lstrip(" ")
    return out or [""]


def _wrap_rich_text(text: Text, width: int) -> List[Text]:
    """Wrap a Rich Text to ``width`` cells, preserving styles."""
    if width <= 0:
        return [text]
    from rich.console import Console

    console = Console(width=max(width, 1), force_terminal=True, highlight=False)
    try:
        wrapped = text.wrap(console, width, overflow="fold", tab_size=4)
        return list(wrapped) if wrapped else [Text("")]
    except Exception:
        return [Text(p) for p in _wrap_plain(text.plain, width)]
