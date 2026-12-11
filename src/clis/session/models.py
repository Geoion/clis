"""
Session data models for multi-turn conversations.

Persisted by SessionStore under ``~/.clis/sessions/<id>.json``.
``permission_mode`` is reserved for Phase C (default / accept_edits / …).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


MessageRole = Literal["user", "assistant", "tool", "system"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Message(BaseModel):
    """A single message in a session transcript."""

    role: MessageRole
    content: str
    timestamp: str = Field(default_factory=_utc_now)
    meta: Dict[str, Any] = Field(default_factory=dict)


class Session(BaseModel):
    """Persisted conversation session."""

    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    cwd: str = ""
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    messages: List[Message] = Field(default_factory=list)
    permission_mode: str = "default"
    title: Optional[str] = None

    def touch(self) -> None:
        """Update the last-modified timestamp."""
        self.updated_at = _utc_now()

    def add_message(
        self,
        role: MessageRole,
        content: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Message:
        """Append a message and touch the session."""
        msg = Message(role=role, content=content, meta=meta or {})
        self.messages.append(msg)
        if self.title is None and role == "user" and content.strip():
            self.title = content.strip()[:80]
        self.touch()
        return msg

    def recent_context(
        self,
        max_messages: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> str:
        """
        Build a transcript for the next turn.

        User messages are kept in full. Long tool and assistant bodies are
        shortened. ``max_messages`` and ``max_chars`` drop older non-user
        lines only.
        """
        if not self.messages:
            return ""
        from clis.session.transcript import render_transcript

        return render_transcript(
            self.messages, max_messages=max_messages, max_chars=max_chars
        )
