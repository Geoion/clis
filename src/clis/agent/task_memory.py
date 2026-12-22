"""Live session task memory for long local-model tasks.

The session JSON holds the structured state. A short markdown note is kept
beside it for people and for ``clis memory``. Prompt text stays small so a
local window is not filled with empty template sections.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from clis.session.models import Session, TaskState
from clis.utils.platform import get_clis_dir

logger = logging.getLogger(__name__)

TASK_STATE_CHARS = 1200
CONSTRAINT_LIMIT = 8
CONSTRAINT_CHARS = 800
PROJECT_MEMORY_CHARS = 1200
CROSS_SESSION_CHARS = 600
CROSS_SESSION_LIMIT = 2
INDEX_NAME = "index.json"

_CONTINUE_MARKERS = (
    "continue",
    "keep going",
    "pick up",
    "previous task",
    "last task",
    "earlier task",
    "继续",
    "接着",
    "上次",
    "刚才",
    "之前的",
)
_TEST_COMMAND = re.compile(
    r"\b(pytest|unittest|cargo test|go test|npm test|pnpm test|yarn test)\b",
    re.IGNORECASE,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def task_memory_dir() -> Path:
    """Return ~/.clis/task_memory, creating the live folders."""
    root = get_clis_dir() / "task_memory"
    for name in ("active", "completed", "archived"):
        (root / "tasks" / name).mkdir(parents=True, exist_ok=True)
    return root


def _index_path() -> Path:
    return task_memory_dir() / INDEX_NAME


def _note_path(session_id: str, status: str = "active") -> Path:
    folder = status if status in ("active", "completed", "archived") else "active"
    safe = "".join(char for char in session_id if char.isalnum() or char in "-_")
    return task_memory_dir() / "tasks" / folder / f"task_{safe}.md"


def find_note(session_id: str) -> Optional[Path]:
    """Return the markdown note for ``session_id`` in any lifecycle folder."""
    safe = "".join(char for char in session_id if char.isalnum() or char in "-_")
    root = task_memory_dir() / "tasks"
    for folder in ("active", "completed"):
        path = root / folder / f"task_{safe}.md"
        if path.is_file():
            return path
    archived = root / "archived"
    if archived.is_dir():
        matches = list(archived.glob(f"*/task_{safe}.md"))
        if matches:
            return matches[0]
    return None


def _unique(items: Iterable[str], limit: int) -> List[str]:
    seen = []
    for item in items:
        text = str(item).strip()
        if text and text not in seen:
            seen.append(text)
    return seen[-limit:]


def _clip(text: str, limit: int) -> str:
    cleaned = (text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip()


def mark(session: Session, kind: str, **detail: Any) -> None:
    """Record a local-model observation. Marks never stop the turn."""
    entry = {"kind": kind, "at": _utc_now()}
    entry.update(detail)
    session.task_state.marks.append(entry)
    session.task_state.marks = session.task_state.marks[-40:]
    logger.info("memory mark %s %s", kind, detail)


def ensure_state(session: Session, query: str = "") -> TaskState:
    """Create or migrate task state for this session."""
    state = session.task_state
    if not state.goal:
        migrated = _migrate_note(session.id)
        if migrated.get("goal"):
            state.goal = migrated["goal"]
            if migrated.get("constraints"):
                state.constraints = list(migrated["constraints"])
        elif query.strip():
            state.goal = query.strip()
        elif session.title:
            state.goal = session.title
    if query.strip() and not state.goal:
        state.goal = query.strip()
    state.updated_at = _utc_now()
    return state


def _is_constraint(text: str) -> bool:
    """Keep later instructions. Follow-up questions are not stored as constraints."""
    stripped = text.strip()
    if stripped.endswith("?") or stripped.endswith("？"):
        return False
    lowered = stripped.lower()
    starters = (
        "what ",
        "which ",
        "who ",
        "where ",
        "when ",
        "why ",
        "how ",
        "resume",
        "continue",
    )
    return not lowered.startswith(starters)


def note_user_turn(session: Session, query: str) -> None:
    """Keep the first request as the goal and later user text as constraints."""
    text = (query or "").strip()
    if not text:
        return
    last_mark = session.task_state.marks[-1] if session.task_state.marks else {}
    if last_mark.get("kind") == "cross_session_inject":
        lowered = text.lower()
        if any(token in lowered for token in ("wrong", "not that", "不对", "不是这个", "搞错")):
            mark(session, "cross_session_corrected", query=_clip(text, 120))
    state = ensure_state(session, text)
    if not state.goal:
        state.goal = text
    elif text != state.goal and text not in state.constraints and _is_constraint(text):
        state.constraints.append(text)
        state.constraints = state.constraints[-CONSTRAINT_LIMIT:]
        joined = "\n".join(state.constraints)
        if len(joined) > CONSTRAINT_CHARS:
            kept: List[str] = []
            used = 0
            for item in reversed(state.constraints):
                if used + len(item) > CONSTRAINT_CHARS and kept:
                    break
                kept.append(item)
                used += len(item) + 1
            state.constraints = list(reversed(kept))
    state.updated_at = _utc_now()
    persist_session_memory(session)


def note_todos(session: Session, items: Sequence[Dict[str, Any]]) -> None:
    """Replace the todo list and mark that the model wrote todos this session."""
    session.todos = [dict(item) for item in items]
    session.task_state.wrote_todos = True
    session.task_state.updated_at = _utc_now()
    persist_session_memory(session)


def note_tool(
    session: Session,
    name: str,
    arguments: Dict[str, Any],
    *,
    success: bool,
    output: str = "",
) -> None:
    """Update files and facts from one tool result."""
    state = ensure_state(session)
    path = str(arguments.get("path") or arguments.get("file") or "")
    if name == "read_file" and path:
        state.files_read = _unique([*state.files_read, path], 24)
    if (
        success
        and name in ("write_file", "edit_file", "search_replace", "insert_code", "delete_lines")
        and path
    ):
        state.files_written = _unique([*state.files_written, path], 24)
        _add_fact(state, f"File {path} modified", source="tool")
    if name == "execute_command":
        command = str(arguments.get("command") or "")
        if success and _TEST_COMMAND.search(command):
            _add_fact(state, f"Command succeeded: {_clip(command, 120)}", source="tool")
        elif (not success) and _TEST_COMMAND.search(command):
            mark(session, "failed_check_not_stored", command=_clip(command, 120))
    if name == "todo_write" and success:
        session.task_state.wrote_todos = True
    state.updated_at = _utc_now()
    persist_session_memory(session)


def _add_fact(state: TaskState, text: str, *, source: str) -> None:
    cleaned = text.strip()
    if not cleaned:
        return
    for item in state.facts:
        if item.get("text") == cleaned:
            item["source"] = source
            return
    state.facts.append({"text": cleaned, "source": source})
    state.facts = state.facts[-12:]


def note_model_claim(session: Session, text: str) -> None:
    """Mark a completion claim that did not come from a tool result."""
    lowered = (text or "").lower()
    if not any(token in lowered for token in ("done", "fixed", "passed", "完成", "已修复")):
        return
    tool_facts = [item for item in session.task_state.facts if item.get("source") == "tool"]
    if tool_facts:
        return
    mark(session, "model_claim_without_tool", text=_clip(text, 160), source="model")


def render_task_state(session: Session, limit: int = TASK_STATE_CHARS) -> str:
    """Return the short prompt block for this session."""
    state = ensure_state(session)
    lines = ["Session state:"]
    if state.goal:
        lines.append(f"Goal: {state.goal}")
    if state.constraints:
        lines.append("Constraints:")
        for item in state.constraints:
            lines.append(f"- {item}")
    todos = list(session.todos or [])
    if todos:
        lines.append("Todos:")
        for item in todos:
            status = str(item.get("status") or "pending")
            box = "x" if status == "done" else " "
            lines.append(f"- [{box}] {item.get('content') or ''} ({status})")
    if state.files_written:
        lines.append("Files written: " + ", ".join(state.files_written[-12:]))
    facts = [str(item.get("text") or "") for item in state.facts if item.get("text")]
    if facts:
        lines.append("Facts: " + "; ".join(facts[-8:]))
    text = "\n".join(lines).strip()
    return _clip(text, limit)


def observe_state(session: Session, *, when: str, window: int = 0, packed: int = 0) -> None:
    """Mark capability observations without changing control flow."""
    state = session.task_state
    if not session.todos:
        mark(session, "todos_empty", when=when)
    sources = {str(item.get("source") or "") for item in state.facts}
    if "model" in sources and "tool" not in sources:
        mark(session, "facts_model_only", when=when)
    if window or packed:
        mark(
            session,
            "prompt_stack",
            when=when,
            window=window,
            packed=packed,
            state_chars=len(render_task_state(session)),
        )


def render_note(session: Session) -> str:
    """Human-readable markdown for the live task note."""
    state = ensure_state(session)
    lines = [
        f"# Task: {state.goal or session.title or session.id}",
        "",
        f"Session: {session.id}",
        f"Status: {state.status}",
        f"Updated: {state.updated_at}",
        "",
        "## Goal",
        "",
        state.goal or "(none)",
        "",
    ]
    if state.constraints:
        lines.extend(["## Constraints", ""])
        lines.extend(f"- {item}" for item in state.constraints)
        lines.append("")
    lines.extend(["## Todos", ""])
    if session.todos:
        for item in session.todos:
            status = str(item.get("status") or "pending")
            box = "x" if status == "done" else " "
            lines.append(f"- [{box}] {item.get('content') or ''} ({status})")
    else:
        lines.append("(none)")
    lines.append("")
    if state.files_written:
        lines.extend(["## Files written", ""])
        lines.extend(f"- {path}" for path in state.files_written)
        lines.append("")
    if state.facts:
        lines.extend(["## Facts", ""])
        for item in state.facts:
            source = item.get("source") or "tool"
            lines.append(f"- {item.get('text')} ({source})")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def persist_session_memory(session: Session) -> Path:
    """Write the markdown note and refresh the live index."""
    state = ensure_state(session)
    current = find_note(session.id)
    path = _note_path(session.id, state.status if state.status != "archived" else "completed")
    if current is not None and current != path:
        try:
            current.unlink()
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_note(session), encoding="utf-8")
    _write_index_entry(session)
    return path


def complete_session(session: Session) -> None:
    """Move a finished session note to completed."""
    session.task_state.status = "completed"
    session.task_state.updated_at = _utc_now()
    persist_session_memory(session)


def _write_index_entry(session: Session) -> None:
    index = load_index()
    open_todos = sum(1 for item in session.todos or [] if item.get("status") != "done")
    index[session.id] = {
        "id": session.id,
        "cwd": session.cwd,
        "goal": session.task_state.goal or session.title or "",
        "open_todos": open_todos,
        "files_written": list(session.task_state.files_written),
        "updated_at": session.task_state.updated_at or session.updated_at,
        "status": session.task_state.status,
        "title": session.title or "",
    }
    _save_index(index)


def load_index() -> Dict[str, Dict[str, Any]]:
    path = _index_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if isinstance(data, dict) and "tasks" in data and isinstance(data["tasks"], dict):
        return data["tasks"]
    return data if isinstance(data, dict) else {}


def _save_index(index: Dict[str, Dict[str, Any]]) -> None:
    path = _index_path()
    path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")


def search_index(
    query: str,
    *,
    cwd: str = "",
    limit: int = 8,
    exclude_id: str = "",
) -> List[Dict[str, Any]]:
    """Keyword search over the live index. Same workspace ranks first."""
    needle = (query or "").strip().lower()
    rows = []
    for item in load_index().values():
        if exclude_id and item.get("id") == exclude_id:
            continue
        hay = " ".join(
            [
                str(item.get("goal") or ""),
                str(item.get("title") or ""),
                " ".join(item.get("files_written") or []),
            ]
        ).lower()
        if needle and needle not in hay and not _token_overlap(needle, hay):
            continue
        score = 0
        if cwd and item.get("cwd") == cwd:
            score += 2
        if needle and needle in hay:
            score += 2
        score += _token_overlap(needle, hay)
        rows.append((score, str(item.get("updated_at") or ""), item))
    rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [item for _score, _when, item in rows[:limit]]


def _token_overlap(query: str, hay: str) -> int:
    tokens = [token for token in re.split(r"\W+", query.lower()) if len(token) >= 2]
    return sum(1 for token in tokens if token in hay)


def wants_prior_work(query: str) -> bool:
    text = (query or "").strip().lower()
    return any(marker in text for marker in _CONTINUE_MARKERS)


def related_session_note(session: Session, query: str) -> str:
    """Return a short prior-session block, or empty when nothing should be injected."""
    if session.messages and any(message.role != "user" for message in session.messages):
        return ""
    matches = search_index(query, cwd=session.cwd or "", limit=6, exclude_id=session.id)
    same_cwd = [item for item in matches if item.get("cwd") == (session.cwd or "")]
    chosen: List[Dict[str, Any]] = []
    if wants_prior_work(query):
        chosen = same_cwd[:CROSS_SESSION_LIMIT] or matches[:CROSS_SESSION_LIMIT]
    else:
        for item in same_cwd:
            goal = str(item.get("goal") or "")
            if goal and _token_overlap(query, goal) >= 2:
                chosen.append(item)
            if len(chosen) >= CROSS_SESSION_LIMIT:
                break
    if not chosen:
        return ""
    lines = ["Related earlier sessions:"]
    for item in chosen:
        lines.append(f"- {item.get('id')}: {item.get('goal') or item.get('title') or ''}")
        files = item.get("files_written") or []
        if files:
            lines.append("  Files written: " + ", ".join(files[-6:]))
    text = _clip("\n".join(lines), CROSS_SESSION_CHARS)
    mark(
        session,
        "cross_session_inject",
        sessions=[item.get("id") for item in chosen],
        chars=len(text),
        query=_clip(query, 120),
    )
    return text


def _migrate_note(session_id: str) -> Dict[str, Any]:
    path = find_note(session_id)
    if path is None or not path.is_file():
        return {}
    try:
        content = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if content.lstrip().startswith("# Task:") and "## Goal" in content:
        return {}
    goal = ""
    match = re.search(r"^# Task:\s*(.+)$", content, re.MULTILINE)
    if match:
        goal = match.group(1).strip()
    if not goal:
        match = re.search(r"## .*Task Objectives\s+(.+?)\n---", content, re.DOTALL)
        if match:
            goal = match.group(1).strip()
    return {"goal": goal}


def import_legacy_memory(legacy_dir: Optional[Path] = None) -> int:
    """Copy old cwd ``.clis_memory`` notes into the live store when missing."""
    source = Path(legacy_dir) if legacy_dir is not None else Path(".clis_memory")
    if not source.is_dir():
        return 0
    imported = 0
    index = load_index()
    for path in source.glob("tasks/**/task_*.md"):
        task_id = path.stem[len("task_") :]
        if not task_id or task_id in index or find_note(task_id) is not None:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        goal = ""
        match = re.search(r"^# Task:\s*(.+)$", text, re.MULTILINE)
        if match:
            goal = match.group(1).strip()
        dest = _note_path(task_id, "completed" if "completed" in path.parts else "active")
        dest.write_text(text, encoding="utf-8")
        index[task_id] = {
            "id": task_id,
            "cwd": "",
            "goal": goal or text.splitlines()[0][:80],
            "open_todos": 0,
            "files_written": [],
            "updated_at": _utc_now(),
            "status": "completed" if "completed" in path.parts else "active",
            "title": goal[:80],
        }
        imported += 1
    if imported:
        _save_index(index)
    return imported
