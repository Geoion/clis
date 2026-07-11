"""Suggest panel for command-mode built-in command search."""

from __future__ import annotations

from typing import List

from textual.widgets import Static

from clis.tui.commands import SlashCommand, search_commands


class CommandSuggest(Static):
    """Shows filtered built-in commands while in command mode."""

    DEFAULT_CSS = """
    CommandSuggest {
        height: auto;
        max-height: 8;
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
    """

    def show_query(self, query: str) -> List[SlashCommand]:
        matches = search_commands(query)
        if not matches:
            self.update(f"No commands matching {query!r}")
        else:
            lines = []
            for i, cmd in enumerate(matches):
                mark = "›" if i == 0 else " "
                lines.append(f"{mark} /{cmd.name:<10} {cmd.description}")
            self.update("\n".join(lines))
        self.add_class("-visible")
        return matches

    def hide_panel(self) -> None:
        self.remove_class("-visible")
        self.update("")
