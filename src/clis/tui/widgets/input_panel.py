"""Bottom input panel: context tags + command suggest + composer."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Vertical

from clis.tui.widgets.command_suggest import CommandSuggest
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.prompt_tags import PromptTags


class InputPanel(Vertical):
    """Docked bottom stack: tags → command suggest → editor."""

    DEFAULT_CSS = """
    InputPanel {
        dock: bottom;
        height: auto;
        background: transparent;
    }
    """

    def compose(self) -> ComposeResult:
        yield PromptTags(id="prompt-tags")
        yield CommandSuggest(id="command-suggest")
        yield Composer(id="composer")
