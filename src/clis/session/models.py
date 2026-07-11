"""Session data models for multi-turn conversations."""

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

    def recent_context(self, max_messages: int = 20, max_chars: int = 12000) -> str:
        """
        Build a compact transcript string for injecting into the next turn.

        Args:
            max_messages: Max messages from the end of the transcript
            max_chars: Soft character budget for the context block

        Returns:
            Formatted conversation history, or empty string if none
        """
        if not self.messages:
            return ""

        selected = self.messages[-max_messages:]
        lines: List[str] = []
        for msg in selected:
            label = msg.role.upper()
            text = msg.content.strip()
            if msg.role == "tool":
                tool_name = msg.meta.get("tool", "tool")
                text = f"[{tool_name}] {text}"
            lines.append(f"{label}: {text}")

        block = "\n".join(lines)
        if len(block) > max_chars:
            block = block[-max_chars:]
            # Avoid starting mid-line
            nl = block.find("\n")
            if nl != -1:
                block = block[nl + 1 :]
        return block
