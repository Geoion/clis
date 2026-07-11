"""Scrollable message list — transparent, theme-adaptive."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Static

WELCOME_TEXT = """[b]Welcome to CLIS[/b]

[b]Modes[/b]
  [green]shell >[/]     run via your default shell profile (zsh/bash/…) — no LLM
  [blue]agent >[/]     AI coding agent — calls the LLM
  [magenta]command >[/]   built-in CLIS commands (/model, /help, …) — live search

[b]Tab[/b]
  Short Tab          shell ↔ agent
  Long Tab           enter command mode (from shell/agent)
  Short Tab in command  return to previous mode

[b]Keys[/b]
  Enter              send
  Alt+Enter          newline
  Esc                cancel turn / clear input
  Ctrl+C             quit
  Ctrl+T             cycle theme (ansi / dark / light)

Type below to get started. Background is transparent — follows your terminal dark/light."""


class MessageList(VerticalScroll):
    """Scrollable transcript of user / assistant / tool messages."""

    DEFAULT_CSS = """
    MessageList {
        height: 1fr;
        border: none;
        padding: 0 2;
        background: transparent;
        scrollbar-background: transparent;
        scrollbar-color: $primary 50%;
    }
    MessageList > Static {
        margin: 0 0 1 0;
        width: 100%;
        padding: 0 1;
        background: transparent;
    }
    .msg-user {
        color: $foreground;
        background: $surface 35%;
        border-left: thick $accent;
        padding: 1 1;
    }
    .msg-user.msg-command {
        border-left: thick $secondary;
    }
    .msg-user.msg-shell {
        border-left: thick $success;
    }
    .msg-assistant {
        color: $foreground;
        padding: 0 1;
        background: transparent;
    }
    .msg-tool {
        color: $text-muted;
        background: $surface 25%;
        border-left: thick $warning;
        padding: 0 1;
    }
    .msg-system {
        color: $text-muted;
        background: transparent;
    }
    .msg-welcome {
        color: $foreground;
        background: $surface 30%;
        border: round $primary 50%;
        padding: 1 2;
        margin: 1 0;
    }
    .msg-error {
        color: $error;
        background: $error 15%;
        border-left: thick $error;
        padding: 0 1;
    }
    .msg-shell {
        color: $foreground;
        background: $success 12%;
        border-left: thick $success;
        padding: 0 1;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static(WELCOME_TEXT, classes="msg-welcome", id="welcome-msg", markup=True)

    def add_message(self, role: str, content: str, classes: str = "") -> None:
        """Append a message bubble and scroll to end."""
        css = classes or f"msg-{role}"
        label = {
            "user": "You",
            "assistant": "CLIS",
            "tool": "Tool",
            "system": "System",
            "error": "Error",
            "thinking": "Thinking",
            "warning": "Warning",
            "shell": "Shell",
            "command": "Command",
        }.get(role, role)
        display = content if len(content) <= 3000 else content[:3000] + "\n… (truncated)"
        safe = (
            display.replace("[", "\\[")
            if role not in ("system",)
            else display
        )
        widget = Static(f"[b]{label}[/b]\n{safe}", classes=css, markup=True)
        self.mount(widget)
        self.scroll_end(animate=False)

    def clear_messages(self) -> None:
        """Remove all message widgets (including welcome)."""
        for child in list(self.children):
            child.remove()

    def show_welcome(self) -> None:
        """Re-mount the welcome block."""
        self.mount(Static(WELCOME_TEXT, classes="msg-welcome", id="welcome-msg", markup=True))
