"""Parse and format context sizes the way the runtime CLIs accept them.

``256k`` is 256 * 1024 tokens (262144), matching a binary context window.
"""

from __future__ import annotations

_K_STEPS = (32, 64, 128, 256, 512)


def parse_context_size(text: str) -> int:
    """Parse ``256k``, ``256K``, or a raw token count."""
    raw = text.strip().lower().replace(",", "").replace("_", "")
    if not raw:
        raise ValueError("Context size is empty")
    if raw.endswith("k"):
        number = float(raw[:-1])
        if number <= 0:
            raise ValueError(f"Invalid context size: {text}")
        return int(number * 1024)
    if not raw.isdigit():
        raise ValueError(f"Invalid context size: {text}")
    value = int(raw)
    if value <= 0:
        raise ValueError(f"Invalid context size: {text}")
    return value


def format_context_size(tokens: int) -> str:
    """Render a token count as ``256k`` when it is one of the CLI steps."""
    if tokens <= 0:
        raise ValueError(f"Invalid context size: {tokens}")
    if tokens % 1024 == 0:
        k = tokens // 1024
        if k in _K_STEPS:
            return f"{k}k"
    return str(tokens)
