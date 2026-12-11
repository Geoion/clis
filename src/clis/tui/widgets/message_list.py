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
    /* User prompt: plain markdown, no filled block. */
    MessageList TranscriptRow.msg-user {
        background: transparent;
        color: $foreground;
        padding: 0 1;
        margin: 0 0 1 0;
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
            path = info.get("path")
            if path:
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
            widget = TranscriptRow(display, role="thinking" if role == "thinking" else role, classes=css)
        else:
            widget = Static(display, classes=css, markup=False)
        self.mount(widget)
        self.scroll_end(animate=False)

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
