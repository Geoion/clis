"""
SessionAgent — multi-turn wrapper over InteractiveAgent.

Maintains conversation messages in a Session, injects recent context into
each turn, and emits structured events for TUI / print runners.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Generator, List, Optional

from clis.agent.interactive_agent import InteractiveAgent
from clis.config import ConfigManager
from clis.session.manager import SessionManager
from clis.session.models import Session
from clis.tools.base import Tool
from clis.tools.registry import get_all_tools
from clis.utils.logger import get_logger

logger = get_logger(__name__)

EventCallback = Callable[["AgentEvent"], None]


@dataclass
class AgentEvent:
    """Structured event emitted during a turn."""

    type: str  # thinking | tool_start | tool_result | text | done | error | cancelled | warning
    content: str = ""
    meta: Dict[str, Any] = field(default_factory=dict)


class SessionAgent:
    """
    Multi-turn agent that persists conversation state.

    Each call to run_turn() executes one user query via InteractiveAgent,
    injecting prior session context. Cross-turn memory is the Session
    message list (InteractiveAgent may still clear its working memory).
    """

    def __init__(
        self,
        session: Optional[Session] = None,
        config_manager: Optional[ConfigManager] = None,
        tools: Optional[List[Tool]] = None,
        session_manager: Optional[SessionManager] = None,
        on_event: Optional[EventCallback] = None,
        auto_approve: bool = True,
    ):
        self.config_manager = config_manager or ConfigManager()
        self.session_manager = session_manager or SessionManager()
        self.session = session or self.session_manager.create()
        self.tools = tools if tools is not None else get_all_tools()
        self.on_event = on_event
        self.auto_approve = auto_approve
        self._cancel = threading.Event()
        self._interactive: Optional[InteractiveAgent] = None

    def _emit(self, event: AgentEvent) -> None:
        if self.on_event:
            try:
                self.on_event(event)
            except Exception as exc:
                logger.warning(f"Event callback failed: {exc}")

    def cancel(self) -> None:
        """Request cancellation of the current turn."""
        self._cancel.set()

    def reset_cancel(self) -> None:
        """Clear the cancel flag before a new turn."""
        self._cancel.clear()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def _build_query(self, user_query: str) -> str:
        history = self.session.recent_context()
        if not history:
            return user_query
        return (
            "Previous conversation (for context only):\n"
            f"{history}\n\n"
            "---\n"
            f"Current user request:\n{user_query}"
        )

    def _ensure_agent(self) -> InteractiveAgent:
        if self._interactive is None:
            self._interactive = InteractiveAgent(
                config_manager=self.config_manager,
                tools=self.tools,
            )
        return self._interactive

    def _handle_confirmation(
        self,
        agent: InteractiveAgent,
        step: Dict[str, Any],
    ) -> Optional[AgentEvent]:
        """Auto-approve or reject a tool that requires confirmation."""
        tool_name = step.get("tool", "")
        params = step.get("params") or {}
        if not self.auto_approve:
            result = agent.execute_tool(tool_name, params, approved=False)
            return AgentEvent(
                type="tool_result",
                content=result.get("content", "Rejected"),
                meta={"tool": tool_name, "success": False, "rejected": True},
            )
        result = agent.execute_tool(tool_name, params, approved=True)
        return AgentEvent(
            type="tool_result",
            content=str(result.get("content", ""))[:4000],
            meta={
                "tool": tool_name,
                "success": bool(result.get("success", False)),
                "auto_approved": True,
            },
        )

    def run_turn(self, user_query: str) -> Generator[AgentEvent, None, None]:
        """
        Execute one user turn.

        Yields AgentEvent objects. Final assistant text is stored on the session.
        """
        self.reset_cancel()
        self.session.add_message("user", user_query)
        self.session_manager.save(self.session)

        if self.cancelled:
            event = AgentEvent(type="cancelled", content="Cancelled before start")
            self._emit(event)
            yield event
            return

        agent = self._ensure_agent()
        query = self._build_query(user_query)
        final_summary = ""
        tool_summaries: List[str] = []

        try:
            for step in agent.execute(query):
                if self.cancelled:
                    event = AgentEvent(type="cancelled", content="Turn cancelled")
                    self._emit(event)
                    yield event
                    break

                step_type = step.get("type", "")
                content = step.get("content", "") or ""

                if step_type in (
                    "iteration_start",
                    "thinking_start",
                    "thinking_chunk",
                    "thinking_end",
                ):
                    if step_type == "thinking_chunk" and content:
                        event = AgentEvent(type="thinking", content=str(content))
                    elif step_type == "thinking_start":
                        event = AgentEvent(type="thinking", content=str(content) or "Thinking...")
                    else:
                        continue
                elif step_type == "warning":
                    event = AgentEvent(type="warning", content=str(content))
                elif step_type == "tool_call":
                    tool_name = step.get("tool", "tool")
                    event = AgentEvent(
                        type="tool_start",
                        content=str(content) or f"Calling {tool_name}",
                        meta={
                            "tool": tool_name,
                            "params": step.get("params") or {},
                            "risk_level": step.get("risk_level"),
                        },
                    )
                    self._emit(event)
                    yield event
                    if step.get("requires_confirmation"):
                        conf_event = self._handle_confirmation(agent, step)
                        if conf_event:
                            tool_summaries.append(
                                f"{tool_name}: {conf_event.content[:300]}"
                            )
                            self.session.add_message(
                                "tool",
                                conf_event.content[:2000],
                                meta={"tool": str(tool_name)},
                            )
                            self._emit(conf_event)
                            yield conf_event
                    continue
                elif step_type == "tool_result":
                    tool_name = step.get("tool", "tool")
                    result_text = str(content)
                    tool_summaries.append(f"{tool_name}: {result_text[:500]}")
                    event = AgentEvent(
                        type="tool_result",
                        content=result_text[:4000],
                        meta={
                            "tool": tool_name,
                            "success": step.get("success", True),
                        },
                    )
                    self.session.add_message(
                        "tool",
                        result_text[:2000],
                        meta={"tool": str(tool_name)},
                    )
                elif step_type == "command":
                    event = AgentEvent(
                        type="tool_start",
                        content=str(content),
                        meta={"tool": "command", "command": content},
                    )
                    self._emit(event)
                    yield event
                    if step.get("needs_confirmation") and not self.auto_approve:
                        event = AgentEvent(
                            type="tool_result",
                            content="Command rejected (confirmation required)",
                            meta={"tool": "command", "success": False},
                        )
                        self._emit(event)
                        yield event
                        # InteractiveAgent returns on needs_confirm; stop turn
                        break
                    # When auto_approve and needs_confirm, agent already returned
                    # without executing — execute via execute_command
                    if step.get("needs_confirmation") and self.auto_approve:
                        result = agent.execute_command(str(content), approved=True)
                        event = AgentEvent(
                            type="tool_result",
                            content=str(result.get("content", ""))[:4000],
                            meta={
                                "tool": "command",
                                "success": bool(result.get("success", False)),
                                "auto_approved": True,
                            },
                        )
                        self._emit(event)
                        yield event
                        # Agent generator ended after needs_confirm return
                        break
                    continue
                elif step_type == "command_result":
                    event = AgentEvent(
                        type="tool_result",
                        content=str(content)[:4000],
                        meta={
                            "tool": "command",
                            "success": step.get("success", True),
                        },
                    )
                elif step_type == "complete":
                    final_summary = str(content)
                    event = AgentEvent(type="done", content=final_summary)
                elif step_type == "error":
                    event = AgentEvent(type="error", content=str(content))
                    if not final_summary:
                        final_summary = f"Error: {content}"
                else:
                    continue

                self._emit(event)
                yield event

                if event.type in ("done", "error", "cancelled"):
                    break
        except Exception as exc:
            logger.exception("SessionAgent turn failed")
            event = AgentEvent(type="error", content=str(exc))
            self._emit(event)
            yield event
            final_summary = f"Error: {exc}"

        if self.cancelled and not final_summary:
            return

        if not final_summary:
            final_summary = "Task finished."
            event = AgentEvent(type="done", content=final_summary)
            self._emit(event)
            yield event

        self.session.add_message("assistant", final_summary)
        if tool_summaries:
            self.session.messages[-1].meta["tools"] = tool_summaries[-10:]
        self.session_manager.save(self.session)

    def run_turn_collect(self, user_query: str) -> str:
        """Run a turn and return the final summary (for -p/--print)."""
        final = ""
        for event in self.run_turn(user_query):
            if event.type in ("done", "error", "cancelled"):
                final = event.content
        return final
