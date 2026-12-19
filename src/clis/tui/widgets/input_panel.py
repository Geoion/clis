"""Bottom input panel: context tags, slash selector, and composer."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical

from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import PromptTags
from clis.tui.widgets.slash_selector import SlashSelector


class InputPanel(Vertical):
    """Docked bottom stack: tags, then the selector or the editor."""

    DEFAULT_CSS = """
    InputPanel {
        dock: bottom;
        height: auto;
        background: transparent;
    }
    """

    def compose(self) -> ComposeResult:
        yield PromptTags(id="prompt-tags")
        yield SlashSelector(id="slash-selector")
        yield Composer(id="composer")

    def show_selector(self) -> None:
        self.query_one("#composer", Composer).display = False
        self.query_one("#slash-selector", SlashSelector).display = True

    def show_composer(self) -> None:
        selector = self.query_one("#slash-selector", SlashSelector)
        selector.display = False
        composer = self.query_one("#composer", Composer)
        composer.display = True
