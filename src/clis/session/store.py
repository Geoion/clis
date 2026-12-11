"""Filesystem persistence for sessions under ``~/.clis/sessions/``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from clis.session.models import Session
from clis.utils.platform import get_clis_dir


def get_sessions_dir() -> Path:
    """Return ~/.clis/sessions, creating it if needed."""
    path = get_clis_dir() / "sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


class SessionStore:
    """Read/write session JSON files."""

    def __init__(self, base_dir: Optional[Path] = None):
        self.base_dir = base_dir or get_sessions_dir()
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, session_id: str) -> Path:
        safe_id = "".join(c for c in session_id if c.isalnum() or c in "-_")
        if not safe_id:
            raise ValueError(f"Invalid session id: {session_id!r}")
        return self.base_dir / f"{safe_id}.json"

    def save(self, session: Session) -> Path:
        """Persist a session to disk."""
        session.touch()
        path = self._path(session.id)
        path.write_text(session.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load(self, session_id: str) -> Optional[Session]:
        """Load a session by id, or None if missing."""
        path = self._path(session_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return Session.model_validate(data)

    def list_sessions(self) -> List[Session]:
        """List all sessions, newest updated first."""
        sessions: List[Session] = []
        for path in self.base_dir.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                sessions.append(Session.model_validate(data))
            except Exception:
                continue
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def delete(self, session_id: str) -> bool:
        """Delete a session file. Returns True if removed."""
        path = self._path(session_id)
        if path.exists():
            path.unlink()
            return True
        return False

    def latest(self) -> Optional[Session]:
        """Return the most recently updated session, if any."""
        sessions = self.list_sessions()
        return sessions[0] if sessions else None
