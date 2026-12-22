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

from clis.tui.commands import (
    SlashCompletion,
    SlashContext,
    SlashMenu,
    highlight_index,
    menu_footer,
    search_slash,
)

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
        Binding("ctrl+c", "composer_interrupt", "Clear or quit", show=False, priority=True),
        # Warp-style: → accepts same-line ghost when at end of buffer
        Binding("right", "composer_right", "Accept ghost", show=False, priority=True),
    ]

    class SubmitRequest(Message):
        """Ask parent Composer to submit current text."""

    class EscapeRequest(Message):
        """Ask App to cancel turn / clear / leave command mode."""

    class InterruptRequest(Message):
        """Ctrl+C: App clears a draft, or quits when the draft is already empty."""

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
    Composer #composer-prompt {
        width: 2;
        height: 1;
        color: $foreground;
        background: transparent;
    }
    Composer #composer-placeholder {
        color: $text-muted;
        text-style: italic;
        dock: top;
        height: 1;
        margin: 0;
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

    class SlashRequested(Message):
        """The draft starts with /. The app opens the selector."""

        def __init__(self, draft: str) -> None:
            self.draft = draft
            super().__init__()

    class MentionRequested(Message):
        """The current token starts with @. The app opens a file list."""

        def __init__(self, prefix: str) -> None:
            self.prefix = prefix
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
            live: str = "",
            title: str = "",
            question: str = "",
            footer: str = "",
            option_lines: Optional[list] = None,
        ) -> None:
            self.query = query
            self.visible = visible
            self.index = index
            self.lines = lines
            self.live = live
            self.title = title
            self.question = question
            self.footer = footer
            self.option_lines = option_lines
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
        # Slash palette. Open while the draft is a single line starting with /.
        self._slash_context = SlashContext()
        self._slash_menu: Optional[SlashMenu] = None
        self._slash_matches: list[SlashCompletion] = []
        self._slash_index = 0
        self._slash_missing = False
        self._slash_open = False
        self._slash_token_seen: Optional[str] = None
        self._slash_custom = False
        self._slash_custom_prefix = ""
        self._slash_custom_hint = ""

    def compose(self) -> ComposeResult:
        with Horizontal(id="composer-body"):
            yield Static("❯ ", id="composer-prompt")
            with Vertical(id="composer-edit"):
                yield Static("/ for commands", id="composer-placeholder")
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

    @property
    def slash_context(self) -> SlashContext:
        return self._slash_context

    @property
    def slash_open(self) -> bool:
        return self._slash_open

    def set_slash_context(self, ctx: SlashContext) -> None:
        """Replace the catalog context and repaint the open palette."""
        self._slash_context = ctx
        if self._slash_open:
            self._refresh_slash_menu(reset_index=False)

    def update_slash_live(self, **changes: object) -> None:
        """Update live catalog fields without moving the highlight to the top."""
        for key, value in changes.items():
            setattr(self._slash_context, key, value)
        if self._slash_open:
            self._refresh_slash_menu(reset_index=False)

    def clear_input(self) -> None:
        self._slash_custom = False
        self._slash_custom_prefix = ""
        self._slash_custom_hint = ""
        self._slash_missing = False
        self.input.load_text("")
        self.clear_shell_ghost()
        self._sync_placeholder()
        self._slash_token_seen = None
        self._slash_open = False
        self._slash_matches = []
        self._slash_menu = None
        if self.mode == "command":
            self.post_message(self.CommandQueryChanged("", visible=True))
        else:
            self.post_message(self.CommandQueryChanged("", visible=False, live=""))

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
            if self.mode == "shell":
                self._schedule_ghost_refresh()
                return
            self.clear_shell_ghost()
            if self._slash_query() is not None:
                self.post_message(self.SlashRequested(self.input.text))
                return
            mention = self._mention_prefix()
            if mention is not None:
                self.post_message(self.MentionRequested(mention))
                return
            if self.mode == "command":
                self.post_message(self.CommandQueryChanged(self.input.text, visible=True))

    def on_composer_input_submit_request(self, event: ComposerInput.SubmitRequest) -> None:
        event.stop()
        if self._slash_query() is not None:
            self.post_message(self.SlashRequested(self.input.text))
            return
        text = self.input.text.strip()
        if self.mode == "command" and not text:
            text = "help"
        if not text:
            return
        self._emit_submit(text)

    def on_composer_input_escape_request(self, event: ComposerInput.EscapeRequest) -> None:
        event.stop()
        if self._ghost_full:
            self.clear_shell_ghost()
            return
        self.post_message(self.CancelRequested())

    def on_composer_input_interrupt_request(self, event: ComposerInput.InterruptRequest) -> None:
        event.stop()
        self.post_message(self.QuitRequested())

    def on_composer_input_tab_request(self, event: ComposerInput.TabRequest) -> None:
        event.stop()
        if self._slash_query() is not None:
            self.post_message(self.SlashRequested(self.input.text))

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

    def _mention_prefix(self) -> Optional[str]:
        """The @token at the end of the draft, without the leading @."""
        text = self.input.text
        if not text or text.startswith("/"):
            return None
        token = text.rsplit(None, 1)[-1] if text.strip() else ""
        if token.startswith("@") and "\n" not in token:
            return token[1:]
        return None

    def replace_mention(self, path: str) -> None:
        """Replace the trailing @token with ``path``."""
        text = self.input.text
        if "@" not in text:
            self.input.load_text((text + " " + path).strip())
            return
        head, _sep, tail = text.rpartition("@")
        if tail and any(char.isspace() for char in tail):
            self.input.load_text(text.rstrip() + " " + path)
        else:
            self.input.load_text(head + path)
        try:
            self.input.cursor_location = (0, len(self.input.text))
        except Exception:
            pass
        self._sync_placeholder()

    def _slash_query(self) -> Optional[str]:
        """The draft when it is a slash command, including any argument."""
        text = self.input.text
        if "\n" in text or not text.startswith("/"):
            return None
        return text

    def _on_agent_text_changed(self) -> None:
        token = self._slash_query()
        if token is None:
            self._slash_custom = False
            self._refresh_slash_menu(reset_index=True)
            return
        if self._slash_custom:
            self._refresh_slash_menu(reset_index=False)
            return
        reset = token != self._slash_token_seen
        self._refresh_slash_menu(reset_index=reset)

    def _refresh_slash_menu(self, *, reset_index: bool) -> None:
        token = self._slash_query()
        if token is None:
            self._slash_open = False
            self._slash_matches = []
            self._slash_index = 0
            self._slash_missing = False
            self._slash_token_seen = None
            self._slash_menu = None
            self.post_message(self.CommandQueryChanged("", visible=False, live=""))
            return
        if self._slash_custom:
            menu = self._custom_menu(token)
            self._slash_matches = []
            self._slash_index = 0
            self._slash_missing = False
            self._slash_menu = menu
            self._slash_token_seen = token
            self._slash_open = True
            self._publish_menu(token, menu)
            return
        previous_name = None
        previous_index = self._slash_index
        if not reset_index and self._slash_matches:
            previous_name = self._slash_matches[
                min(self._slash_index, len(self._slash_matches) - 1)
            ].name
        menu = search_slash(token, self._slash_context)
        if reset_index:
            self._slash_index = 0
            self._slash_missing = False
        else:
            self._slash_index, self._slash_missing = highlight_index(
                menu.rows, previous_name, previous_index
            )
        self._slash_matches = menu.rows
        self._slash_menu = menu
        self._slash_token_seen = token
        self._slash_open = True
        self._publish_menu(token, menu)

    def _custom_menu(self, token: str) -> SlashMenu:
        base = search_slash(self._slash_custom_prefix or token, self._slash_context)
        return SlashMenu(
            title=base.title,
            question=self._slash_custom_hint or "Type a value",
            live=base.live,
            custom=True,
        )

    def _publish_menu(self, token: str, menu: SlashMenu) -> None:
        row = None
        if menu.rows and 0 <= self._slash_index < len(menu.rows):
            row = menu.rows[self._slash_index]
        footer = menu_footer(menu, row, missing=self._slash_missing)
        lines: list[str] = []
        for index, item in enumerate(menu.rows):
            mark = "›" if index == self._slash_index else " "
            lines.append(f"{mark} {item.label:<28} {item.description}")
        if not lines and not menu.footer_override and not menu.custom:
            lines.append("  No matching option")
        self.post_message(
            self.CommandQueryChanged(
                token,
                visible=True,
                index=self._slash_index,
                lines=lines,
                live=menu.live,
                title=menu.title,
                question=menu.question,
                footer=footer,
                option_lines=lines,
            )
        )

    def _submit_slash(self) -> None:
        """Enter selects the highlighted option, or submits a custom value."""
        if self._slash_custom:
            text = self.input.text.strip()
            prefix = self._slash_custom_prefix.strip()
            if not text or text == prefix or not text.startswith(prefix):
                return
            self._emit_submit(text)
            return
        if not self._slash_matches:
            return
        row = self._slash_matches[self._slash_index]
        if row.action == "other":
            self._enter_custom(row)
            return
        if row.action == "drill":
            self._drill(row)
            return
        if not row.text.strip():
            return
        self._emit_submit(row.text)

    def _emit_submit(self, text: str) -> None:
        self._slash_custom = False
        self.clear_shell_ghost()
        self.post_message(self.Submitted(text.strip(), self.mode))
        self.clear_input()

    def _enter_custom(self, row: SlashCompletion) -> None:
        prefix = self._completed_prefix()
        self._slash_custom = True
        self._slash_custom_prefix = prefix
        self._slash_custom_hint = row.description or "Type a value"
        self._set_text(prefix)

    def _drill(self, row: SlashCompletion) -> None:
        text = row.text
        if not text.endswith(" "):
            text += " "
        self._slash_custom = False
        self._set_text(text)

    def _fill(self, text: str) -> None:
        self._slash_custom = False
        self._set_text(text)

    def _set_text(self, text: str) -> None:
        changed = self.input.text != text
        self.input.load_text(text)
        try:
            self.input.cursor_location = (0, len(text))
        except Exception:
            pass
        self._sync_placeholder()
        if not changed:
            self._refresh_slash_menu(reset_index=False)

    def _completed_prefix(self) -> str:
        """Draft with the incomplete token removed and a trailing space."""
        text = self.input.text
        if text.endswith((" ", "\t")):
            return text if text.endswith(" ") else text.rstrip() + " "
        stripped = text.rstrip()
        if " " not in stripped:
            return stripped + " "
        head, _rest = stripped.rsplit(" ", 1)
        return head + " "

    def _pop_slash(self) -> None:
        """Esc leaves custom entry, or deletes the last token."""
        if self._slash_custom:
            self._slash_custom = False
            self._set_text(self._slash_custom_prefix or "/")
            return
        text = self.input.text
        if not text.startswith("/"):
            self.post_message(self.CancelRequested())
            return
        trailing = text.endswith((" ", "\t"))
        stripped = text.rstrip()
        if not trailing and " " not in stripped:
            self.clear_input()
            return
        if " " not in stripped:
            self._set_text("/")
            return
        head = stripped.rsplit(" ", 1)[0]
        self._set_text(head + " ")

    def move_slash(self, delta: int) -> bool:
        """Move the highlight. Returns False when the list is closed."""
        if not self._slash_open or not self._slash_matches:
            return False
        self._slash_index = (self._slash_index + delta) % len(self._slash_matches)
        self._refresh_slash_menu(reset_index=False)
        return True

    def complete_slash(self) -> bool:
        """Tab fills a value, or opens the next level for a parent row."""
        if self.busy or not self._slash_open or self._slash_custom or not self._slash_matches:
            return False
        row = self._slash_matches[self._slash_index]
        if row.action == "other":
            self._enter_custom(row)
            return True
        if row.action == "drill":
            self._drill(row)
            return True
        self._fill(row.text)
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
