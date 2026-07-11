"""Launch helpers for the CLIS TUI."""

from __future__ import annotations

from typing import Optional

from clis.config import ConfigManager
from clis.session.models import Session
from clis.tui.app import ClisApp
from clis.tui.terminal import require_tty_or_exit


def launch_tui(
    session: Optional[Session] = None,
    config_manager: Optional[ConfigManager] = None,
) -> None:
    """
    Start the Textual TUI (blocking until exit).

    Args:
        session: Optional existing session to resume
        config_manager: Optional config manager
    """
    require_tty_or_exit(print_mode=False)
    app = ClisApp(session=session, config_manager=config_manager)
    app.run()
