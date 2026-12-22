"""Focused slash selector. It replaces the composer while a command is open."""

from __future__ import annotations

from rich.style import Style
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Static

from clis.tui.commands import (
    SlashCompletion,
    SlashContext,
    SlashMenu,
    highlight_index,
    menu_footer,
    search_slash,
    split_slash_draft,
)
from clis.tui.shell_highlight import highlight_shell_command
from clis.tui.widgets.transcript import render_diff_preview


class SlashSelector(Vertical):
    """Command selector with its own filter, highlight, and result body."""

    can_focus = True

    DEFAULT_CSS = """
    SlashSelector {
        display: none;
        height: auto;
        max-height: 18;
        margin: 0 1 0 1;
        padding: 0 1;
        border-top: solid $accent;
        background: transparent;
    }
    SlashSelector.-open {
        display: block;
    }
    SlashSelector #selector-title {
        height: auto;
        color: $text;
    }
    SlashSelector #selector-draft {
        height: 1;
        color: $foreground;
    }
    SlashSelector #selector-options {
        height: auto;
        max-height: 10;
        overflow-y: auto;
    }
    SlashSelector #selector-body {
        height: auto;
        max-height: 12;
        overflow-y: auto;
        display: none;
    }
    SlashSelector.-view #selector-options {
        display: none;
    }
    SlashSelector.-view #selector-body {
        display: block;
    }
    SlashSelector.-preview #selector-body {
        display: block;
        max-height: 8;
    }
    SlashSelector #selector-footer {
        height: auto;
        color: $text-muted;
    }
    """

    BINDINGS = [
        Binding("up", "move_up", "Up", show=False, priority=True),
        Binding("down", "move_down", "Down", show=False, priority=True),
        Binding("enter", "activate", "Enter", show=False, priority=True),
        Binding("tab", "complete", "Complete", show=False, priority=True),
        Binding("escape", "back", "Back", show=False, priority=True),
        Binding("backspace", "backspace", "Backspace", show=False, priority=True),
        Binding("pageup", "page_up", "Page up", show=False, priority=True),
        Binding("pagedown", "page_down", "Page down", show=False, priority=True),
    ]

    class Ran(Message):
        """Enter chose a command to run, or a tree entry to open."""

        def __init__(self, text: str, *, pick: bool = False) -> None:
            self.text = text
            self.pick = pick
            super().__init__()

    class Closed(Message):
        """The selector closed and the composer should take focus."""

    class LiveChanged(Message):
        """The visible level needs a live catalog, or no longer does."""

        def __init__(self, live: str, *, visible: bool) -> None:
            self.live = live
            self.visible = visible
            super().__init__()

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self._open = False
        self._draft = "/"
        self._slash_ctx = SlashContext()
        self._menu = SlashMenu(title="Commands", question="")
        self._matches: list[SlashCompletion] = []
        self._index = 0
        self._missing = False
        self._custom = False
        self._custom_prefix = ""
        self._custom_hint = ""
        self._custom_value = ""
        self._view_title = ""
        self._view_body = ""
        self._note = ""
        self._choice_rows: list[SlashCompletion] = []
        self._choice_title = ""
        self._choice_question = ""
        self.choice_kind = ""
        self._preview = ""
        self._preview_command = False

    def compose(self) -> ComposeResult:
        yield Static("", id="selector-title")
        yield Static("", id="selector-draft")
        yield VerticalScroll(
            Static("", id="selector-body-text"), id="selector-body", can_focus=False
        )
        yield VerticalScroll(
            Static("", id="selector-lines"), id="selector-options", can_focus=False
        )
        yield Static("", id="selector-footer")

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def draft(self) -> str:
        return self._draft

    def _prompt_draft(self, text: str) -> str:
        """Show the same ❯ marker as the composer input line."""
        return f"❯ {text}" if text else "❯ "

    @property
    def matches(self) -> list[SlashCompletion]:
        return self._matches

    @property
    def index(self) -> int:
        return self._index

    @property
    def custom(self) -> bool:
        return self._custom

    @property
    def missing(self) -> bool:
        return self._missing

    @property
    def note(self) -> str:
        return self._note

    @property
    def view_body(self) -> str:
        return self._view_body

    @property
    def slash_context(self) -> SlashContext:
        return self._slash_ctx

    def open_with(self, draft: str, context: SlashContext) -> None:
        """Show the selector for ``draft`` and take focus."""
        text = draft.replace("\n", " ").strip() or "/"
        if draft.endswith(" ") and text != "/":
            text += " "
        if not text.startswith("/"):
            text = "/" + text
        self._open = True
        self._slash_ctx = context
        self._custom = False
        self._custom_prefix = ""
        self._custom_hint = ""
        self._custom_value = ""
        self._view_title = ""
        self._view_body = ""
        self._note = ""
        self._choice_rows = []
        self.choice_kind = ""
        self._preview = ""
        self._preview_command = False
        self._draft = text
        self.add_class("-open")
        self.remove_class("-view")
        self.remove_class("-preview")
        self._refresh(reset_index=True)
        self.focus()

    def close(self) -> None:
        """Hide the selector. The app returns focus to the composer."""
        if not self._open:
            return
        self._open = False
        self._custom = False
        self._view_body = ""
        self._note = ""
        self._choice_rows = []
        self.choice_kind = ""
        self._preview = ""
        self._preview_command = False
        self.remove_class("-open")
        self.remove_class("-view")
        self.remove_class("-preview")
        self.post_message(self.LiveChanged("", visible=False))
        self.post_message(self.Closed())

    def set_context(self, context: SlashContext) -> None:
        self._slash_ctx = context
        if self._open and not self._view_body:
            self._refresh(reset_index=False)

    def update_live(self, **changes: object) -> None:
        for key, value in changes.items():
            setattr(self._slash_ctx, key, value)
        if self._open and not self._view_body:
            self._refresh(reset_index=False)

    def open_choices(
        self,
        title: str,
        question: str,
        rows: list[SlashCompletion],
        *,
        kind: str,
        preview: str = "",
        preview_command: bool = False,
    ) -> None:
        """Show a fixed choice list that is not a slash command."""
        self._open = True
        self._custom = False
        self._view_title = ""
        self._view_body = ""
        self._note = ""
        self._choice_title = title
        self._choice_question = question
        self._choice_rows = list(rows)
        self.choice_kind = kind
        self._preview = preview
        self._preview_command = preview_command
        self._draft = ""
        self._matches = list(rows)
        self._index = 0
        self._missing = False
        self._menu = SlashMenu(title=title, question=question, rows=list(rows))
        self.add_class("-open")
        self.remove_class("-view")
        if preview:
            self.add_class("-preview")
        else:
            self.remove_class("-preview")
        self._paint()
        self.focus()

    def show_view(self, title: str, body: str) -> None:
        """Keep the selector open and show a command result."""
        self._view_title = title
        self._view_body = body
        self._note = ""
        self._custom = False
        self.add_class("-view")
        self._paint()
        self.focus()

    def set_note(self, note: str) -> None:
        """Show a confirmation or an error in the footer."""
        self._note = note
        self._paint()

    def return_to(self, draft: str) -> None:
        """Leave a result view and show ``draft`` again."""
        self._view_title = ""
        self._view_body = ""
        self.remove_class("-view")
        self._draft = draft
        self._custom = False
        self._refresh(reset_index=True)
        self.focus()

    def action_move_up(self) -> None:
        self._move(-1)

    def action_move_down(self) -> None:
        self._move(1)

    def action_activate(self) -> None:
        self._activate()

    def action_complete(self) -> None:
        self._complete()

    def action_back(self) -> None:
        self.back()

    def action_backspace(self) -> None:
        self._backspace()

    def action_page_up(self) -> None:
        self._scroll_page(-1)

    def action_page_down(self) -> None:
        self._scroll_page(1)

    def on_key(self, event) -> None:
        if not self._open:
            return
        if self._view_body:
            if event.key == "escape":
                self.close()
                event.stop()
            return
        if self.choice_kind:
            character = event.character
            if character and character.isprintable() and event.key not in ("enter", "tab"):
                self._draft += character
                needle = self._draft.lower()
                self._matches = [
                    row
                    for row in self._choice_rows
                    if needle in row.label.lower() or needle in row.text.lower()
                ]
                self._index = 0
                self._paint()
                event.stop()
                event.prevent_default()
            return
        character = event.character
        if character and character.isprintable() and event.key not in ("enter", "tab"):
            self._type(character)
            event.stop()
            event.prevent_default()

    def back(self) -> None:
        """Esc leaves a result, a custom value, or one menu level."""
        if not self._open:
            return
        if self._view_body:
            self.close()
            return
        if self.choice_kind:
            self.close()
            return
        if self._custom:
            self._custom = False
            self._custom_value = ""
            self._draft = self._custom_prefix or "/"
            self._refresh(reset_index=False)
            return
        draft = split_slash_draft(self._draft)
        if draft is None or draft.phase == "command":
            self.close()
            return
        if not draft.done and not draft.typed:
            self._draft = "/"
            self._refresh(reset_index=True)
            return
        if draft.typed and not self._draft.endswith(" "):
            self._draft = self._completed_prefix()
            self._refresh(reset_index=True)
            return
        if draft.done:
            head = self._draft.rstrip().rsplit(" ", 1)[0]
            self._draft = head + " "
            self._refresh(reset_index=True)
            return
        self.close()

    def _type(self, character: str) -> None:
        if self._custom:
            self._custom_value += character
            self._paint()
            return
        self._draft += character
        self._note = ""
        self._refresh(reset_index=True)

    def _backspace(self) -> None:
        if self._view_body:
            return
        if self._custom:
            if self._custom_value:
                self._custom_value = self._custom_value[:-1]
                self._paint()
            else:
                self.back()
            return
        if len(self._draft) <= 1:
            self.close()
            return
        self._draft = self._draft[:-1]
        if not self._draft.startswith("/"):
            self.close()
            return
        self._refresh(reset_index=True)

    def _move(self, delta: int) -> None:
        if self._view_body or self._custom or not self._matches:
            return
        self._index = (self._index + delta) % len(self._matches)
        self._missing = False
        self._paint()
        self._scroll_highlight()

    def _complete(self) -> None:
        if self._view_body or self._custom or not self._matches:
            return
        row = self._matches[self._index]
        if row.action == "other":
            self._enter_custom(row)
            return
        if row.action == "drill":
            self._drill(row)
            return
        if row.text:
            self._draft = row.text
            self._refresh(reset_index=False)

    def _activate(self) -> None:
        if self._view_body:
            return
        if self.choice_kind:
            if not self._matches:
                return
            row = self._matches[self._index]
            self.post_message(self.Ran(row.text, pick=self.choice_kind == "mention"))
            return
        if self._custom:
            value = self._custom_value.strip()
            if not value:
                return
            prefix = self._custom_prefix.strip()
            self.post_message(self.Ran(f"{prefix} {value}".strip()))
            return
        if not self._matches:
            parsed = self._draft.strip()
            if parsed and parsed != "/":
                self.set_note(f"Unknown command: {parsed}. Try /help")
            return
        row = self._matches[self._index]
        if row.action == "other":
            self._enter_custom(row)
            return
        if row.action == "drill":
            self._drill(row)
            return
        if row.action == "pick":
            self.post_message(self.Ran(row.text, pick=True))
            return
        if not row.text.strip():
            return
        self.post_message(self.Ran(row.text))

    def _enter_custom(self, row: SlashCompletion) -> None:
        self._custom = True
        self._custom_prefix = self._completed_prefix()
        self._custom_hint = row.description or "Type a value"
        self._custom_value = ""
        self._refresh(reset_index=False)

    def _drill(self, row: SlashCompletion) -> None:
        text = row.text
        if text and not text.endswith(" "):
            text += " "
        self._draft = text or self._draft
        self._custom = False
        self._note = ""
        self._refresh(reset_index=True)

    def _completed_prefix(self) -> str:
        text = self._draft
        if text.endswith((" ", "\t")):
            return text if text.endswith(" ") else text.rstrip() + " "
        stripped = text.rstrip()
        if " " not in stripped:
            return stripped + " "
        head, _rest = stripped.rsplit(" ", 1)
        return head + " "

    def _refresh(self, *, reset_index: bool) -> None:
        previous_name = None
        previous_index = self._index
        if not reset_index and self._matches:
            previous_name = self._matches[min(self._index, len(self._matches) - 1)].name
        if self.choice_kind:
            if not self._draft:
                self._matches = list(self._choice_rows)
            self._menu = SlashMenu(
                title=self._choice_title,
                question=self._choice_question,
                rows=list(self._matches),
            )
            self._paint()
            return
        if self._custom:
            base = search_slash(self._custom_prefix or self._draft, self._slash_ctx)
            self._menu = SlashMenu(
                title=base.title,
                question=self._custom_hint or "Type a value",
                live=base.live,
                custom=True,
            )
            self._matches = []
            self._index = 0
            self._missing = False
        else:
            menu = search_slash(self._draft, self._slash_ctx)
            if reset_index:
                self._index = 0
                self._missing = False
            else:
                self._index, self._missing = highlight_index(
                    menu.rows, previous_name, previous_index
                )
            self._menu = menu
            self._matches = menu.rows
        self._paint()
        self.post_message(self.LiveChanged(self._menu.live, visible=True))
        self._scroll_highlight()

    def _paint(self) -> None:
        if not self.is_mounted:
            return
        title = self.query_one("#selector-title", Static)
        draft = self.query_one("#selector-draft", Static)
        lines = self.query_one("#selector-lines", Static)
        body = self.query_one("#selector-body-text", Static)
        footer = self.query_one("#selector-footer", Static)
        if self._view_body:
            title.update(self._view_title)
            draft.update("")
            body.update(self._view_body)
            footer.update(self._note or "Esc close")
            return
        header = self._menu.title
        if self._menu.question:
            header = f"{header}\n{self._menu.question}" if header else self._menu.question
        title.update(header)
        if self._custom:
            draft.update(self._prompt_draft(f"{self._custom_prefix}{self._custom_value}"))
            draft.display = True
        elif self.choice_kind:
            draft.update(self._prompt_draft(self._draft) if self._draft else "")
            draft.display = bool(self._draft)
        else:
            draft.update(self._prompt_draft(self._draft))
            draft.display = True
        if self._preview:
            body.update(self._preview_renderable())
        rendered: str | Text
        if self.choice_kind == "permission":
            rendered = self._permission_choices()
        else:
            plain: list[str] = []
            for index, item in enumerate(self._matches):
                mark = "›" if index == self._index else " "
                plain.append(f"{mark} {item.label:<28} {item.description}")
            if not plain and not self._menu.footer_override and not self._custom:
                plain.append("  No matching option")
            rendered = "\n".join(plain)
        lines.update(rendered)
        row = None
        if self._matches and 0 <= self._index < len(self._matches):
            row = self._matches[self._index]
        menu = self._menu
        if self.choice_kind:
            menu = SlashMenu(
                title=self._menu.title,
                question=self._menu.question,
                rows=list(self._matches),
            )
        hint = menu_footer(menu, row, missing=self._missing)
        footer.update(self._note or hint)

    def _scroll_highlight(self) -> None:
        if not self.is_mounted or self._view_body:
            return
        options = self.query_one("#selector-options", VerticalScroll)
        # Each row is one line. Keep the highlight inside the visible window.
        options.scroll_to(y=max(self._index - 2, 0), animate=False)

    def _scroll_page(self, direction: int) -> None:
        if not self.is_mounted:
            return
        target = "#selector-body" if self._view_body or self._preview else "#selector-options"
        pane = self.query_one(target, VerticalScroll)
        if direction < 0:
            pane.scroll_page_up(animate=False)
        else:
            pane.scroll_page_down(animate=False)

    def _preview_renderable(self) -> Text:
        if self._preview_command:
            return highlight_shell_command(self._preview, include_prompt=False)
        return render_diff_preview(self._preview)

    def _permission_choices(self) -> Text:
        text = Text()
        if not self._matches:
            text.append("  No matching option")
            return text
        for index, item in enumerate(self._matches):
            if index:
                text.append("\n")
            mark = "›" if index == self._index else " "
            line = f"{mark} {item.label:<28} {item.description}"
            if index == self._index:
                color = "red" if item.name == "deny" else "cyan"
                text.append(line, style=Style(color=color, bold=True))
            else:
                text.append(line)
        return text
