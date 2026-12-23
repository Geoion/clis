"""Scrollable message list — transparent, theme-adaptive."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from rich.cells import cell_len, get_character_cell_size
from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.events import MouseDown, MouseMove, MouseUp
from textual.widgets import Static

from clis import __version__ as CLIS_VERSION
from clis.tui.splash import WELCOME_STEPS, render_welcome
from clis.tui.widgets.shell_card import ShellCard
from clis.tui.widgets.transcript import ToolCard, TranscriptRow

if TYPE_CHECKING:
    from clis.tui.shell_runner import ShellResult


class WelcomeSplash(Static):
    """Opening mark. It draws once, then stays on the resting frame."""

    def __init__(self, version: str = CLIS_VERSION) -> None:
        super().__init__("", id="welcome-msg", classes="msg-welcome", markup=True)
        self._version = version
        self._step = 0
        self._splash_timer = None

    def on_mount(self) -> None:
        self._paint()
        self._splash_timer = self.set_interval(0.16, self._advance)

    def on_resize(self) -> None:
        self._paint()

    def _advance(self) -> None:
        if self._step >= WELCOME_STEPS - 1:
            self._stop_timer()
            return
        self._step += 1
        self._paint()
        if self._step >= WELCOME_STEPS - 1:
            self._stop_timer()

    def _stop_timer(self) -> None:
        timer = self._splash_timer
        self._splash_timer = None
        if timer is not None:
            timer.stop()

    def _paint(self) -> None:
        width = self.size.width if self.size else 0
        self.update(render_welcome(self._version, self._step, width))


class MessageList(VerticalScroll):
    """Scrollable transcript of user / assistant / tool / shell-card messages."""

    # Clicks scroll the transcript. Keyboard focus stays on the composer or selector.
    can_focus = False

    def __init__(self, *children, **kwargs) -> None:
        super().__init__(*children, **kwargs)
        self._stream_role = ""
        self._stream_row: Optional[TranscriptRow] = None
        self._sel_start: Optional[Tuple[int, int]] = None
        self._sel_end: Optional[Tuple[int, int]] = None
        self._selecting = False
        self._follow_end = True

    DEFAULT_CSS = """
    MessageList {
        height: 1fr;
        border: none;
        padding: 0 1;
        background: transparent;
        scrollbar-size: 0 0;
    }
    MessageList > Static {
        margin: 0 0 1 0;
        width: 100%;
        padding: 0 1;
        background: transparent;
    }
    MessageList > ShellCard {
        width: 100%;
        margin: 0 0 1 0;
    }
    /* Sent user message: ❯ on a filled bar, distinct from assistant prose. */
    MessageList TranscriptRow.msg-user {
        background: ansi_bright_black;
        color: $foreground;
        padding: 0 1;
        margin: 0 0 1 0;
        width: 100%;
    }
    /* Assistant prose stays on the terminal foreground. */
    MessageList TranscriptRow.msg-assistant {
        background: transparent;
        color: $foreground;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    MessageList TranscriptRow.msg-thinking {
        background: transparent;
        color: $text-muted;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    .msg-system {
        color: $text-muted;
        background: transparent;
        padding: 0 1;
    }
    .msg-welcome {
        color: $text-muted;
        background: transparent;
        border: none;
        padding: 1 1;
        margin: 0 0 1 0;
    }
    .msg-error {
        color: $error;
        background: transparent;
        padding: 0 1;
    }
    MessageList .copy-select {
        background: ansi_blue;
        color: ansi_white;
    }
    """

    def compose(self) -> ComposeResult:
        yield WelcomeSplash()

    def add_message(
        self,
        role: str,
        content: str,
        classes: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Append one transcript row and scroll to the end."""
        if role == "tool":
            info = meta or {}
            args: Dict[str, Any] = {}
            stored_args = info.get("arguments")
            if isinstance(stored_args, dict):
                args.update(stored_args)
            path = info.get("path")
            if path and "path" not in args:
                args["path"] = path
            card = ToolCard(
                str(info.get("tool") or "tool"),
                args,
                output=content or "",
                pending=False,
                success=bool(info.get("success", True)),
            )
            self.mount(card)
            self.scroll_if_following()
            return
        css = classes or f"msg-{role}"
        limit = 16000
        display = content if len(content) <= limit else content[:limit] + "\n… (truncated)"
        if role in ("user", "command", "assistant", "thinking"):
            widget = TranscriptRow(
                display, role="thinking" if role == "thinking" else role, classes=css
            )
        else:
            widget = Static(display, classes=css, markup=False)
        self.mount(widget)
        if role == "user":
            self._follow_end = True
        self.scroll_if_following()

    def append_stream(self, role: str, chunk: str) -> None:
        """Add tokens to the open thinking or assistant row, starting one if needed."""
        if not chunk:
            return
        if self._stream_row is not None and (
            self._stream_role != role or not self._stream_row.is_mounted
        ):
            if self._stream_row.is_mounted:
                self._stream_row.seal()
            self._stream_row = None
            self._stream_role = ""
        if self._stream_row is None:
            self._stream_role = role
            self._stream_row = TranscriptRow(chunk, role=role, classes=f"msg-{role}", live=True)
            self.mount(self._stream_row)
        else:
            self._stream_row.body += chunk
            self._stream_row.refresh(layout=True)
        self.scroll_if_following()

    def close_stream(self) -> None:
        """Stop appending. The row that was written stays on screen."""
        self._stream_role = ""
        self._stream_row = None

    def seal_stream(self) -> None:
        """Finish the open row before a tool card or the next channel."""
        row = self._stream_row
        self.close_stream()
        if row is not None and row.is_mounted:
            row.seal()

    def finish_stream(self, role: str, content: str) -> None:
        """Settle the open row when it matches ``role``. Otherwise append the final text."""
        row = (
            self._stream_row if self._stream_role == role and self._stream_row is not None else None
        )
        thought = ""
        if (
            self._stream_role == "thinking"
            and self._stream_row is not None
            and self._stream_row.is_mounted
        ):
            thought = self._stream_row.body
        if row is not None and row.is_mounted:
            final = content or row.body
            if final != row.body:
                row.body = final
            row.seal()
            self.close_stream()
            self.scroll_if_following()
            return
        self.seal_stream()
        if content and content.strip() != thought.strip():
            self.add_message("assistant", content)

    def begin_tool(self, name: str, args: Optional[Dict[str, Any]] = None) -> ToolCard:
        """Open a pending tool card. finish_tool settles the oldest one."""
        card = ToolCard(name, args or {}, pending=True)
        self.mount(card)
        self.scroll_if_following()
        return card

    def finish_tool(self, output: str, success: bool = True) -> None:
        """Fill the oldest pending tool card. A missing card is shown already settled."""
        for child in self.children:
            if isinstance(child, ToolCard) and child.pending:
                child.finish(output, success)
                self.scroll_if_following()
                return
        card = ToolCard("tool", {}, output=output, pending=False, success=success)
        self.mount(card)
        self.scroll_if_following()

    def add_shell_pending(self, command: str, artifact: int) -> ShellCard:
        """Mount an Oh My Pi–style pending shell card; returns the widget for updates."""
        card = ShellCard.pending_card(command, artifact=artifact)
        self.mount(card)
        self.scroll_if_following()
        return card

    def add_shell_result(self, result: "ShellResult", artifact: int) -> ShellCard:
        """Mount a finished shell card."""
        card = ShellCard.from_result(result, artifact=artifact)
        self.mount(card)
        self.scroll_if_following()
        return card

    def shell_cards(self) -> List[ShellCard]:
        """All shell cards currently in the transcript."""
        return [c for c in self.children if isinstance(c, ShellCard)]

    def toggle_shell_cards(self) -> Optional[bool]:
        """
        Toggle expand/collapse on all shell cards (Oh My Pi Ctrl+O).

        Returns the new expanded state, or None if there are no cards.
        """
        cards = self.shell_cards()
        tools = [c for c in self.children if isinstance(c, ToolCard)]
        if not cards and not tools:
            return None
        any_collapsed = any(not c.expanded and not c.pending for c in cards) or any(
            not c.expanded and c.has_more for c in tools
        )
        new_state = bool(any_collapsed)
        for card in cards:
            if not card.pending:
                card.expanded = new_state
        for card in tools:
            card.expanded = new_state
        return new_state

    def clear_messages(self) -> None:
        """Remove all message widgets (including welcome)."""
        for child in list(self.children):
            child.remove()
        self._follow_end = True

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        """Stop following the live end when the user scrolls up."""
        super().watch_scroll_y(old_value, new_value)
        if new_value < old_value:
            self._follow_end = False
        elif self._at_scroll_end():
            self._follow_end = True

    def _at_scroll_end(self) -> bool:
        if not self.size:
            return True
        return self.scroll_y >= max(0, self.max_scroll_y - 1)

    def scroll_if_following(self) -> None:
        """Keep the latest line visible only while the view is pinned to the end."""
        if not self._follow_end:
            return

        def _scroll() -> None:
            if self._follow_end:
                self.scroll_end(animate=False, immediate=True)

        self.call_after_refresh(_scroll)

    def show_welcome(self) -> None:
        """Re-mount the welcome block."""
        self.mount(WelcomeSplash())

    def refresh_user_backgrounds(self) -> None:
        """Repaint sent user messages after a theme change."""
        for row in self.query(TranscriptRow):
            row.apply_user_background()

    def on_mouse_down(self, event: MouseDown) -> None:
        """Start a drag selection in the transcript."""
        if event.button != 1:
            return
        self._selecting = True
        self._sel_start = (event.screen_x, event.screen_y)
        self._sel_end = self._sel_start
        self.capture_mouse()
        self._paint_selection()

    def on_mouse_move(self, event: MouseMove) -> None:
        if not self._selecting:
            return
        self._sel_end = (event.screen_x, event.screen_y)
        self._paint_selection()

    def on_mouse_up(self, event: MouseUp) -> None:
        if not self._selecting:
            return
        self._sel_end = (event.screen_x, event.screen_y)
        self._selecting = False
        self.release_mouse()
        if self._sel_start == self._sel_end:
            self.clear_selection()
            return
        self._paint_selection()

    def clear_selection(self) -> None:
        self._sel_start = None
        self._sel_end = None
        self._selecting = False
        self._paint_selection()

    def selected_text(self) -> str:
        """Plain text currently highlighted in the transcript."""
        if self._sel_start is None or self._sel_end is None:
            return ""
        if self._sel_start == self._sel_end:
            return ""
        lines = self._screen_lines()
        return extract_selection(lines, self._sel_start, self._sel_end, self.region)

    def _screen_lines(self) -> List[str]:
        try:
            strips = list(self.screen._compositor.render_strips())
        except Exception:
            return []
        return [strip.text for strip in strips]

    def _paint_selection(self) -> None:
        start, end = self._normalized_selection()
        for child in self.children:
            region = child.region
            selected = False
            if start is not None and end is not None:
                top = min(start[1], end[1])
                bottom = max(start[1], end[1])
                selected = region.y <= bottom and (region.y + region.height - 1) >= top
            child.set_class(selected, "copy-select")

    def _normalized_selection(
        self,
    ) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int]]]:
        if self._sel_start is None or self._sel_end is None or self._sel_start == self._sel_end:
            return None, None
        start, end = self._sel_start, self._sel_end
        if (start[1], start[0]) > (end[1], end[0]):
            start, end = end, start
        return start, end


