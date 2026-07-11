"""Composer with shell / agent / command modes and Tab short/long press."""

from __future__ import annotations

from typing import Literal, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static, TextArea

InputMode = Literal["shell", "agent", "command"]

# Key-repeat within this window after first Tab ⇒ long press → command mode
_TAB_LONG_MS = 0.28


class ComposerInput(TextArea):
    """TextArea with Enter=submit and Tab=mode handling."""

    BINDINGS = [
        Binding("enter", "composer_submit", "Send", show=False, priority=True),
        Binding("alt+enter", "composer_newline", "Newline", show=False, priority=True),
        Binding("ctrl+j", "composer_newline", "Newline", show=False, priority=True),
        Binding("tab", "composer_tab", "Mode", show=False, priority=True),
        Binding("escape", "composer_escape", "Cancel", show=False, priority=True),
        Binding("ctrl+c", "composer_interrupt", "Quit", show=False, priority=True),
    ]

    class SubmitRequest(Message):
        pass

    class EscapeRequest(Message):
        pass

    class InterruptRequest(Message):
        pass

    class TabRequest(Message):
        pass

    def action_composer_submit(self) -> None:
        self.post_message(self.SubmitRequest())

    def action_composer_newline(self) -> None:
        self.insert("\n")

    def action_composer_escape(self) -> None:
        self.post_message(self.EscapeRequest())

    def action_composer_interrupt(self) -> None:
        self.post_message(self.InterruptRequest())

    def action_composer_tab(self) -> None:
        self.post_message(self.TabRequest())


