"""Suggest panel for the slash command palette (above the composer)."""

from __future__ import annotations

from typing import List

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Static

from clis.tui.commands import SlashCommand, search_commands


class CommandSuggest(Vertical):
    """Command list that opens when the draft starts with /."""

    DEFAULT_CSS = """
    CommandSuggest {
        height: auto;
        max-height: 12;
        margin: 0 1;
        padding: 0 1;
        background: transparent;
        color: $text-muted;
        border: round $secondary 50%;
        display: none;
    }
    CommandSuggest.-visible {
        display: block;
        background: $surface 35%;
    }
    CommandSuggest #suggest-title {
        height: auto;
        color: $text;
    }
    CommandSuggest #suggest-options {
        height: auto;
        max-height: 8;
        overflow-y: auto;
    }
    CommandSuggest #suggest-footer {
        height: auto;
        color: $text-muted;
    }
    """

    def compose(self) -> ComposeResult:
        yield Static("", id="suggest-title")
        yield Static("", id="suggest-options")
        yield Static("", id="suggest-footer")

    def show_panel(
        self,
        title: str,
        question: str,
        option_lines: List[str],
        footer: str,
    ) -> None:
        """Show the path, the options, and the key hint for this level."""
        header = title if not question else f"{title}\n{question}"
        self.query_one("#suggest-title", Static).update(header)
        self.query_one("#suggest-options", Static).update(
            "\n".join(option_lines) if option_lines else ""
        )
        self.query_one("#suggest-footer", Static).update(footer)
        self.add_class("-visible")

    def show_lines(self, lines: List[str]) -> None:
        self.show_panel("", "", lines, "")

    def show_query(self, query: str, selected: int = 0) -> List[SlashCommand]:
        matches = search_commands(query)
        if not matches:
            self.show_panel("Commands", "", [f"No commands matching {query!r}"], "Esc back")
        else:
            chosen = selected if 0 <= selected < len(matches) else 0
            lines = []
            for index, cmd in enumerate(matches):
                mark = "›" if index == chosen else " "
                lines.append(f"{mark} /{cmd.name:<10} {cmd.description}")
            self.show_panel(
                "Commands",
                "Filter commands",
                lines,
                "↑↓ move · Enter apply · Esc back",
            )
        return matches

    def hide_panel(self) -> None:
        self.remove_class("-visible")
        self.query_one("#suggest-title", Static).update("")
        self.query_one("#suggest-options", Static).update("")
        self.query_one("#suggest-footer", Static).update("")
