"""Scrollable message list — transparent, theme-adaptive."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from textual.app import ComposeResult
from textual.containers import VerticalScroll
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
            self.scroll_end(animate=False)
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
        self.scroll_end(animate=False)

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
        self.scroll_end(animate=False)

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
            self.scroll_end(animate=False)
            return
        self.seal_stream()
        if content and content.strip() != thought.strip():
            self.add_message("assistant", content)

    def begin_tool(self, name: str, args: Optional[Dict[str, Any]] = None) -> ToolCard:
        """Open a pending tool card. finish_tool settles the oldest one."""
        card = ToolCard(name, args or {}, pending=True)
        self.mount(card)
        self.scroll_end(animate=False)
        return card

    def finish_tool(self, output: str, success: bool = True) -> None:
        """Fill the oldest pending tool card. A missing card is shown already settled."""
        for child in self.children:
            if isinstance(child, ToolCard) and child.pending:
                child.finish(output, success)
                self.scroll_end(animate=False)
                return
        card = ToolCard("tool", {}, output=output, pending=False, success=success)
        self.mount(card)
        self.scroll_end(animate=False)

    def add_shell_pending(self, command: str, artifact: int) -> ShellCard:
        """Mount an Oh My Pi–style pending shell card; returns the widget for updates."""
        card = ShellCard.pending_card(command, artifact=artifact)
        self.mount(card)
        self.scroll_end(animate=False)
        return card

    def add_shell_result(self, result: "ShellResult", artifact: int) -> ShellCard:
        """Mount a finished shell card."""
        card = ShellCard.from_result(result, artifact=artifact)
        self.mount(card)
        self.scroll_end(animate=False)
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

    def show_welcome(self) -> None:
        """Re-mount the welcome block."""
        self.mount(WelcomeSplash())

    def refresh_user_backgrounds(self) -> None:
        """Repaint sent user messages after a theme change."""
        for row in self.query(TranscriptRow):
            row.apply_user_background()