class Composer(Vertical):
    """
    Modes:
      shell >    — user shell profile
      agent >    — LLM agent
      command >  — built-in CLIS commands (search)

    Tab: short = shell ↔ agent (or leave command → previous)
         long  = enter command mode from shell/agent
    """

    DEFAULT_CSS = """
    Composer {
        height: auto;
        max-height: 12;
        margin: 0 1 1 1;
        padding: 0;
        border: round $primary 60%;
        background: transparent;
    }
    Composer:focus-within {
        border: round $accent;
    }
    Composer.-busy {
        border: round $primary 30%;
    }
    Composer.-mode-shell:focus-within {
        border: round $success;
    }
    Composer.-mode-agent:focus-within {
        border: round $accent;
    }
    Composer.-mode-command:focus-within {
        border: round $secondary;
    }
    Composer > #composer-body {
        height: auto;
        max-height: 9;
        padding: 0 1;
        background: transparent;
    }
    Composer #mode-gutter {
        width: 11;
        color: $accent;
        text-style: bold;
        padding: 0;
        content-align: left top;
        background: transparent;
    }
    Composer.-mode-shell #mode-gutter {
        color: $success;
    }
    Composer.-mode-agent #mode-gutter {
        color: $accent;
    }
    Composer.-mode-command #mode-gutter {
        color: $secondary;
    }
    Composer #composer-input {
        height: auto;
        min-height: 1;
        max-height: 8;
        border: none;
        background: transparent;
        padding: 0;
        width: 1fr;
        color: $foreground;
    }
    Composer #composer-input:focus {
        border: none;
        background: transparent;
    }
    Composer #composer-placeholder {
        color: $text-muted;
        text-style: italic;
        dock: top;
        height: 1;
        margin: 0 1 0 12;
        layer: above;
        background: transparent;
    }
    """

    busy: reactive[bool] = reactive(False)
    mode: reactive[InputMode] = reactive("agent")

    class Submitted(Message):
        def __init__(self, value: str, mode: InputMode) -> None:
            self.value = value
            self.mode = mode
            super().__init__()

    class CancelRequested(Message):
        pass

    class QuitRequested(Message):
        pass

    class ModeChanged(Message):
        def __init__(self, mode: InputMode) -> None:
            self.mode = mode
            super().__init__()

    class CommandQueryChanged(Message):
        """Fired when command-mode query text changes (for suggest panel)."""

        def __init__(self, query: str) -> None:
            self.query = query
            super().__init__()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._mode_before_command: InputMode = "agent"
        self._tab_armed: bool = False
        self._tab_timer: Optional[Timer] = None

    def compose(self) -> ComposeResult:
        yield Static("Ask the agent…", id="composer-placeholder")
        with Horizontal(id="composer-body"):
            yield Static("agent >", id="mode-gutter")
            area = ComposerInput("", id="composer-input")
            area.show_line_numbers = False
            yield area

    @property
    def input(self) -> ComposerInput:
        return self.query_one("#composer-input", ComposerInput)

    def on_mount(self) -> None:
        self.input.show_line_numbers = False
        self._apply_mode_chrome()

    def watch_busy(self, busy: bool) -> None:
        self.set_class(busy, "-busy")

    def watch_mode(self, mode: InputMode) -> None:
        self._apply_mode_chrome()
        if mode == "command":
            self.post_message(self.CommandQueryChanged(self.input.text))
        else:
            self.post_message(self.CommandQueryChanged(""))

    def _apply_mode_chrome(self) -> None:
        self.set_class(self.mode == "shell", "-mode-shell")
        self.set_class(self.mode == "agent", "-mode-agent")
        self.set_class(self.mode == "command", "-mode-command")
        self.query_one("#mode-gutter", Static).update(f"{self.mode} >")
        ph = self.query_one("#composer-placeholder", Static)
        if self.mode == "shell":
            ph.update("Run a shell command…")
        elif self.mode == "command":
            ph.update("Search built-in commands…  e.g. model, help, clear")
        else:
            ph.update("Ask the agent…")
        self._sync_placeholder()

    def set_mode(self, mode: InputMode, *, remember: bool = True) -> None:
        if mode == "command" and self.mode != "command":
            if remember and self.mode in ("shell", "agent"):
                self._mode_before_command = self.mode
        self.mode = mode
        self.post_message(self.ModeChanged(mode))

    def enter_command_mode(self) -> None:
        if self.mode != "command":
            self.set_mode("command")
            self.clear_input()

    def leave_command_mode(self) -> None:
        prev = self._mode_before_command if self._mode_before_command != "command" else "agent"
        self.set_mode(prev, remember=False)
        self.clear_input()

    def toggle_shell_agent(self) -> None:
        nxt: InputMode = "shell" if self.mode == "agent" else "agent"
        self.set_mode(nxt)

    def _cancel_tab_timer(self) -> None:
        if self._tab_timer is not None:
            self._tab_timer.stop()
            self._tab_timer = None

    def handle_tab(self) -> None:
        """
        Short Tab: shell ↔ agent, or leave command → previous.
        Long Tab (key repeat / second Tab before timeout): enter command mode.
        """
        if self._tab_armed:
            # Long press / key-repeat
            self._cancel_tab_timer()
            self._tab_armed = False
            if self.mode != "command":
                self.enter_command_mode()
            return

        self._tab_armed = True
        self._cancel_tab_timer()
        self._tab_timer = self.set_timer(_TAB_LONG_MS, self._on_tab_short_timeout)

    def _on_tab_short_timeout(self) -> None:
        self._tab_timer = None
        if not self._tab_armed:
            return
        self._tab_armed = False
        if self.mode == "command":
            self.leave_command_mode()
        else:
            self.toggle_shell_agent()

    def focus_input(self) -> None:
        self.input.focus()

    def clear_input(self) -> None:
        self.input.load_text("")
        self._sync_placeholder()
        if self.mode == "command":
            self.post_message(self.CommandQueryChanged(""))

    def _sync_placeholder(self) -> None:
        ph = self.query_one("#composer-placeholder", Static)
        ph.display = not bool(self.input.text.strip())

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area is self.input:
            self._sync_placeholder()
            if self.mode == "command":
                self.post_message(self.CommandQueryChanged(self.input.text))

    def on_composer_input_submit_request(self, event: ComposerInput.SubmitRequest) -> None:
        event.stop()
        if self.busy:
            return
        text = self.input.text.strip()
        if not text and self.mode != "command":
            return
        # In command mode with empty query, treat as /help
        if self.mode == "command" and not text:
            text = "help"
        self.post_message(self.Submitted(text, self.mode))
        self.clear_input()

    def on_composer_input_tab_request(self, event: ComposerInput.TabRequest) -> None:
        event.stop()
        self.handle_tab()

    def on_composer_input_escape_request(self, event: ComposerInput.EscapeRequest) -> None:
        event.stop()
        self.post_message(self.CancelRequested())

    def on_composer_input_interrupt_request(self, event: ComposerInput.InterruptRequest) -> None:
        event.stop()
        self.post_message(self.QuitRequested())
