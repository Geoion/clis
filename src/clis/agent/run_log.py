"""Append-only JSONL run log for per-task cost and retry statistics.

Events go to disk only. They are never added to the model prompt. A write
failure is swallowed so the turn keeps running. Streaming tokens are not
logged. File bodies are omitted; command text is stored as length plus the
first word.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from clis.session.models import Session
from clis.utils.platform import ensure_dir, get_runs_dir

_OFF = frozenset({"0", "false", "off", "no"})
_ERROR_CHARS = 200
_HEAD_CHARS = 32
_PATH_CHARS = 240
TURN_OUTCOMES = frozenset(
    {
        "completed",
        "step_cap",
        "wall_clock",
        "token_budget",
        "cancelled",
        "error",
    }
)

_lock = threading.Lock()
_turn: Optional["_TurnState"] = None


class _TurnState:
    """In-memory counters for the turn currently being logged."""

    def __init__(
        self,
        session: Session,
        query: str,
        *,
        auto_approve: bool,
        mode: str,
        provider: str = "",
        model: str = "",
    ) -> None:
        self.session = session
        self.query = query or ""
        self.auto_approve = auto_approve
        self.mode = mode or "loop"
        self.provider = provider
        self.model = model
        self.turn_id = uuid.uuid4().hex[:12]
        self.step = 0
        self.started = time.monotonic()
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.model_calls = 0
        self.model_retries = 0
        self.tool_calls = 0
        self.tool_failures = 0
        self.tool_repeats = 0
        self.permission_denies = 0
        self.started_logged = False
        self.finished = False
        self.path = log_path(session.id)


def enabled() -> bool:
    """True when JSONL run logs should be written.

    ``CLIS_RUN_LOG=0`` turns logging off. Under pytest the default is off so
    the suite does not write into the real home directory; set
    ``CLIS_RUN_LOG=1`` in a test that needs a file.
    """
    raw = os.environ.get("CLIS_RUN_LOG")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() not in _OFF
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    return True


def runs_dir() -> Path:
    """Directory for per-session JSONL files."""
    override = os.environ.get("CLIS_RUN_LOG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return get_runs_dir()


def log_path(session_id: str) -> Path:
    """``~/.clis/logs/runs/<session_id>.jsonl``, or the override directory."""
    safe = "".join(char for char in (session_id or "session") if char.isalnum() or char in "-_")
    return runs_dir() / f"{safe or 'session'}.jsonl"


def attach(
    session: Session,
    *,
    mode: str,
    auto_approve: bool,
    query: str = "",
) -> None:
    """Remember TUI or print mode before the loop starts."""
    if not enabled():
        return
    try:
        with _lock:
            global _turn
            if _turn is not None and not _turn.finished:
                _turn.mode = mode or _turn.mode
                _turn.auto_approve = auto_approve
                if query:
                    _turn.query = query
                return
            _turn = _TurnState(
                session,
                query,
                auto_approve=auto_approve,
                mode=mode or "loop",
            )
    except Exception:
        return


def start_turn(
    session: Session,
    query: str,
    *,
    auto_approve: bool,
    provider: str = "",
    model: str = "",
    retry_enabled: Optional[bool] = None,
    retry_max_attempts: Optional[int] = None,
    permission_mode: str = "",
) -> None:
    """Open a turn and write ``turn_start`` once."""
    if not enabled():
        return
    try:
        with _lock:
            global _turn
            if _turn is None or _turn.finished or _turn.session.id != session.id:
                _turn = _TurnState(
                    session,
                    query,
                    auto_approve=auto_approve,
                    mode="loop",
                )
            state = _turn
            state.session = session
            state.query = query or state.query
            state.auto_approve = auto_approve
            if provider:
                state.provider = provider
            if model:
                state.model = model
            if state.started_logged:
                return
            state.started_logged = True
        emit(
            "turn_start",
            query_chars=len(query or ""),
            permission_mode=permission_mode or session.permission_mode or "default",
            auto_approve=bool(auto_approve),
            retry_enabled=retry_enabled,
            retry_max_attempts=retry_max_attempts,
        )
    except Exception:
        return


def set_step(step: int) -> None:
    """Record the current loop step for later events."""
    try:
        with _lock:
            if _turn is not None and not _turn.finished:
                _turn.step = int(step)
    except Exception:
        return


def emit(event: str, **fields: Any) -> None:
    """Append one JSON object. Never raises."""
    if not enabled():
        return
    try:
        with _lock:
            state = _turn
        record: Dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "session_id": "",
            "turn_id": "",
            "step": 0,
            "mode": "loop",
            "provider": "",
            "model": "",
        }
        if state is not None:
            record["session_id"] = state.session.id
            record["turn_id"] = state.turn_id
            record["step"] = state.step
            record["mode"] = state.mode
            record["provider"] = state.provider
            record["model"] = state.model
        for key, value in fields.items():
            if value is not None:
                record[key] = value
        target = (
            state.path
            if state is not None
            else log_path(str(record.get("session_id") or "session"))
        )
        _append(record, target)
    except Exception:
        return


def finish_turn(
    outcome: str,
    session: Optional[Session] = None,
    *,
    steps: Optional[int] = None,
) -> None:
    """Write ``turn_end`` with cost totals. Idempotent."""
    if not enabled():
        _clear()
        return
    try:
        with _lock:
            state = _turn
            if state is None or state.finished:
                return
            if not state.started_logged:
                return
            state.finished = True
        current = session or state.session
        todos = list(getattr(current, "todos", None) or [])
        unfinished = sum(1 for item in todos if str(item.get("status") or "") != "done")
        written = list(getattr(getattr(current, "task_state", None), "files_written", None) or [])
        wall_ms = int((time.monotonic() - state.started) * 1000.0)
        recorded = outcome if outcome in TURN_OUTCOMES else (outcome or "error")
        emit(
            "turn_end",
            outcome=recorded,
            steps=int(steps if steps is not None else state.model_calls),
            wall_ms=wall_ms,
            prompt_tokens=state.prompt_tokens,
            completion_tokens=state.completion_tokens,
            model_calls=state.model_calls,
            model_retries=state.model_retries,
            tool_calls=state.tool_calls,
            tool_failures=state.tool_failures,
            tool_repeats=state.tool_repeats,
            permission_denies=state.permission_denies,
            files_written=len(written),
            unfinished_todos=unfinished,
        )
    except Exception:
        return
    finally:
        _clear()


def note_model_call(
    result: Any,
    model_ms: float,
    *,
    attempt: int = 1,
    purpose: str = "step",
) -> None:
    """Log one completed model call. Do not call this per streamed token."""
    try:
        prompt_tokens = int(getattr(result, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(result, "completion_tokens", 0) or 0)
        tool_calls = getattr(result, "tool_calls", None) or []
        with _lock:
            if _turn is not None and not _turn.finished:
                _turn.prompt_tokens += prompt_tokens
                _turn.completion_tokens += completion_tokens
                _turn.model_calls += 1
        emit(
            "model_call",
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            model_ms=round(float(model_ms), 3),
            attempt=int(attempt or 1),
            truncated=bool(getattr(result, "truncated", False)),
            tool_call_count=len(tool_calls),
            eval_duration_ms=int(getattr(result, "eval_duration_ms", 0) or 0),
            purpose=purpose,
        )
    except Exception:
        return


def note_model_retry(attempt: int, error: Any, delay: int = 0) -> None:
    """Log a retryable model failure before the next attempt."""
    try:
        with _lock:
            if _turn is not None and not _turn.finished:
                _turn.model_retries += 1
        emit(
            "model_retry",
            attempt=int(attempt),
            delay_s=int(delay or 0),
            error=_clip(str(error), _ERROR_CHARS),
        )
    except Exception:
        return


def note_tool_call(
    name: str,
    arguments: Any,
    *,
    success: bool,
    elapsed_ms: float = 0.0,
    denied: bool = False,
    deny_kind: str = "",
    cached_repeat: bool = False,
    blocked: bool = False,
) -> None:
    """Log one tool result with a privacy-preserving argument summary."""
    try:
        args = arguments if isinstance(arguments, dict) else {}
        with _lock:
            if _turn is not None and not _turn.finished:
                _turn.tool_calls += 1
                if not success:
                    _turn.tool_failures += 1
                if cached_repeat or blocked:
                    _turn.tool_repeats += 1
        payload = {
            "tool": name,
            "success": bool(success),
            "elapsed_ms": round(float(elapsed_ms), 3),
            "denied": bool(denied),
            "cached_repeat": bool(cached_repeat),
            "blocked": bool(blocked),
        }
        if deny_kind:
            payload["deny_kind"] = deny_kind
        payload.update(summarize_arguments(name, args))
        emit("tool_call", **payload)
    except Exception:
        return


def note_permission(tool: str, decision: str, arguments: Any = None) -> None:
    """Log allow_once, allow_session, deny, auto, plan, blacklist, or a headless deny."""
    try:
        if decision in ("deny", "plan", "blacklist"):
            with _lock:
                if _turn is not None and not _turn.finished:
                    _turn.permission_denies += 1
        payload: Dict[str, Any] = {"tool": tool, "decision": decision}
        args = arguments if isinstance(arguments, dict) else {}
        payload.update(summarize_arguments(tool, args))
        emit("permission", **payload)
    except Exception:
        return


def note_steer(kind: str) -> None:
    """Log a settle, repeat, failure, or cutoff reminder."""
    emit("steer", kind=kind or "unknown")


def note_compact(report: Any, packed_tokens: int = 0) -> None:
    """Log micro, zero-call, or full compaction when packing changed history."""
    try:
        micro = int(getattr(report, "microcompacted", 0) or 0)
        zero_call = bool(getattr(report, "zero_call", False))
        full = bool(getattr(report, "full_compact", False))
        if not micro and not zero_call and not full:
            return
        if full:
            kind = "full"
        elif zero_call:
            kind = "zero_call"
        else:
            kind = "micro"
        emit(
            "compact",
            kind=kind,
            microcompacted=micro,
            packed_tokens=int(packed_tokens or 0),
        )
    except Exception:
        return


def summarize_arguments(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Keep lengths and a short command head. Drop file bodies and full commands."""
    summary: Dict[str, Any] = {}
    path = arguments.get("path") or arguments.get("file") or arguments.get("working_directory")
    if path:
        summary["path"] = _clip(str(path), _PATH_CHARS)
    if name == "execute_command":
        command = str(arguments.get("command") or "")
        summary["command_chars"] = len(command)
        summary["command_head"] = _command_head(command)
        timeout = arguments.get("timeout")
        if timeout is not None:
            summary["timeout"] = timeout
        return summary
    if name == "write_file":
        content = str(arguments.get("content") or "")
        summary["content_chars"] = len(content)
        mode = arguments.get("mode")
        if mode:
            summary["mode"] = str(mode)
        return summary
    if name == "edit_file":
        summary["old_chars"] = len(str(arguments.get("old_content") or ""))
        summary["new_chars"] = len(str(arguments.get("new_content") or ""))
        return summary
    if name == "grep":
        pattern = str(arguments.get("pattern") or "")
        summary["pattern_chars"] = len(pattern)
        return summary
    if name == "todo_write":
        items = arguments.get("items")
        summary["item_count"] = len(items) if isinstance(items, list) else 0
        return summary
    extra = [key for key in arguments.keys() if key not in ("path", "file")]
    if extra:
        summary["arg_keys"] = extra[:12]
    return summary


