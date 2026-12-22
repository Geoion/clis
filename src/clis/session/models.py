"""
Session data models for multi-turn conversations.

Persisted by SessionStore under ``~/.clis/sessions/<id>.json``.
``permission_mode`` is ``default``, ``accept_edits``, ``bypass``, or ``plan``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

MessageRole = Literal["user", "assistant", "tool", "system"]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return uuid4().hex[:12]


class Message(BaseModel):
    """A single message in a session transcript."""

    id: str = Field(default_factory=_new_id)
    parent_id: Optional[str] = None
    role: MessageRole
    content: str
    timestamp: str = Field(default_factory=_utc_now)
    meta: Dict[str, Any] = Field(default_factory=dict)


class TaskState(BaseModel):
    """Short session memory that survives compaction and resume."""

    goal: str = ""
    constraints: List[str] = Field(default_factory=list)
    files_read: List[str] = Field(default_factory=list)
    files_written: List[str] = Field(default_factory=list)
    facts: List[Dict[str, Any]] = Field(default_factory=list)
    status: str = "active"
    updated_at: str = Field(default_factory=_utc_now)
    inject_state: bool = False
    compacted: bool = False
    wrote_todos: bool = False
    marks: List[Dict[str, Any]] = Field(default_factory=list)


class WorkingMemorySnapshot(BaseModel):
    """Working-memory fields restored after a session resume."""

    files_read: List[str] = Field(default_factory=list)
    files_written: List[str] = Field(default_factory=list)
    known_facts: List[str] = Field(default_factory=list)


class Session(BaseModel):
    """Persisted conversation session.

    ``entries`` is the full tree. ``messages`` is the path from the root to
    ``leaf_id``, which is the branch the model and the transcript use.
    """

    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    cwd: str = ""
    created_at: str = Field(default_factory=_utc_now)
    updated_at: str = Field(default_factory=_utc_now)
    messages: List[Message] = Field(default_factory=list)
    entries: List[Message] = Field(default_factory=list)
    leaf_id: Optional[str] = None
    permission_mode: str = "default"
    todos: List[Dict[str, Any]] = Field(default_factory=list)
    title: Optional[str] = None
    task_state: TaskState = Field(default_factory=TaskState)
    working_memory: WorkingMemorySnapshot = Field(default_factory=WorkingMemorySnapshot)

    @model_validator(mode="after")
    def _migrate_tree(self) -> "Session":
        """Turn a flat message list into one chain. Rebuild the active path."""
        if not self.entries and self.messages:
            parent: Optional[str] = None
            chained: List[Message] = []
            for message in self.messages:
                if not message.id:
                    message.id = _new_id()
                message.parent_id = parent
                chained.append(message)
                parent = message.id
            self.entries = chained
            self.leaf_id = parent
        elif self.entries:
            self.messages = self.active_path()
        return self

    def touch(self) -> None:
        """Update the last-modified timestamp."""
        self.updated_at = _utc_now()

    def entry(self, message_id: str) -> Optional[Message]:
        """Return one stored message, or None."""
        for message in self.entries:
            if message.id == message_id:
                return message
        return None

    def active_path(self) -> List[Message]:
        """Messages from the root to the current leaf."""
        if not self.leaf_id:
            return []
        by_id = {message.id: message for message in self.entries}
        path: List[Message] = []
        current = self.leaf_id
        seen = set()
        while current and current not in seen:
            seen.add(current)
            message = by_id.get(current)
            if message is None:
                break
            path.append(message)
            current = message.parent_id
        path.reverse()
        return path

    def _sync_path(self) -> None:
        self.messages = self.active_path()

    def add_message(
        self,
        role: MessageRole,
        content: str,
        meta: Optional[Dict[str, Any]] = None,
    ) -> Message:
        """Append a message under the current leaf and touch the session."""
        msg = Message(
            role=role,
            content=content,
            meta=meta or {},
            parent_id=self.leaf_id,
        )
        self.entries.append(msg)
        self.leaf_id = msg.id
        self._sync_path()
        if self.title is None and role == "user" and content.strip():
            self.title = content.strip()[:80]
        self.touch()
        return msg

    def move_leaf(self, message_id: Optional[str]) -> None:
        """Make ``message_id`` the current leaf. None returns to an empty path."""
        if message_id is not None and self.entry(message_id) is None:
            raise KeyError(message_id)
        self.leaf_id = message_id
        self._sync_path()
        self.touch()

    def rewind_before(self, message_id: str) -> Message:
        """Move the leaf to the parent of ``message_id`` and return that message."""
        message = self.entry(message_id)
        if message is None:
            raise KeyError(message_id)
        self.move_leaf(message.parent_id)
        return message

    def adopt_active_path(self) -> None:
        """Rewrite the current branch from ``messages`` after in-place compaction.

        Side branches stay in the tree. A branch whose parent was compacted
        away is attached to the new leaf.
        """
        new_messages = list(self.messages)
        old_ids = {message.id for message in self.active_path()}
        kept = [message for message in self.entries if message.id not in old_ids]
        parent: Optional[str] = None
        chained: List[Message] = []
        for message in new_messages:
            if not message.id:
                message.id = _new_id()
            message.parent_id = parent
            chained.append(message)
            parent = message.id
        kept_ids = {message.id for message in kept}
        chained_ids = {message.id for message in chained}
        for message in kept:
            if (
                message.parent_id
                and message.parent_id not in kept_ids
                and message.parent_id not in chained_ids
            ):
                message.parent_id = parent
        self.entries = chained + kept
        self.leaf_id = parent
        self._sync_path()

    def tree_rows(self) -> List[tuple]:
        """Depth-first rows: ``(depth, message, on_active_path)``."""
        children: Dict[Optional[str], List[Message]] = {}
        for message in self.entries:
            children.setdefault(message.parent_id, []).append(message)
        active = {message.id for message in self.active_path()}
        rows: List[tuple] = []

        def walk(parent: Optional[str], depth: int) -> None:
            for message in children.get(parent, []):
                rows.append((depth, message, message.id in active))
                walk(message.id, depth + 1)

        walk(None, 0)
        return rows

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

        return render_transcript(self.messages, max_messages=max_messages, max_chars=max_chars)
