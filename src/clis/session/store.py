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

    def _index_path(self) -> Path:
        return self.base_dir / "index.json"

    def _read_index(self) -> dict:
        path = self._index_path()
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_index_entry(self, session: Session) -> None:
        index = self._read_index()
        open_todos = sum(1 for item in session.todos or [] if item.get("status") != "done")
        index[session.id] = {
            "id": session.id,
            "cwd": session.cwd,
            "title": session.title or "",
            "updated_at": session.updated_at,
            "open_todos": open_todos,
        }
        self._index_path().write_text(
            json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    def list_index(self) -> List[dict]:
        """Return session index rows, newest first. Rebuild from files if needed."""
        index = self._read_index()
        if not index:
            for session in self._load_all_sessions():
                self._write_index_entry(session)
            index = self._read_index()
        rows = list(index.values())
        rows.sort(key=lambda item: str(item.get("updated_at") or ""), reverse=True)
        return rows

    def save(self, session: Session) -> Path:
        """Persist a session to disk."""
        session.touch()
        path = self._path(session.id)
        path.write_text(session.model_dump_json(indent=2), encoding="utf-8")
        self._write_index_entry(session)
        return path

    def load(self, session_id: str) -> Optional[Session]:
        """Load a session by id, or None if missing."""
        path = self._path(session_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return Session.model_validate(data)

    def _load_all_sessions(self) -> List[Session]:
        sessions: List[Session] = []
        for path in self.base_dir.glob("*.json"):
            if path.name == "index.json":
                continue
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                sessions.append(Session.model_validate(data))
            except Exception:
                continue
        sessions.sort(key=lambda s: s.updated_at, reverse=True)
        return sessions

    def list_sessions(self) -> List[Session]:
        """List all sessions, newest updated first."""
        return self._load_all_sessions()

    def delete(self, session_id: str) -> bool:
        """Delete a session file. Returns True if removed."""
        path = self._path(session_id)
        if path.exists():
            path.unlink()
            index = self._read_index()
            if session_id in index:
                del index[session_id]
                self._index_path().write_text(
                    json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8"
                )
            return True
        return False

    def latest(self) -> Optional[Session]:
        """Return the most recently updated session, if any."""
        rows = self.list_index()
        if rows:
            loaded = self.load(str(rows[0].get("id") or ""))
            if loaded is not None:
                return loaded
        sessions = self.list_sessions()
        return sessions[0] if sessions else None
