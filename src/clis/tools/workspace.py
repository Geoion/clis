"""Per-turn workspace binding for tool paths, artifacts, and cancel."""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Callable, Optional

_ARTIFACT_ID = re.compile(r"^[0-9a-f]{12}$")
_lock = threading.Lock()
_cwd: Optional[str] = None
_artifact_dir: Optional[Path] = None
_cancelled: Optional[Callable[[], bool]] = None


def bind_workspace(
    cwd: str,
    *,
    artifact_dir: Optional[Path] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> None:
    """Bind the current turn to a session directory."""
    global _cwd, _artifact_dir, _cancelled
    with _lock:
        _cwd = cwd or os.getcwd()
        _artifact_dir = artifact_dir
        _cancelled = cancelled


def clear_workspace() -> None:
    """Drop the current turn binding."""
    global _cwd, _artifact_dir, _cancelled
    with _lock:
        _cwd = None
        _artifact_dir = None
        _cancelled = None


def workspace_cwd() -> str:
    """Session cwd when a turn is bound, otherwise the process cwd."""
    return _cwd or os.getcwd()


def turn_cancelled() -> bool:
    """True when the current turn asked tools to stop."""
    checker = _cancelled
    if checker is None:
        return False
    try:
        return bool(checker())
    except Exception:
        return False


def artifact_directory() -> Optional[Path]:
    return _artifact_dir


def resolve_path(path: str) -> Path:
    """Resolve ``path`` against the session cwd. Absolute paths stay absolute."""
    raw = Path(path).expanduser()
    if raw.is_absolute():
        return raw
    return (Path(workspace_cwd()) / raw).resolve()


def artifact_id_from_path(path: str) -> Optional[str]:
    """Return the artifact id when ``path`` is ``artifact:<12 hex>``."""
    text = (path or "").strip()
    if not text.startswith("artifact:"):
        return None
    artifact_id = text.split(":", 1)[1].strip()
    if not _ARTIFACT_ID.fullmatch(artifact_id):
        return ""
    return artifact_id


def read_artifact(artifact_id: str) -> str:
    """Read one spilled tool result. Empty when the file is missing."""
    directory = artifact_directory()
    if directory is None or not _ARTIFACT_ID.fullmatch(artifact_id):
        return ""
    target = directory / f"{artifact_id}.txt"
    if not target.is_file():
        return ""
    return target.read_text(encoding="utf-8")