def deny_kind(reason: str) -> str:
    """Classify a refusal without storing the full reason text."""
    text = (reason or "").lower()
    if "plan mode" in text:
        return "plan"
    if (
        "safety policy" in text
        or "blocked by" in text
        or "safety check failed" in text
        or text.startswith("command blocked")
    ):
        return "blacklist"
    if "refused" in text or "refuses" in text or "headless" in text:
        return "deny"
    if text:
        return "other"
    return ""


def steer_kind(steer_text: str) -> str:
    """Map a steer prompt back to settle, repeat, failure, cutoff, or budget."""
    text = steer_text or ""
    if "turn budget" in text or "budget is nearly used" in text:
        return "budget"
    if "step budget" in text or "nearly used" in text:
        return "settle"
    if "repeated" in text:
        return "repeat"
    if "cut off" in text:
        return "cutoff"
    if "last tool failed" in text:
        return "failure"
    return "unknown"


def read_events(path: Path) -> List[Dict[str, Any]]:
    """Parse a JSONL file. Used by tests and ad-hoc stats."""
    events: List[Dict[str, Any]] = []
    if not path.is_file():
        return events
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        events.append(json.loads(line))
    return events


def summarize_turn(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Compute one turn's token cost, duration, steps, and retry counts."""
    rows = list(events)
    start: Dict[str, Any] = next(
        (item for item in rows if item.get("event") == "turn_start"), {}
    )
    end: Dict[str, Any] = next(
        (item for item in reversed(rows) if item.get("event") == "turn_end"), {}
    )
    calls = [item for item in rows if item.get("event") == "model_call"]
    retries = [item for item in rows if item.get("event") == "model_retry"]
    tools = [item for item in rows if item.get("event") == "tool_call"]
    prompt_tokens = sum(int(item.get("prompt_tokens") or 0) for item in calls)
    completion_tokens = sum(int(item.get("completion_tokens") or 0) for item in calls)
    model_ms = sum(float(item.get("model_ms") or 0) for item in calls)
    tool_failures = sum(1 for item in tools if not item.get("success"))
    tool_repeats = sum(1 for item in tools if item.get("cached_repeat") or item.get("blocked"))
    return {
        "turn_id": start.get("turn_id") or end.get("turn_id"),
        "outcome": end.get("outcome"),
        "steps": end.get("steps", len(calls)),
        "wall_ms": end.get("wall_ms"),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "model_ms": model_ms,
        "model_calls": len(calls),
        "model_retries": len(retries),
        "model_retry_rate": (len(retries) / len(calls)) if calls else 0.0,
        "tool_calls": len(tools),
        "tool_failures": tool_failures,
        "tool_repeats": tool_repeats,
        "tool_retry_rate": (tool_repeats / len(tools)) if tools else 0.0,
    }


def _append(record: Dict[str, Any], path: Path) -> None:
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    ensure_dir(path.parent)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()


def _clear() -> None:
    global _turn
    with _lock:
        _turn = None


def _clip(text: str, limit: int) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit].rstrip()


def _command_head(command: str) -> str:
    parts = (command or "").strip().split()
    if not parts:
        return ""
    return _clip(parts[0], _HEAD_CHARS)
