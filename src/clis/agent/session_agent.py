"""
SessionAgent — multi-turn wrapper over the local tool loop.

Cross-turn memory is the Session message list. Working memory is kept
across turns. Every turn talks to Ollama, Strata, or Unsloth.

Emits AgentEvent for TUI / print runners (thinking, tool_*, done, error, …).
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Generator, List, Optional

from clis.agent.permissions import PermissionGate
from clis.config import ConfigManager
from clis.config.profiles import cloud_provider_message, is_local_provider
from clis.session.manager import SessionManager
from clis.session.models import Session
from clis.tools.base import Tool
from clis.utils.logger import get_logger

logger = get_logger(__name__)


def user_text(session: Session) -> str:
    """Most recent user message, used as the task description."""
    for message in reversed(session.messages):
        if message.role == "user":
            return message.content
    return ""


EventCallback = Callable[["AgentEvent"], None]


@dataclass
class AgentEvent:
    """Structured event emitted during a turn."""

    type: str  # thinking | tool_start | tool_result | text | done | error | cancelled | warning | status | notice | permission
    content: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


class SessionAgent:
    """
    Multi-turn agent that persists conversation state.

    Each call to run_turn() executes one user query on the local runtime.
    """

    def __init__(
        self,
        session: Optional[Session] = None,
        config_manager: Optional[ConfigManager] = None,
        tools: Optional[List[Tool]] = None,
        session_manager: Optional[SessionManager] = None,
        on_event: Optional[EventCallback] = None,
        auto_approve: bool = True,
        mode: str = "",
        max_wall_seconds: Optional[float] = None,
        max_total_tokens: Optional[int] = None,
        headless_permission: str = "full",
    ):
        self.config_manager = config_manager or ConfigManager()
        self.session_manager = session_manager or SessionManager()
        self.session = session or self.session_manager.create()
        # None loads the registry on the first turn, after the TUI is up.
        self._tools = tools
        self.on_event = on_event
        self.auto_approve = auto_approve
        self.mode = mode or ("print" if auto_approve else "tui")
        self.max_wall_seconds = max_wall_seconds
        self.max_total_tokens = max_total_tokens
        self.headless_permission = headless_permission
        self._cancel = threading.Event()
        self._local_memory = None
        self.permission_gate = PermissionGate()
        self.followups: queue.Queue = queue.Queue()

    @property
    def tools(self) -> List[Tool]:
        """Tool instances. The full registry loads on first access."""
        if self._tools is None:
            from clis.tools.registry import get_all_tools

            self._tools = get_all_tools()
        return self._tools

    def _emit(self, event: AgentEvent) -> None:
        if self.on_event:
            try:
                self.on_event(event)
            except Exception as exc:
                logger.warning(f"Event callback failed: {exc}")

    def cancel(self) -> None:
        """Request cancellation of the current turn."""
        self._cancel.set()
        gate = getattr(self, "permission_gate", None)
        if gate is not None:
            gate.decide("deny")

    def decide_permission(self, decision: str) -> None:
        """Answer the permission prompt currently blocking the loop."""
        self.permission_gate.decide(decision)

    def enqueue_followup(self, text: str) -> None:
        """Queue a message to inject after the current tool batch."""
        cleaned = (text or "").strip()
        if cleaned:
            self.followups.put(cleaned)

    def reset_cancel(self) -> None:
        """Clear the cancel flag before a new turn."""
        self._cancel.clear()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def _fail(self, message: str) -> Generator[AgentEvent, None, None]:
        event = AgentEvent(type="error", content=message)
        self._emit(event)
        yield event
        self.session.add_message("assistant", message)
        self.session_manager.save(self.session)

    def _run_local_turn(self) -> Generator[AgentEvent, None, None]:
        """Native tool loop. Working memory is kept across turns."""
        from clis.agent.local_loop import LocalToolLoop
        from clis.agent.working_memory import WorkingMemory

        if self._local_memory is None:
            self._local_memory = WorkingMemory()
            snapshot = self.session.working_memory
            self._local_memory.restore(
                snapshot.model_dump() if hasattr(snapshot, "model_dump") else snapshot
            )
            if any(message.role in ("assistant", "tool") for message in self.session.messages):
                self.session.task_state.inject_state = True
        loop = LocalToolLoop(
            self.config_manager,
            self.tools,
            self._local_memory,
            auto_approve=self.auto_approve,
            permission_gate=self.permission_gate,
            followups=self.followups,
            max_wall_seconds=self.max_wall_seconds,
            max_total_tokens=self.max_total_tokens,
            headless_permission=self.headless_permission,
        )
        query = user_text(self.session)
        from clis.agent import run_log

        run_log.attach(
            self.session,
            mode=self.mode,
            auto_approve=self.auto_approve,
            query=query,
        )
        try:
            for event in loop.run(
                self.session,
                query,
                lambda: self.cancelled,
                self.session_manager.store.base_dir,
            ):
                self._emit(event)
                yield event
                if event.type in (
                    "tool_start",
                    "tool_result",
                    "stats",
                    "notice",
                    "done",
                    "error",
                    "cancelled",
                ):
                    self.session_manager.save(self.session)
        except Exception as exc:
            logger.exception("Local turn failed")
            yield from self._fail(str(exc))
            return
        finally:
            if self._local_memory is not None:
                from clis.session.models import WorkingMemorySnapshot

                self.session.working_memory = WorkingMemorySnapshot.model_validate(
                    self._local_memory.snapshot()
                )
            self.session_manager.save(self.session)
            run_log.finish_turn("error", self.session)

    def run_turn(self, user_query: str) -> Generator[AgentEvent, None, None]:
        """
        Execute one user turn.

        Yields AgentEvent objects. Final assistant text is stored on the session.
        """
        self.reset_cancel()
        self.permission_gate.reset_turn()
        while True:
            try:
                self.followups.get_nowait()
            except queue.Empty:
                break
        start = AgentEvent(type="status", content="starting", meta={"phase": "starting"})
        self._emit(start)
        yield start
        self.session.add_message("user", user_query)
        self.session_manager.save(self.session)
        from clis.agent import run_log

        run_log.attach(
            self.session,
            mode=self.mode,
            auto_approve=self.auto_approve,
            query=user_query,
        )

        if self.cancelled:
            event = AgentEvent(type="cancelled", content="Cancelled before start")
            self._emit(event)
            yield event
            run_log.start_turn(
                self.session,
                user_query,
                auto_approve=self.auto_approve,
                permission_mode=self.session.permission_mode,
            )
            run_log.finish_turn("cancelled", self.session, steps=0)
            return

        try:
            config = self.config_manager.load_llm_config()
        except (ValueError, OSError) as exc:
            run_log.start_turn(
                self.session,
                user_query,
                auto_approve=self.auto_approve,
                permission_mode=self.session.permission_mode,
            )
            run_log.finish_turn("error", self.session, steps=0)
            yield from self._fail(str(exc))
            return

        if not is_local_provider(config.provider):
            run_log.start_turn(
                self.session,
                user_query,
                auto_approve=self.auto_approve,
                provider=str(config.provider or ""),
                model=str(getattr(config.model, "name", "") or ""),
                permission_mode=self.session.permission_mode,
            )
            run_log.finish_turn("error", self.session, steps=0)
            yield from self._fail(cloud_provider_message(config.provider))
            return

        yield from self._run_local_turn()

    def run_turn_collect(self, user_query: str) -> str:
        """Run a turn and return the final summary (for -p/--print)."""
        final = ""
        for event in self.run_turn(user_query):
            if event.type in ("done", "error", "cancelled"):
                final = event.content
        return final
