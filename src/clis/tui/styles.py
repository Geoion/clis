"""Shared adaptive CSS for transparent / light-dark TUI (applied on ClisApp)."""

# Hide Textual's drawn scrollbars (size 0). Mousewheel / keys still scroll;
# rely on the terminal chrome rather than an in-app scrollbar gutter.
APP_CSS = """
Screen {
    layout: vertical;
    /* Let the terminal background (and opacity) show through */
    background: transparent;
    color: $foreground;
    scrollbar-size: 0 0;
}

/* All scrollable regions: no scrollbar chrome */
* {
    scrollbar-size: 0 0;
}
"""
