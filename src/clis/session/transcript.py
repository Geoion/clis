"""Render a session transcript without cutting user messages off the front."""

from __future__ import annotations

from typing import List, Optional, Sequence

from clis.session.models import Message


def head_tail(text: str, head_lines: int = 40, tail_lines: int = 15, max_chars: int = 2000) -> str:
    """Keep the start, the error lines, and the end of a long block."""
    from clis.native import head_tail as native_head_tail

    native = native_head_tail(text, head_lines, tail_lines, max_chars)
    if native is not None:
        return native
    return _head_tail_python(text, head_lines, tail_lines, max_chars)


def _head_tail_python(
    text: str, head_lines: int = 40, tail_lines: int = 15, max_chars: int = 2000
) -> str:
    """Python fallback for :func:`head_tail`."""
    if len(text) <= max_chars:
        return text
    lines = text.splitlines()
    error_lines = [
        line
        for line in lines
        if any(token in line.lower() for token in ("error", "traceback", "exception", "failed"))
    ][:8]
    parts: List[str] = lines[:head_lines]
    if error_lines:
        parts.append("...")
        parts.extend(error_lines)
    if len(lines) > head_lines + tail_lines:
        parts.append("...")
        parts.extend(lines[-tail_lines:])
    rendered = "\n".join(parts)
    if len(rendered) > max_chars:
        return rendered[:max_chars] + "\n…"
    return rendered


def render_transcript(
    messages: Sequence[Message],
    max_messages: Optional[int] = None,
    max_chars: Optional[int] = None,
) -> str:
    """Format messages for a prompt.

    User messages are kept even when a count or character budget would
    otherwise drop the front of the transcript. Tool and assistant bodies
    are shortened in place.
    """
    selected = list(messages)
    if max_messages is not None and len(selected) > max_messages:
        tail = selected[-max_messages:]
        kept = {id(message) for message in tail}
        earlier_users = [
            message
            for message in selected
            if message.role == "user" and id(message) not in kept
        ]
        selected = earlier_users + tail

    rows: List[tuple] = []
    for message in selected:
        text = message.content.strip()
        if message.role == "tool":
            tool_name = message.meta.get("tool", "tool") if message.meta else "tool"
            text = f"[{tool_name}] {text}"
        if message.role != "user":
            text = head_tail(text)
        rows.append((message.role, f"{message.role.upper()}: {text}"))

    if max_chars is not None and max_chars > 0:
        while rows and sum(len(line) + 1 for _, line in rows) > max_chars:
            drop_at = next((index for index, (role, _) in enumerate(rows) if role != "user"), None)
            if drop_at is None:
                break
            rows.pop(drop_at)

    return "\n".join(line for _, line in rows)
