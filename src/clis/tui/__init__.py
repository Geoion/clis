"""Launch helpers for the CLIS TUI."""

from __future__ import annotations

from typing import Optional

from clis.config import ConfigManager
from clis.session.models import Session


def launch_tui(
    session: Optional[Session] = None,
    config_manager: Optional[ConfigManager] = None,
) -> None:
    """
    Start the Textual TUI (blocking until exit).

    Textual is imported here, after the caller has checked configuration.

    Args:
        session: Optional existing session to resume
        config_manager: Optional config manager
    """
    from clis.utils.timing import mark

    mark("tui_import_start")
    from clis.tui.app import ClisApp
    from clis.tui.terminal import require_tty_or_exit

    mark("textual_imported")
    require_tty_or_exit(print_mode=False)
    app = ClisApp(session=session, config_manager=config_manager)
    app.run()