def extract_selection(
    lines: List[str],
    start: Tuple[int, int],
    end: Tuple[int, int],
    region: Any,
) -> str:
    """Copy the dragged span from painted screen lines, clipped to ``region``."""
    x1, y1 = start
    x2, y2 = end
    if (y1, x1) > (y2, x2):
        x1, y1, x2, y2 = x2, y2, x1, y1
    top = max(region.y, 0)
    bottom = min(region.y + region.height - 1, len(lines) - 1)
    left = max(region.x, 0)
    right = region.x + region.width
    y1 = min(max(y1, top), bottom) if lines else y1
    y2 = min(max(y2, top), bottom) if lines else y2
    if not lines or y1 > y2:
        return ""

    def clip(line: str, begin: int, finish: Optional[int] = None) -> str:
        begin = max(begin, left)
        stop = right if finish is None else min(finish, right)
        if begin >= cell_len(line) or stop <= begin:
            return ""
        return slice_cells(line, begin, stop).rstrip()

    if y1 == y2:
        return clip(lines[y1], x1, x2)
    parts = [clip(lines[y1], x1)]
    for y in range(y1 + 1, y2):
        if 0 <= y < len(lines):
            parts.append(clip(lines[y], left))
    if 0 <= y2 < len(lines):
        parts.append(clip(lines[y2], left, x2))
    return "\n".join(parts).strip("\n")


def slice_cells(text: str, start: int, end: Optional[int] = None) -> str:
    """Slice ``text`` by terminal cell columns. ``end`` is exclusive."""
    start = max(0, start)
    chars: List[str] = []
    cell = 0
    for char in text:
        width = max(0, get_character_cell_size(char))
        next_cell = cell + width
        if next_cell > start and (end is None or cell < end):
            chars.append(char)
        cell = next_cell
        if end is not None and cell >= end:
            break
    return "".join(chars)
