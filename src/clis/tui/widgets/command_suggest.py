"""Suggest panel for command-mode built-in command search (above the composer)."""

from __future__ import annotations

from typing import List

from textual.widgets import Static

from clis.tui.commands import SlashCommand, search_commands


class CommandSuggest(Static):
    """Command list that opens when the draft starts with /."""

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

    def show_lines(self, lines: List[str]) -> None:
        self.update("\n".join(lines) if lines else "No commands")
        self.add_class("-visible")

    def show_query(self, query: str, selected: int = 0) -> List[SlashCommand]:
        matches = search_commands(query)
        if not matches:
            self.update(f"No commands matching {query!r}")
        else:
            chosen = selected if 0 <= selected < len(matches) else 0
            lines = []
            for i, cmd in enumerate(matches):
                mark = "›" if i == chosen else " "
                lines.append(f"{mark} /{cmd.name:<10} {cmd.description}")
            self.update("\n".join(lines))
        self.add_class("-visible")
        return matches

    def hide_panel(self) -> None:
        self.remove_class("-visible")
        self.update("")
