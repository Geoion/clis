"""TUI widgets package."""

from clis.tui.widgets.command_suggest import CommandSuggest
from clis.tui.widgets.composer import Composer
from clis.tui.widgets.input_panel import InputPanel
from clis.tui.widgets.message_list import MessageList
from clis.tui.widgets.prompt_tags import PromptTags, collect_context_tags
from clis.tui.widgets.shell_card import ShellCard
from clis.tui.widgets.slash_selector import SlashSelector
from clis.tui.widgets.status_bar import StatusBar

__all__ = [
    "CommandSuggest",
    "Composer",
    "InputPanel",
    "MessageList",
    "PromptTags",
    "ShellCard",
    "SlashSelector",
    "StatusBar",
    "collect_context_tags",
]
