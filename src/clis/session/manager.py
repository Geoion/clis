"""
High-level session create / resume helpers.

``continue_latest()`` powers ``clis --continue``.
"""

from __future__ import annotations

import os
from typing import Optional

from clis.session.models import Session
from clis.session.store import SessionStore


class SessionManager:
    """Create, load, and resume conversation sessions."""

    def __init__(self, store: Optional[SessionStore] = None):
        self.store = store or SessionStore()

    def create(self, cwd: Optional[str] = None) -> Session:
        """Create and persist a new empty session."""
        session = Session(cwd=cwd or os.getcwd())
        self.store.save(session)
        return session

    def load(self, session_id: str) -> Optional[Session]:
        """Load an existing session by id."""
        return self.store.load(session_id)

    def resume(self, session_id: str) -> Session:
        """
        Load a session or raise if missing.

        Raises:
            FileNotFoundError: when session id does not exist
        """
        session = self.store.load(session_id)
        if session is None:
            raise FileNotFoundError(f"Session not found: {session_id}")
        return session

    def continue_latest(self) -> Session:
        """
        Resume the most recent session, or create a new one.

        Returns:
            Existing latest session or a freshly created one
        """
        latest = self.store.latest()
        if latest is not None:
            return latest
        return self.create()

    def save(self, session: Session) -> None:
        """Persist session state."""
        self.store.save(session)

    def list_sessions(self):
        """List sessions newest-first."""
        return self.store.list_sessions()
