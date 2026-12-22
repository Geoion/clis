"""Copy text to the system clipboard from the TUI."""

from __future__ import annotations

import subprocess
import sys


def copy_text(text: str, app: object | None = None) -> bool:
    """Put ``text`` on the clipboard. Returns True when a copy was attempted."""
    if not text:
        return False
    copied = False
    if sys.platform == "darwin":
        try:
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=False)
            copied = True
        except OSError:
            copied = False
    copier = getattr(app, "copy_to_clipboard", None)
    if callable(copier):
        try:
            copier(text)
            copied = True
        except Exception:
            pass
    return copied
