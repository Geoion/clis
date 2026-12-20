"""Ask-before-write gate for the local tool loop."""

from __future__ import annotations

import threading
from typing import Callable, Dict, Set

ASK_TOOLS = frozenset({"write_file", "edit_file", "execute_command"})
EDIT_TOOLS = frozenset({"write_file", "edit_file"})


class PermissionGate:
    """Block a worker thread until the UI answers one permission request."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._decision = ""
        self.session_allowed: Set[str] = set()

    def reset_turn(self) -> None:
        with self._lock:
            self._decision = ""
            self._ready.clear()

    def decide(self, decision: str) -> None:
        """Record allow_once, allow_session, or deny."""
        with self._lock:
            self._decision = decision
            self._ready.set()

    def wait(self, cancelled: Callable[[], bool], timeout: float = 0.25) -> str:
        """Wait for a decision. Cancel counts as deny."""
        while True:
            if cancelled():
                return "deny"
            if self._ready.wait(timeout):
                with self._lock:
                    return self._decision or "deny"


def needs_confirmation(
    tool_name: str,
    permission_mode: str,
    *,
    auto_approve: bool,
    session_allowed: Set[str],
) -> bool:
    """True when this tool must wait for a person."""
    if tool_name not in ASK_TOOLS:
        return False
    if permission_mode == "plan":
        return False
    if auto_approve or permission_mode == "bypass":
        return False
    if permission_mode == "accept_edits" and tool_name in EDIT_TOOLS:
        return False
    if tool_name in session_allowed or "*" in session_allowed:
        return False
    return True


def plan_blocks(tool_name: str, permission_mode: str) -> bool:
    """Plan mode refuses writes and shell commands."""
    return permission_mode == "plan" and tool_name in ASK_TOOLS


_PLAN_CONFIRM = (
    "yes",
    "y",
    "ok",
    "okay",
    "confirm",
    "confirmed",
    "approve",
    "approved",
    "go ahead",
    "proceed",
    "do it",
    "looks good",
    "lgtm",
    "implement",
    "确认",
    "同意",
    "可以",
    "执行",
    "按计划",
)
_PLAN_PREFIX = (
    "yes",
    "ok",
    "okay",
    "confirm",
    "approve",
    "go ahead",
    "proceed",
    "do it",
    "looks good",
    "implement",
    "确认",
    "同意",
    "按计划",
)


def is_plan_confirmation(text: str) -> bool:
    """True when a plan-mode message approves the plan and leaves read-only mode."""
    cleaned = " ".join((text or "").strip().lower().split())
    if not cleaned:
        return False
    if cleaned in _PLAN_CONFIRM:
        return True
    return any(
        cleaned.startswith(phrase + " ") or cleaned.startswith(phrase + ",")
        for phrase in _PLAN_PREFIX
    )


def permission_prompt(tool_name: str, arguments: Dict) -> str:
    """Short selector title for one pending tool."""
    if tool_name == "execute_command":
        command = str(arguments.get("command") or "").strip() or "(empty command)"
        if len(command) > 80:
            command = command[:79] + "…"
        return f"Run command?\n{command}"
    path = str(arguments.get("path") or "")
    if tool_name == "edit_file":
        return f"Apply edit to {path}?"
    return f"Write {path}?"
