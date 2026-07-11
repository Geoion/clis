"""Shared adaptive CSS tokens for transparent / light-dark TUI."""

# Applied on ClisApp — keep Screen clear so the terminal background shows.
APP_CSS = """
Screen {
    layout: vertical;
    background: transparent;
    color: $foreground;
}
"""
