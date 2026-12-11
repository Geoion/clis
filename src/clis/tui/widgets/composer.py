"""
Composer for the agent. Typing / opens the built-in command list.

Shell completion (Warp-style, same line):
  Ghost suffix is painted inside TextArea via get_line() (dim italic).
  Right-arrow (at end of input) accepts the ghost.

Key handling lives on ComposerInput (not the parent Vertical): Textual's TextArea
consumes Enter/Tab unless high-priority bindings are on the focused widget.
"""

from __future__ import annotations

import os
from typing import Literal, Optional

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.reactive import reactive
from textual.timer import Timer
from textual.widgets import Static, TextArea

from clis.tui.commands import SlashCompletion, search_slash

InputMode = Literal["shell", "agent", "command"]

# Debounce ghost refresh while typing
_GHOST_DEBOUNCE_MS = 0.05

_GHOST_STYLE = Style(dim=True, italic=True)


class ComposerInput(TextArea):
    """
    Focused editor widget.

    TextArea maps Enter → newline by default; priority bindings override so
    Enter submits and Tab drives mode switching.

    ``ghost_suffix`` is appended (dim) on the last line during render only —
    it is not part of the document / not submitted.
    """

    BINDINGS = [
        Binding("enter", "composer_submit", "Send", show=False, priority=True),
        Binding("tab", "composer_tab", "Complete", show=False, priority=True),
        Binding("up", "composer_up", "Previous command", show=False, priority=True),
        Binding("down", "composer_down", "Next command", show=False, priority=True),
        Binding("alt+enter", "composer_newline", "Newline", show=False, priority=True),
        Binding("ctrl+j", "composer_newline", "Newline", show=False, priority=True),
        Binding("escape", "composer_escape", "Cancel", show=False, priority=True),
        Binding("ctrl+c", "composer_interrupt", "Quit", show=False, priority=True),
        # Warp-style: → accepts same-line ghost when at end of buffer
        Binding("right", "composer_right", "Accept ghost", show=False, priority=True),
    ]

    class SubmitRequest(Message):
        """Ask parent Composer to submit current text."""

    class EscapeRequest(Message):
        """Ask App to cancel turn / clear / leave command mode."""

    class InterruptRequest(Message):
        """Ask App to quit (Ctrl+C)."""

    class RightRequest(Message):
        """Right arrow — Composer accepts ghost or moves cursor."""

    class TabRequest(Message):
        """Tab completes the highlighted slash command."""

    class UpRequest(Message):
        """Up moves the slash-command highlight, or the caret when the list is closed."""

    class DownRequest(Message):
        """Down moves the slash-command highlight, or the caret when the list is closed."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # Render-only completion suffix (not in the document)
        self.ghost_suffix: str = ""

    def get_line(self, line_index: int) -> Text:
        """Extend TextArea line render with a dim ghost suffix on the last line."""
        line_string = self.document.get_line(line_index)
        text = Text(line_string, end="")
        if (
            self.ghost_suffix
            and line_index == self.document.line_count - 1
            and "\n" not in self.ghost_suffix
        ):
            text.append(self.ghost_suffix, style=_GHOST_STYLE)
        return text

    def set_ghost_suffix(self, suffix: str) -> None:
        """Update ghost and repaint without layout changes."""
        if suffix == self.ghost_suffix:
            return
        self.ghost_suffix = suffix
        self.refresh()

    def action_composer_submit(self) -> None:
        self.post_message(self.SubmitRequest())

    def action_composer_newline(self) -> None:
        self.insert("\n")

    def action_composer_escape(self) -> None:
        self.post_message(self.EscapeRequest())

    def action_composer_interrupt(self) -> None:
        self.post_message(self.InterruptRequest())

    def action_composer_right(self) -> None:
        self.post_message(self.RightRequest())

    def action_composer_tab(self) -> None:
        self.post_message(self.TabRequest())

    def action_composer_up(self) -> None:
        self.post_message(self.UpRequest())

    def action_composer_down(self) -> None:
        self.post_message(self.DownRequest())


class Composer(Vertical):
    """Input under a single rule. Slash commands open from the same box."""

    DEFAULT_CSS = """
    Composer {
        height: auto;
        max-height: 12;
        margin: 0 1 0 1;
        padding: 0;
        border: none;
        border-top: solid $primary 40%;
        background: transparent;
    }
    Composer:focus-within {
        border-top: solid $accent;
    }
    Composer.-busy {
        border-top: solid $primary 30%;
    }
    Composer > #composer-body {
        height: auto;
        max-height: 9;
        padding: 0 1;
        background: transparent;
    }
    Composer #composer-edit {
        width: 1fr;
        height: auto;
        background: transparent;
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
        margin: 0 1;
        layer: above;
        background: transparent;
    }
    """

    busy: reactive[bool] = reactive(False)
    mode: reactive[InputMode] = reactive("agent")

    class Submitted(Message):
        """User pressed Enter; ``mode`` tells App which runner to use."""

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
        """Ask the app to show or hide the slash-command list."""

        def __init__(
            self,
            query: str,
            *,
            visible: bool = False,
            index: int = 0,
            lines: Optional[list] = None,
        ) -> None:
            self.query = query
            self.visible = visible
            self.index = index
            self.lines = lines
            super().__init__()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Mode to restore when leaving a leftover command prompt
        self._mode_before_command: InputMode = "agent"
        self._ghost_timer: Optional[Timer] = None
        # Full line applied when Right accepts the ghost
        self._ghost_full: Optional[str] = None
        # Working directory for path completions (App may update)
        self.shell_cwd: str = os.getcwd()
        # Slash-command menu. Open while the draft is a single line starting with /
        # and the command name has no argument yet.
        self._slash_matches: list[SlashCompletion] = []
        self._slash_index = 0
        self._slash_open = False
        self._slash_hidden = False
        self._slash_token_seen: Optional[str] = None

    def compose(self) -> ComposeResult:
        yield Static("/ for commands", id="composer-placeholder")
        with Horizontal(id="composer-body"):
            with Vertical(id="composer-edit"):
                area = ComposerInput("", id="composer-input")
                area.show_line_numbers = False
                yield area

    @property
    def input(self) -> ComposerInput:
        return self.query_one("#composer-input", ComposerInput)

    def on_mount(self) -> None:
        self.input.show_line_numbers = False
        self._apply_mode_chrome()
        self.clear_shell_ghost()

    def watch_busy(self, busy: bool) -> None:
        self.set_class(busy, "-busy")

    def watch_mode(self, mode: InputMode) -> None:
        self._apply_mode_chrome()
        self.clear_shell_ghost()
        # Empty query still refreshes the full command list when entering command mode
        if mode == "command":
            self.post_message(self.CommandQueryChanged(self.input.text, visible=True))
        else:
            self.post_message(self.CommandQueryChanged("", visible=False))
        if mode == "shell":
            self._schedule_ghost_refresh()

    def _apply_mode_chrome(self) -> None:
        """Update the mode class and placeholder copy."""
        self.set_class(self.mode == "shell", "-mode-shell")
        self.set_class(self.mode == "agent", "-mode-agent")
        self.set_class(self.mode == "command", "-mode-command")
        ph = self.query_one("#composer-placeholder", Static)
        if self.mode == "shell":
            ph.update("Shell…  → accepts hint")
        elif self.mode == "command":
            ph.update("Search built-in commands…  e.g. model, help, clear")
        else:
            ph.update("/ for commands")
        self._sync_placeholder()

    def set_mode(self, mode: InputMode, *, remember: bool = True) -> None:
        """Switch mode; optionally remember prior shell/agent for command exit."""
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

    def focus_input(self) -> None:
        self.input.focus()

    def clear_input(self) -> None:
        self.input.load_text("")
        self.clear_shell_ghost()
        self._sync_placeholder()
        self._slash_hidden = False
        self._slash_token_seen = None
        self._slash_open = False
        self._slash_matches = []
        if self.mode == "command":
            self.post_message(self.CommandQueryChanged("", visible=True))
        else:
            self.post_message(self.CommandQueryChanged("", visible=False))

    def _sync_placeholder(self) -> None:
        ph = self.query_one("#composer-placeholder", Static)
        ph.display = not bool(self.input.text)

    def clear_shell_ghost(self) -> None:
        """Clear cached completion and TextArea ghost paint."""
        self._ghost_full = None
        if self._ghost_timer is not None:
            self._ghost_timer.stop()
            self._ghost_timer = None
        try:
            self.input.set_ghost_suffix("")
        except Exception:
            pass

    def _schedule_ghost_refresh(self) -> None:
        if self._ghost_timer is not None:
            self._ghost_timer.stop()
        self._ghost_timer = self.set_timer(_GHOST_DEBOUNCE_MS, self._refresh_shell_ghost)

    def _refresh_shell_ghost(self) -> None:
        """Prefetch best completion and paint dim suffix inside the TextArea line."""
        self._ghost_timer = None
        if self.mode != "shell" or self.busy:
            self.clear_shell_ghost()
            return

        line = self.input.text
        # Ghost only for single-line shell input (Warp-style)
        if "\n" in line or not line.strip():
            self.clear_shell_ghost()
            return

        from clis.tui.shell_complete import apply_completion, complete_shell_line

        matches = complete_shell_line(line, cwd=self.shell_cwd, limit=1)
        if not matches:
            self.clear_shell_ghost()
            return

        full = apply_completion(line, matches[0])
        if not full.startswith(line) or full == line or "\n" in full:
            self.clear_shell_ghost()
            return

        self._ghost_full = full
        self.input.set_ghost_suffix(full[len(line) :])

    def accept_shell_ghost(self) -> bool:
        """
        Accept the current ghost suggestion into the input.

        Returns True if a ghost was applied.
        """
        if self.mode != "shell":
            return False
        if not self._ghost_full:
            self._refresh_shell_ghost()
        if not self._ghost_full:
            return False
        full = self._ghost_full
        self.input.load_text(full)
        try:
            self.input.cursor_location = (0, len(full))
        except Exception:
            pass
        self.clear_shell_ghost()
        self._sync_placeholder()
        self._schedule_ghost_refresh()
        return True

    def _cursor_at_end(self) -> bool:
        """True when the caret is at the end of the buffer (Warp accept zone)."""
        try:
            row, col = self.input.cursor_location
            text = self.input.text
            lines = text.split("\n") if text else [""]
            last = len(lines) - 1
            return row == last and col >= len(lines[last])
        except Exception:
            return True

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if event.text_area is self.input:
            self._sync_placeholder()
            if self.mode == "command":
                self.post_message(self.CommandQueryChanged(self.input.text, visible=True))
            elif self.mode == "shell":
                self._schedule_ghost_refresh()
            else:
                self.clear_shell_ghost()
                self._on_agent_text_changed()

    def on_composer_input_submit_request(self, event: ComposerInput.SubmitRequest) -> None:
        event.stop()
        if self.busy:
            return
        text = self.input.text.strip()
        if self._slash_open and self._slash_matches:
            text = self._slash_matches[self._slash_index].text
        if not text and self.mode != "command":
            return
        # Empty submit in command mode defaults to help
        if self.mode == "command" and not text:
            text = "help"
        self.clear_shell_ghost()
        self.post_message(self.Submitted(text, self.mode))
        self.clear_input()

    def on_composer_input_escape_request(self, event: ComposerInput.EscapeRequest) -> None:
        event.stop()
        if self._ghost_full:
            self.clear_shell_ghost()
            return
        if self._slash_open:
            self._slash_hidden = True
            self._refresh_slash_menu(reset_index=False)
            return
        self.post_message(self.CancelRequested())

    def on_composer_input_interrupt_request(self, event: ComposerInput.InterruptRequest) -> None:
        event.stop()
        self.post_message(self.QuitRequested())

    def on_composer_input_tab_request(self, event: ComposerInput.TabRequest) -> None:
        event.stop()
        self.complete_slash()

    def on_composer_input_up_request(self, event: ComposerInput.UpRequest) -> None:
        event.stop()
        if self.move_slash(-1):
            return
        try:
            self.input.action_cursor_up()
        except Exception:
            pass

    def on_composer_input_down_request(self, event: ComposerInput.DownRequest) -> None:
        event.stop()
        if self.move_slash(1):
            return
        try:
            self.input.action_cursor_down()
        except Exception:
            pass

    def _slash_query(self) -> Optional[str]:
        """The draft when it is a slash command, including any argument."""
        text = self.input.text
        if "\n" in text or not text.startswith("/"):
            return None
        return text

    def _on_agent_text_changed(self) -> None:
        token = self._slash_query()
        reset = token != self._slash_token_seen
        if reset:
            self._slash_hidden = False
        self._refresh_slash_menu(reset_index=reset)

    def _refresh_slash_menu(self, *, reset_index: bool) -> None:
        token = self._slash_query()
        if token is None:
            self._slash_hidden = False
            self._slash_open = False
            self._slash_matches = []
            self._slash_index = 0
            self._slash_token_seen = None
            self.post_message(self.CommandQueryChanged("", visible=False))
            return
        if self._slash_hidden:
            self._slash_open = False
            self._slash_matches = []
            self._slash_token_seen = token
            self.post_message(self.CommandQueryChanged("", visible=False))
            return
        if reset_index:
            self._slash_index = 0
        matches = search_slash(token)
        self._slash_matches = matches
        if matches:
            self._slash_index %= len(matches)
        else:
            self._slash_index = 0
        self._slash_token_seen = token
        self._slash_open = True
        lines = []
        for index, item in enumerate(matches):
            mark = "›" if index == self._slash_index else " "
            lines.append(f"{mark} {item.label:<28} {item.description}")
        if not lines:
            lines.append(f"No commands matching {token!r}")
        self.post_message(
            self.CommandQueryChanged(token, visible=True, index=self._slash_index, lines=lines)
        )

    def move_slash(self, delta: int) -> bool:
        """Move the highlight. Returns False when the list is closed."""
        if not self._slash_open or not self._slash_matches:
            return False
        self._slash_index = (self._slash_index + delta) % len(self._slash_matches)
        self._refresh_slash_menu(reset_index=False)
        return True

    def complete_slash(self) -> bool:
        """Fill the highlighted command. A second Tab adds a space for arguments."""
        if not self._slash_open or not self._slash_matches:
            return False
        cmd = self._slash_matches[self._slash_index]
        completed = cmd.text
        if self.input.text == completed and " " not in completed:
            completed += " "
        self._slash_hidden = False
        self.input.load_text(completed)
        try:
            self.input.cursor_location = (0, len(completed))
        except Exception:
            pass
        self._sync_placeholder()
        return True

    def on_composer_input_right_request(self, event: ComposerInput.RightRequest) -> None:
        event.stop()
        # Warp: → at end of input fills the ghost; otherwise move caret
        if self._cursor_at_end() and self.accept_shell_ghost():
            return
        try:
            self.input.action_cursor_right()
        except Exception:
            pass
