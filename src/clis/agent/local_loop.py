"""Native tool loop for Ollama, Strata, Unsloth, and llama.cpp.

The system prompt stays short and fixed for the whole turn. Tool schemas are
a small candidate set, not the full catalog. Thinking traces stay in the
outbound prompt: dropping an older one changes the cached prefix, and the
next thinking token then waits on a full reread.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

from clis.agent import run_log
from clis.agent.budget import (
    OUTCOME_CANCELLED,
    OUTCOME_COMPLETED,
    OUTCOME_STEP_CAP,
    OUTCOME_WALL_CLOCK,
    completed_hint,
    incomplete_report,
    resolve_turn_budget,
)
from clis.agent.context_pack import (
    ArtifactStore,
    PackReport,
    estimate_messages,
    prepare_conversation,
    titled_tool_block,
)
from clis.agent.headless_policy import headless_denial
from clis.agent.permissions import (
    PermissionGate,
    needs_confirmation,
    permission_prompt,
    plan_blocks,
)
from clis.agent.prefill_progress import (
    POLL_SECONDS,
    format_occupancy,
    format_wait_status,
    live_wait_phase,
    poll_strata_progress,
)
from clis.agent.providers.chat_types import ChatMessage, ChatResult, ToolCall
from clis.agent.providers.factory import build_local_provider
from clis.agent.providers.local_openai import LocalOpenAIProvider
from clis.agent.providers.payloads import format_token_rate
from clis.agent.session_agent import AgentEvent
from clis.agent.working_memory import WorkingMemory
from clis.config import ConfigManager
from clis.config.context_budget import (
    CHARS_PER_TOKEN,
    QUALITY_TOOL_TOKENS,
    SUMMARY_MAX_TOKENS,
    compact_threshold,
)
from clis.config.profiles import (
    ollama_think_value,
    resolve_actual_window,
    resolve_desired_window,
    step_max_tokens,
    step_reasoning_effort,
)
from clis.session.models import Session
from clis.skills import note_for_query
from clis.tools.base import Tool, ToolExecutor
from clis.tools.workspace import bind_workspace, clear_workspace
from clis.utils.platform import get_platform, get_shell
from clis.utils.timing import enabled as timing_enabled
from clis.utils.timing import format_turn

logger = logging.getLogger(__name__)

MAX_TOOLS = 8
# Pi keeps calling the model while tools are in play. This cap only stops a
# local run that never settles. The last two steps ask for a summary.
MAX_ITERATIONS = 32
_SETTLE_FROM = MAX_ITERATIONS - 2
_REPEAT_LIMIT = 3
_FAILURE_STEERS = 2
_FAIL_STEER = (
    "The last tool failed. Continue from that error, or state the blocker in one short reply. "
    "Do not repeat the same call."
)
_REPEAT_STEER = "Those tool calls repeated without a new result. Change the approach or reply with what is done."
_SETTLE_STEER = (
    "Step budget is nearly used. Stop exploring. Reply with what changed and what is still open. "
    "Call a tool only to verify one command."
)
_INSTRUCTION_CHARS = 4000
_PROJECT_MEMORY_CHARS = 1200
_INSTRUCTION_FILES = ("AGENTS.md", "CLAUDE.md", ".cursorrules")
_PROJECT_MEMORY_FILE = ".clis/MEMORY.md"
_MENTION = re.compile(r"(?:^|\s)@([^\s]+)")

_CORE = (
    "read_file",
    "grep",
    "edit_file",
    "write_file",
    "list_files",
    "execute_command",
    "todo_write",
)
# Parameters published to the model. Extra fields stay on the tool, but they
# are duplicates of these or only inflate the schema.
_PUBLISHED = {
    "read_file": ("path", "max_lines", "chunk_index"),
    "grep": ("pattern", "path", "regex", "file_pattern", "max_results"),
    "edit_file": ("path", "old_content", "new_content"),
    "write_file": ("path", "content", "mode"),
    "list_files": ("path", "pattern", "recursive"),
    "execute_command": ("command", "working_directory", "timeout"),
    "todo_write": ("items",),
}
_READONLY_TOOLS = frozenset(
    {
        "read_file",
        "grep",
        "list_files",
        "file_tree",
        "get_symbols",
        "search_files",
    }
)
_PARALLEL_READONLY = frozenset({"read_file", "grep", "list_files"})


def select_tools(tools: List[Tool], query: str) -> List[Tool]:
    """Expose the core tools. Keyword groups are not added.

    Git, docker, search, and symbol wrappers duplicate ``execute_command``
    or ``grep``. ``query`` stays in the signature so callers do not change.
    """
    del query
    by_name = {tool.name: tool for tool in tools}
    chosen: List[Tool] = []
    for name in _CORE:
        tool = by_name.get(name)
        if tool is None or any(item.name == name for item in chosen):
            continue
        if len(chosen) >= MAX_TOOLS:
            break
        chosen.append(tool)
    return chosen


def _call_key(name: str, arguments: dict) -> str:
    return name + "\n" + json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)


class TurnCallCache:
    """Skip an identical readonly call until a later edit changes the workspace."""

    def __init__(self) -> None:
        self._gen = 0
        self._seen: Dict[str, int] = {}

    def repeat_hint(self, name: str, arguments: dict, memory: WorkingMemory) -> Optional[str]:
        """Return a short note when this exact readonly call already ran."""
        if not self._is_readonly(name, arguments, memory):
            return None
        if self._seen.get(_call_key(name, arguments)) != self._gen:
            return None
        return f"Already ran {name} with these arguments this turn. " "Use the earlier tool result."

    def note(self, name: str, arguments: dict, memory: WorkingMemory, *, changed: bool) -> None:
        """Record a call. A successful edit invalidates earlier readonly results."""
        if changed and not self._is_readonly(name, arguments, memory):
            self._gen += 1
        self._seen[_call_key(name, arguments)] = self._gen

    def _is_readonly(self, name: str, arguments: dict, memory: WorkingMemory) -> bool:
        if name in _READONLY_TOOLS:
            return True
        if name != "execute_command":
            return False
        command = str(arguments.get("command") or "")
        return memory._is_readonly_command(command)


def _call_fingerprint(calls: List[tuple]) -> str:
    payload = []
    for name, arguments in calls:
        if not isinstance(arguments, dict):
            arguments = {"_raw": str(arguments)}
        payload.append([name, arguments])
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)


class TurnSteer:
    """Bounded reminders for one user turn.

    Oh My Pi does not run a second planner in the tool loop. It keeps going
    while tools are called, steers after a repeated batch, and reminds a plan
    that stopped early a few times before yielding. The same idea is used here
    with one model: a failed stop gets two reminders, and the third identical
    tool batch is not executed.
    """

    def __init__(self) -> None:
        self._fingerprint = ""
        self._count = 0
        self._failure_steers = 0
        self._last_failed = False

    def settle(self, step: int) -> Optional[tuple]:
        """Ask for a summary on the last steps of the cap."""
        if step <= 0 or step < _SETTLE_FROM:
            return None
        return (_SETTLE_STEER, "Nearing the step cap; asking for a summary.")

    def before_batch(self, calls: List[tuple]) -> Optional[tuple]:
        """Block the batch once the same calls have already run twice."""
        if not calls:
            return None
        raw = _call_fingerprint(calls)
        seen = self._count if raw == self._fingerprint else 0
        if seen + 1 < _REPEAT_LIMIT:
            return None
        self._fingerprint = ""
        self._count = 0
        self._last_failed = False
        return (_REPEAT_STEER, "Stopped a repeated tool call.")

    def after_batch(self, calls: List[tuple], *, failed: bool) -> None:
        """Remember this batch and whether any tool in it failed."""
        raw = _call_fingerprint(calls)
        if raw == self._fingerprint:
            self._count += 1
        else:
            self._fingerprint = raw
            self._count = 1
        self._last_failed = failed

    def stop_steer(self) -> Optional[tuple]:
        """Keep the turn alive after a failed tool, up to two reminders."""
        if not self._last_failed or self._failure_steers >= _FAILURE_STEERS:
            return None
        self._failure_steers += 1
        self._last_failed = False
        return (
            _FAIL_STEER,
            "Continuing after a failed tool.",
        )


def _chat(
    provider: Any,
    messages: List[ChatMessage],
    tools: Optional[List[dict]],
    effort: str,
    max_tokens: Optional[int] = None,
    stop: Optional[Callable[[], bool]] = None,
) -> ChatResult:
    """One model call. Prefer the cancellable stream when a stop flag exists."""
    if stop is not None:
        result = None
        for piece in _open_stream(provider, messages, tools, effort, stop, max_tokens):
            if piece.result is not None:
                result = piece.result
        if stop():
            return ChatResult(content="", reasoning="")
        return result or ChatResult(content="", reasoning="")
    if isinstance(provider, LocalOpenAIProvider):
        return provider.chat(
            messages,
            tools=tools,
            reasoning_effort=effort,
            max_tokens=max_tokens,
        )
    return provider.chat(
        messages,
        tools=tools,
        think=ollama_think_value(effort),
        max_tokens=max_tokens,
    )


def _open_stream(
    provider: Any,
    messages: List[ChatMessage],
    tools: Optional[List[dict]],
    effort: str,
    stop,
    max_tokens: Optional[int] = None,
):
    """Stream one model call. The last piece carries the assembled result."""
    if isinstance(provider, LocalOpenAIProvider):
        return provider.chat_stream(
            messages,
            tools=tools,
            reasoning_effort=effort,
            max_tokens=max_tokens,
            stop=stop,
        )
    return provider.chat_stream(
        messages,
        tools=tools,
        think=ollama_think_value(effort),
        max_tokens=max_tokens,
        stop=stop,
    )


def _brief_property(spec: dict) -> dict:
    brief = {"type": spec.get("type", "string")}
    if "enum" in spec:
        brief["enum"] = spec["enum"]
    if "default" in spec and spec["default"] is not None:
        brief["default"] = spec["default"]
    return brief


def tool_schema(tool: Tool) -> dict:
    """Short schema for one model call. Property blurbs are omitted."""
    description = tool.description.strip().split("\n", 1)[0][:240]
    raw = tool.parameters or {}
    properties = raw.get("properties") or {}
    keep = _PUBLISHED.get(tool.name)
    names = keep if keep is not None else tuple(properties)
    published = {name: _brief_property(properties[name]) for name in names if name in properties}
    required = [name for name in (raw.get("required") or []) if name in published]
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": published,
                "required": required,
            },
        },
    }


def _attach_skill_note(messages: List[ChatMessage], query: str, note: str) -> List[ChatMessage]:
    """Append a built-in skill to the current user message. The session copy stays plain."""
    if not note:
        return messages
    needle = query.strip()
    for message in reversed(messages):
        if message.role != "user":
            continue
        if needle and needle not in message.content:
            continue
        if note in message.content:
            return messages
        message.content = message.content.rstrip() + "\n\n" + note
        return messages
    messages.append(ChatMessage(role="user", content=note))
    return messages


def _brief_memory(memory: WorkingMemory) -> str:
    read = ", ".join(memory.files_read[-8:]) or "none"
    written = ", ".join(memory.files_written[-8:]) or "none"
    facts = "; ".join(memory.known_facts[-6:]) or "none"
    return f"Files read: {read}\nFiles written: {written}\nKnown facts: {facts}"


def _memory_note(memory: WorkingMemory) -> str:
    """Workspace note for the current user message. Empty when nothing has happened."""
    if not memory.files_read and not memory.files_written and not memory.known_facts:
        return ""
    return _brief_memory(memory)


def _first_step_of_turn(messages: List[ChatMessage], user_query: str = "") -> bool:
    """True when the matching user message has not yet received a model step.

    A later steer is also a user message. Notes still must not rewrite the
    original user text after tools have already run.
    """
    needle = (user_query or "").strip()
    index = None
    for position, message in enumerate(messages):
        if message.role != "user":
            continue
        if needle and needle not in message.content:
            continue
        index = position
    if index is None:
        for message in reversed(messages):
            if message.role == "user":
                return True
            if message.role in ("assistant", "tool"):
                return False
        return True
    return not any(item.role in ("assistant", "tool") for item in messages[index + 1 :])


def _with_notes(
    messages: List[ChatMessage],
    user_query: str,
    memory: WorkingMemory,
    session: Optional[Session] = None,
    extra_notes: Optional[List[str]] = None,
) -> List[ChatMessage]:
    """Attach skill and memory notes without moving an already cached prefix.

    The memory note grows as tools run. Writing it into the original user
    message on a later step changes tokens in front of the turn checkpoint,
    so that step rereads the whole prompt before the first thinking token.
    Tool results already carry what the note would repeat.
    """
    noted = _attach_skill_note(messages, user_query, note_for_query(user_query))
    if not _first_step_of_turn(noted, user_query):
        return noted
    noted = _attach_skill_note(noted, user_query, _memory_note(memory))
    for note in extra_notes or []:
        noted = _attach_skill_note(noted, user_query, note)
    if session is not None and session.task_state.inject_state:
        from clis.agent.task_memory import mark, render_task_state

        state_text = render_task_state(session)
        noted = _attach_skill_note(noted, user_query, state_text)
        columns = [
            name
            for name, present in (
                ("goal", bool(session.task_state.goal)),
                ("constraints", bool(session.task_state.constraints)),
                ("todos", bool(session.todos)),
                ("files_written", bool(session.task_state.files_written)),
                ("facts", bool(session.task_state.facts)),
            )
            if present
        ]
        mark(session, "state_injected", columns=columns, chars=len(state_text))
        session.task_state.inject_state = False
    return noted


def load_project_instructions(cwd: str) -> str:
    """Read workspace instruction files, capped so the prefix stays small."""
    root = Path(cwd or ".")
    chunks: List[str] = []
    used = 0
    for name in _INSTRUCTION_FILES:
        path = root / name
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if not text:
            continue
        room = _INSTRUCTION_CHARS - used
        if room <= 0:
            break
        if len(text) > room:
            text = text[:room].rstrip()
        chunks.append(f"{name}:\n{text}")
        used += len(text)
    memory_path = root / _PROJECT_MEMORY_FILE
    if memory_path.is_file() and used < _INSTRUCTION_CHARS:
        try:
            text = memory_path.read_text(encoding="utf-8").strip()
        except OSError:
            text = ""
        if text:
            room = min(_PROJECT_MEMORY_CHARS, _INSTRUCTION_CHARS - used)
            if len(text) > room:
                text = text[:room].rstrip()
            chunks.append(f"{_PROJECT_MEMORY_FILE}:\n{text}")
    return "\n\n".join(chunks)


def extract_mentions(query: str) -> List[str]:
    """Return ``@path`` mentions from a user message."""
    found: List[str] = []
    for match in _MENTION.finditer(query or ""):
        path = match.group(1).rstrip(".,;:)")
        if path and path not in found:
            found.append(path)
    return found


def _system_prompt(instructions: str = "", *, plan_mode: bool = False) -> str:
    """Fixed prefix. Workspace memory is attached to the user message instead."""
    if plan_mode:
        body = (
            "Plan mode is on. Inspect the workspace and write a plan. "
            "Do not edit files or run commands that change state. "
            "When the plan is ready, reply with the plan and do not call a write tool."
        )
    else:
        body = (
            "Use the provided tools to inspect and edit the workspace. "
            "Do not invent tool results. Inspect, then change, then verify. "
            "A written plan is not finished work. When the task is finished, reply with a "
            "short summary and do not call a tool."
        )
    text = f"You are a coding agent on {get_platform()} using {get_shell()}.\n{body}"
    if instructions:
        text += "\n\nWorkspace instructions:\n" + instructions
    return text


_CUTOFF_STEER = (
    "The reply was cut off before the tool arguments finished. Retry with a smaller change.",
    "Stopped a cut-off tool call.",
)


def _cutoff_steer(result: ChatResult) -> Optional[tuple]:
    """Reject a tool batch whose arguments were cut off or did not parse."""
    if not result.tool_calls:
        return None
    unparsed = any(
        isinstance(call.arguments, dict) and "_raw" in call.arguments for call in result.tool_calls
    )
    if result.truncated or unparsed:
        return _CUTOFF_STEER
    return None


def _task_text(session: Session, query: str) -> str:
    from clis.agent.task_memory import persist_session_memory, render_task_state

    persist_session_memory(session)
    text = render_task_state(session)
    if not text:
        return ""
    return (
        f"{text}\n\n"
        "When the task is finished, reply with a short summary and do not call a tool."
    )


def _note_tool(memory: WorkingMemory, name: str, arguments: dict) -> None:
    path = str(arguments.get("path") or "")
    if name == "read_file" and path:
        memory.add_file_read(path)
    elif (
        name in ("write_file", "edit_file", "search_replace", "insert_code", "delete_lines")
        and path
    ):
        memory.add_file_written(path)
        memory.add_known_fact(f"File {path} modified")
    memory.increment_tool(name)


def _retryable(exc: Exception) -> bool:
    text = str(exc).lower()
    if "cannot connect" in text or "connection" in text:
        return True
    if "500" in text or "502" in text or "503" in text or "504" in text:
        return True
    return False


class LocalToolLoop:
    """One user turn against a local runtime."""

    def __init__(
        self,
        config_manager: ConfigManager,
        tools: List[Tool],
        memory: Optional[WorkingMemory] = None,
        *,
        auto_approve: bool = True,
        permission_gate: Optional[PermissionGate] = None,
        followups: Optional[queue.Queue] = None,
        max_wall_seconds: Optional[float] = None,
        max_total_tokens: Optional[int] = None,
        headless_permission: str = "full",
    ):
        self.config_manager = config_manager
        self.tools = tools
        self.memory = memory if memory is not None else WorkingMemory()
        self.executor = ToolExecutor(tools)
        self.auto_approve = auto_approve
        self.permission_gate = permission_gate or PermissionGate()
        self.followups = followups if followups is not None else queue.Queue()
        self.max_wall_seconds = max_wall_seconds
        self.max_total_tokens = max_total_tokens
        self.headless_permission = headless_permission

    def run(
        self,
        session: Session,
        user_query: str,
        cancelled,
        sessions_dir,
    ) -> Generator[AgentEvent, None, None]:
        yield AgentEvent(
            type="status",
            content=format_wait_status(phase="starting"),
            meta={"phase": "starting"},
        )
        config = self.config_manager.load_llm_config()
        from clis.agent.runtime_ctl import probe_running_window
        from clis.agent.runtime_manager import RuntimeResult, iter_runtime_preload
        from clis.config.runtime_tokenizer import bind_runtime

        run_log.start_turn(
            session,
            user_query,
            auto_approve=self.auto_approve,
            provider=str(config.provider or ""),
            model=str(getattr(config.model, "name", "") or ""),
            retry_enabled=bool(config.retry.enabled),
            retry_max_attempts=int(config.retry.max_attempts),
            permission_mode=session.permission_mode,
        )
        run_outcome = "error"
        run_steps = 0

        if not os.environ.get("PYTEST_CURRENT_TEST"):
            walker = iter_runtime_preload(config, cancelled=cancelled)
            loaded = RuntimeResult(message="", argv=[], ok=True)
            try:
                while True:
                    phrase = next(walker)
                    yield AgentEvent(
                        type="status",
                        content=phrase,
                        meta={"phase": "loading"},
                    )
            except StopIteration as stop:
                if isinstance(stop.value, RuntimeResult):
                    loaded = stop.value
            if cancelled():
                run_log.finish_turn("cancelled", session, steps=0)
                yield AgentEvent(
                    type="cancelled",
                    content="Turn cancelled",
                    meta={"outcome": OUTCOME_CANCELLED},
                )
                return
            if not loaded.ok:
                run_log.finish_turn("error", session, steps=0)
                yield AgentEvent(type="error", content=loaded.message or "Runtime is not ready.")
                return

        yield AgentEvent(
            type="status",
            content=format_wait_status(phase="preparing"),
            meta={"phase": "preparing"},
        )
        bind_runtime(config)
        provider = build_local_provider(config)
        desired = resolve_desired_window(config)
        probed = None
        if isinstance(provider, LocalOpenAIProvider):
            probed = provider.probe_window()
        else:
            probed = probe_running_window(config)
        actual = resolve_actual_window(config, probed)
        if probed and probed < desired:
            yield AgentEvent(
                type="warning",
                content=(
                    f"{config.provider} context is {probed} tokens, below desired {desired}. "
                    "Relaunch with a larger context (/context 256k --restart)."
                ),
            )
        elif actual < 65536:
            yield AgentEvent(
                type="warning",
                content=(
                    f"Context window is {actual} tokens. History will compact early. "
                    "Set /context 256k for this machine."
                ),
            )

        store = ArtifactStore(sessions_dir, session.id)
        bind_workspace(
            session.cwd or "",
            artifact_dir=store.directory,
            cancelled=cancelled,
        )
        plan_mode = session.permission_mode == "plan"
        from clis.agent.task_memory import note_user_turn, observe_state

        note_user_turn(session, user_query)
        if session.task_state.compacted:
            session.task_state.inject_state = True
            session.task_state.compacted = False
        instructions = load_project_instructions(session.cwd or "")
        system_text = _system_prompt(instructions, plan_mode=plan_mode)
        _task_text(session, user_query)
        observe_state(session, when="turn_start", window=actual, packed=0)
        schemas = [tool_schema(tool) for tool in select_tools(self.tools, user_query)]
        calls = TurnCallCache()
        guard = TurnSteer()
        pending: Optional[tuple] = None
        configured = config.model.reasoning_effort or "high"
        notices_seen = set()
        todo_tool = next((tool for tool in self.tools if tool.name == "todo_write"), None)
        if todo_tool is not None:
            todo_tool.items = list(session.todos or [])

            def _save_todos(items: List[dict]) -> None:
                from clis.agent.task_memory import note_todos

                note_todos(session, items)

            todo_tool.on_change = _save_todos

        budget = resolve_turn_budget(
            config,
            max_wall_seconds=self.max_wall_seconds,
            max_total_tokens=self.max_total_tokens,
        )

        def stop_turn() -> bool:
            return bool(cancelled()) or budget.wall_expired()

        def summarize(prompt: str) -> str:
            summary_started = time.perf_counter()
            result = _chat(
                provider,
                [
                    ChatMessage(role="system", content="Summarize only. Do not call tools."),
                    ChatMessage(role="user", content=prompt),
                ],
                tools=None,
                effort="none",
                max_tokens=SUMMARY_MAX_TOKENS,
                stop=stop_turn,
            )
            run_log.note_model_call(
                result,
                (time.perf_counter() - summary_started) * 1000.0,
                attempt=1,
                purpose="compact_summary",
            )
            budget.add_usage(result.prompt_tokens, result.completion_tokens)
            return result.content or result.reasoning

        clock = {"pack_ms": 0.0, "model_ms": 0.0, "tool_ms": 0.0}
        tool_spans: List[Dict[str, Any]] = []
        occupancy = {"packed": 0, "window": actual}

        def status_event(phase: str, **extra: Any) -> AgentEvent:
            text = format_wait_status(
                phase=phase,
                packed_tokens=int(extra.get("packed_tokens", occupancy["packed"])),
                window=int(extra.get("window", occupancy["window"])),
                elapsed_s=float(extra.get("elapsed_s") or 0.0),
                prompt_read=extra.get("prompt_read"),
                prompt_total=extra.get("prompt_total"),
                tool=str(extra.get("tool") or ""),
            )
            meta = {
                "phase": phase,
                "packed_tokens": occupancy["packed"],
                "window": occupancy["window"],
            }
            meta.update(extra)
            return AgentEvent(type="status", content=text, meta=meta)

        def pack():
            started = time.perf_counter()
            report = PackReport()
            current_task = _task_text(session, user_query)
            try:
                try:
                    packed = prepare_conversation(
                        session.messages,
                        actual,
                        current_task,
                        store,
                        summarize=summarize,
                        report=report,
                    )
                except Exception as exc:
                    logger.warning("Summary compaction failed, keeping the zero-call form: %s", exc)
                    report = PackReport()
                    packed = prepare_conversation(
                        session.messages,
                        actual,
                        current_task,
                        store,
                        summarize=None,
                        report=report,
                    )
                session.adopt_active_path()
                messages = [ChatMessage(role="system", content=system_text)] + [
                    message for message in packed if message.role != "system"
                ]
                extra_notes = []
                if report.zero_call or report.full_compact:
                    session.task_state.compacted = True
                    session.task_state.inject_state = True
                    from clis.agent.task_memory import mark, observe_state

                    mark(
                        session,
                        "full_compact" if report.full_compact else "zero_call_compact",
                        user_text_kept=True,
                        state_present=True,
                    )
                    observe_state(
                        session,
                        when="compact",
                        window=actual,
                        packed=estimate_messages(messages),
                    )
                related = ""
                from clis.agent.task_memory import related_session_note

                related = related_session_note(session, user_query)
                if related:
                    extra_notes.append(related)
                noted = _with_notes(messages, user_query, self.memory, session, extra_notes)
                mentions = extract_mentions(user_query)
                if mentions:
                    note = "Mentioned files:\n" + "\n".join(mentions)
                    noted = _attach_skill_note(noted, user_query, note)
                occupancy["packed"] = estimate_messages(noted)
                run_log.note_compact(report, occupancy["packed"])
                return noted, report
            finally:
                clock["pack_ms"] += (time.perf_counter() - started) * 1000.0

        def _done(content: str, outcome: str = OUTCOME_COMPLETED) -> AgentEvent:
            meta: Dict[str, Any] = {"outcome": outcome}
            meta.update(budget.snapshot())
            if timing_enabled():
                meta.update(
                    {
                        "timing": format_turn(
                            clock["pack_ms"], clock["model_ms"], clock["tool_ms"]
                        ),
                        "pack_ms": clock["pack_ms"],
                        "model_ms": clock["model_ms"],
                        "tool_ms": clock["tool_ms"],
                        "tools": list(tool_spans),
                    }
                )
            return AgentEvent(type="done", content=content, meta=meta)

        def _cancelled_event() -> AgentEvent:
            nonlocal run_outcome
            run_outcome = OUTCOME_CANCELLED
            return AgentEvent(
                type="cancelled",
                content="Turn cancelled",
                meta={"outcome": OUTCOME_CANCELLED, **budget.snapshot()},
            )

        def _finish_incomplete(
            outcome: str, partial: str = ""
        ) -> Generator[AgentEvent, None, None]:
            nonlocal run_outcome
            run_outcome = outcome
            report = incomplete_report(outcome, session, budget, partial=partial)
            yield AgentEvent(type="warning", content=f"Turn incomplete: {outcome}")
            yield _done(report, outcome)

        def emit_notices(report: PackReport) -> Generator[AgentEvent, None, None]:
            for note in report.notices():
                key = note.split(" ", 1)[0] + note[-12:]
                if "Shortened" in note:
                    key = "micro"
                elif "Compacted older" in note:
                    key = "zero"
                elif "Rewrote older" in note:
                    key = "full"
                if key in notices_seen:
                    continue
                notices_seen.add(key)
                yield AgentEvent(type="notice", content=note)

        try:
            budget.start()
            yield status_event("packing")
            conversation, report = pack()
            from clis.agent.task_memory import observe_state

            observe_state(
                session,
                when="packed",
                window=actual,
                packed=occupancy["packed"],
            )
            yield from emit_notices(report)
            yield status_event("reading")
            limit = compact_threshold(actual)
            final = ""
            reported_prefill = False

            for step in range(MAX_ITERATIONS):
                run_steps = step + 1
                run_log.set_step(step)
                if cancelled():
                    yield _cancelled_event()
                    return
                hit = budget.limit_hit()
                if hit:
                    yield from _finish_incomplete(hit, final)
                    return
                if pending is None:
                    pending = guard.settle(step) or budget.near_limit_steer()
                if pending is not None:
                    steer_text, notice = pending
                    pending = None
                    conversation.append(ChatMessage(role="user", content=steer_text))
                    session.add_message("user", steer_text, meta={"steer": True})
                    run_log.note_steer(run_log.steer_kind(steer_text))
                    yield AgentEvent(type="warning", content=notice)
                streamed_thinking = False
                result = None
                effort = step_reasoning_effort(configured, step)
                model_started = time.perf_counter()
                occupancy["packed"] = estimate_messages(conversation)
                yield status_event("reading")
                for event in self._stream_step(
                    provider,
                    conversation,
                    schemas,
                    effort,
                    stop_turn,
                    step_max_tokens(configured, step),
                    config,
                    occupancy,
                    model_started,
                ):
                    if event.type == "result":
                        result = event.meta.get("result")
                        streamed_thinking = bool(event.meta.get("streamed_thinking"))
                        continue
                    if event.type == "thinking" and event.meta.get("stream") == "delta":
                        streamed_thinking = True
                    yield event
                model_ms = (time.perf_counter() - model_started) * 1000.0
                clock["model_ms"] += model_ms
                budget.note_step()
                if cancelled():
                    yield _cancelled_event()
                    return
                if result is None:
                    if budget.wall_expired():
                        yield from _finish_incomplete(OUTCOME_WALL_CLOCK, final)
                        return
                    run_outcome = "error"
                    yield AgentEvent(type="error", content="The model returned an empty stream.")
                    return
                run_log.note_model_call(
                    result,
                    model_ms,
                    attempt=int(getattr(self, "_run_log_attempt", 1) or 1),
                )
                budget.add_usage(result.prompt_tokens, result.completion_tokens)
                if budget.wall_expired() and result.tool_calls:
                    yield from _finish_incomplete(
                        OUTCOME_WALL_CLOCK, result.content or result.reasoning
                    )
                    return
                if result.prompt_tokens and not reported_prefill:
                    reported_prefill = True
                    logger.info(
                        "prefill tokens=%s duration_ms=%s window=%s prefill_tok_s=%s decode_tok_s=%s",
                        result.prompt_tokens,
                        result.eval_duration_ms,
                        actual,
                        result.prefill_per_second,
                        result.decode_per_second,
                    )
                rate = format_token_rate(result)
                occupancy["packed"] = estimate_messages(conversation)
                if rate:
                    yield AgentEvent(
                        type="stats",
                        content=rate,
                        meta={
                            "prompt_tokens": result.prompt_tokens,
                            "completion_tokens": result.completion_tokens,
                            "prefill_per_second": result.prefill_per_second,
                            "decode_per_second": result.decode_per_second,
                            "window": actual,
                            "packed_tokens": occupancy["packed"],
                            "occupancy": format_occupancy(occupancy["packed"], actual),
                        },
                    )
                else:
                    yield status_event("reading")
                answer = (result.content or "").strip()
                thought = (result.reasoning or "").strip()
                if thought and thought != answer and not streamed_thinking:
                    yield AgentEvent(type="thinking", content=result.reasoning)

                assistant = ChatMessage(
                    role="assistant",
                    content=result.content or "",
                    tool_calls=result.tool_calls,
                    reasoning=result.reasoning,
                )
                conversation.append(assistant)
                session.add_message(
                    "assistant",
                    result.content or "",
                    meta={
                        "reasoning": result.reasoning,
                        "tool_calls": [
                            {"id": call.id, "name": call.name, "arguments": call.arguments}
                            for call in result.tool_calls
                        ],
                    },
                )

                if not result.tool_calls:
                    answer = (result.content or result.reasoning or "").strip()
                    # The fail steer already allows a short blocker reply.
                    reminder = None if answer else guard.stop_steer()
                    if reminder is not None:
                        pending = reminder
                        continue
                    follow = _drain_followups(self.followups)
                    if follow:
                        for text in follow:
                            conversation.append(ChatMessage(role="user", content=text))
                            session.add_message("user", text)
                            from clis.agent.task_memory import note_user_turn

                            note_user_turn(session, text)
                            yield AgentEvent(type="text", content=text, meta={"role": "user"})
                        continue
                    final = result.content or result.reasoning or "Task finished."
                    from clis.agent.task_memory import complete_session, note_model_claim

                    note_model_claim(session, final)
                    if session.todos and all(
                        item.get("status") == "done" for item in session.todos
                    ):
                        complete_session(session)
                    if timing_enabled() and session.task_state.marks:
                        logger.info("memory marks %s", session.task_state.marks)
                    hint = completed_hint(session)
                    if hint:
                        final = final.rstrip() + "\n\n" + hint
                    run_outcome = OUTCOME_COMPLETED
                    yield _done(final, OUTCOME_COMPLETED)
                    return

                batch = [
                    (call.name, call.arguments if isinstance(call.arguments, dict) else {})
                    for call in result.tool_calls
                ]
                blocked = _cutoff_steer(result) or guard.before_batch(batch)
                if blocked is not None:
                    pending = blocked
                    for call in result.tool_calls:
                        if cancelled():
                            yield _cancelled_event()
                            return
                        yield AgentEvent(
                            type="tool_start",
                            content=f"Calling {call.name}",
                            meta={"tool": call.name, "params": call.arguments},
                        )
                        tool_message = ChatMessage(
                            role="tool",
                            content=blocked[0],
                            name=call.name,
                            tool_call_id=call.id,
                        )
                        conversation.append(tool_message)
                        session.add_message(
                            "tool",
                            blocked[0],
                            meta={"tool": call.name, "tool_call_id": call.id, "success": False},
                        )
                        yield AgentEvent(
                            type="tool_result",
                            content=blocked[0],
                            meta={"tool": call.name, "success": False},
                        )
                        run_log.note_tool_call(
                            call.name,
                            call.arguments if isinstance(call.arguments, dict) else {},
                            success=False,
                            blocked=True,
                        )
                    continue

                failed = False
                prepared = []
                for call in result.tool_calls:
                    if cancelled():
                        yield _cancelled_event()
                        return
                    arguments = call.arguments if isinstance(call.arguments, dict) else {}
                    if call.name == "execute_command":
                        arguments = dict(arguments)
                        timeout = arguments.get("timeout", 120)
                        try:
                            timeout = int(timeout)
                        except (TypeError, ValueError):
                            timeout = 120
                        arguments["timeout"] = budget.clamp_timeout(timeout)
                    preview = _preview_change(self.executor, call.name, arguments)
                    yield AgentEvent(
                        type="tool_start",
                        content=f"Calling {call.name}",
                        meta={"tool": call.name, "params": call.arguments, "preview": preview},
                    )
                    allowed, reason = yield from self._authorize(
                        session, call.name, arguments, preview, cancelled
                    )
                    prepared.append((call, arguments, allowed, reason, preview))

                ran = self._run_prepared(prepared, calls, cancelled)
                for call, arguments, allowed, reason, preview in prepared:
                    if cancelled() and not allowed:
                        yield _cancelled_event()
                        return
                    elapsed = 0.0
                    cached_repeat = False
                    if not allowed:
                        output, success = reason, False
                    else:
                        hint = calls.repeat_hint(call.name, arguments, self.memory)
                        if hint is not None:
                            output, success = hint, True
                            cached_repeat = True
                        else:
                            output, success, elapsed = ran.get(
                                id(call), ("tool failed", False, 0.0)
                            )
                            clock["tool_ms"] += elapsed
                            tool_spans.append({"name": call.name, "ms": elapsed})
                            calls.note(call.name, arguments, self.memory, changed=success)
                    path = str(arguments.get("path") or arguments.get("file") or "")
                    stored = output
                    artifact_id = ""
                    quality_chars = QUALITY_TOOL_TOKENS * CHARS_PER_TOKEN
                    if len(output) > quality_chars:
                        artifact_id = store.spill(output)
                        stored = titled_tool_block(
                            call.name,
                            output,
                            artifact_id=artifact_id,
                            success=success,
                            path=path,
                            max_chars=quality_chars,
                        )
                    elif path or not success:
                        stored = titled_tool_block(
                            call.name,
                            output,
                            success=success,
                            path=path,
                            max_chars=quality_chars,
                        )
                    tool_message = ChatMessage(
                        role="tool",
                        content=stored,
                        name=call.name,
                        tool_call_id=call.id,
                    )
                    conversation.append(tool_message)
                    meta = {
                        "tool": call.name,
                        "tool_call_id": call.id,
                        "success": success,
                    }
                    if path:
                        meta["path"] = path
                    if artifact_id:
                        meta["artifact_id"] = artifact_id
                        meta["original_chars"] = len(output)
                        meta["capped"] = True
                    session.add_message("tool", stored, meta=meta)
                    from clis.agent.task_memory import note_tool

                    note_tool(
                        session,
                        call.name,
                        arguments,
                        success=success,
                        output=stored,
                    )
                    yield AgentEvent(
                        type="tool_result",
                        content=stored[:4000],
                        meta={"tool": call.name, "success": success, "artifact_id": artifact_id},
                    )
                    run_log.note_tool_call(
                        call.name,
                        arguments,
                        success=success,
                        elapsed_ms=elapsed,
                        denied=not allowed,
                        deny_kind=run_log.deny_kind(reason) if not allowed else "",
                        cached_repeat=cached_repeat,
                    )
                    failed = failed or not success
                guard.after_batch(batch, failed=failed)
                occupancy["packed"] = estimate_messages(conversation)

                follow = _drain_followups(self.followups)
                for text in follow:
                    conversation.append(ChatMessage(role="user", content=text))
                    session.add_message("user", text)
                    from clis.agent.task_memory import note_user_turn

                    note_user_turn(session, text)
                    yield AgentEvent(type="text", content=text, meta={"role": "user"})

                if estimate_messages(conversation) > limit:
                    yield status_event("compacting")
                    conversation, report = pack()
                    yield from emit_notices(report)

            leftover = _drain_followups(self.followups)
            if leftover:
                yield AgentEvent(
                    type="warning",
                    content="Dropped a follow-up because the step cap was reached.",
                )
            yield from _finish_incomplete(OUTCOME_STEP_CAP, final)
        finally:
            run_log.finish_turn(run_outcome, session, steps=run_steps)
            clear_workspace()

    def _stream_step(
        self,
        provider,
        conversation,
        schemas,
        effort,
        cancelled,
        max_tokens,
        config,
        occupancy,
        started,
    ) -> Generator[AgentEvent, None, None]:
        retry = config.retry
        attempts = retry.max_attempts if retry.enabled else 1
        delay = max(0, int(retry.delay or 0))
        last_error: Optional[Exception] = None
        self._run_log_attempt = 1
        for attempt in range(max(1, attempts)):
            self._run_log_attempt = attempt + 1
            if cancelled():
                return
            try:
                yield from self._stream_once(
                    provider,
                    conversation,
                    schemas,
                    effort,
                    cancelled,
                    max_tokens,
                    config,
                    occupancy,
                    started,
                )
                return
            except Exception as exc:
                last_error = exc
                if cancelled() or not _retryable(exc) or attempt + 1 >= attempts:
                    raise
                logger.warning("Model call failed, retrying: %s", exc)
                run_log.note_model_retry(attempt + 1, exc, delay)
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if cancelled():
                        return
                    time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        if last_error is not None:
            raise last_error

    def _stream_once(
        self,
        provider,
        conversation,
        schemas,
        effort,
        cancelled,
        max_tokens,
        config,
        occupancy,
        started,
    ) -> Generator[AgentEvent, None, None]:
        pending: queue.Queue = queue.Queue()

        def reader() -> None:
            try:
                for piece in _open_stream(
                    provider,
                    conversation,
                    schemas,
                    effort,
                    cancelled,
                    max_tokens,
                ):
                    pending.put(("piece", piece))
            except Exception as exc:  # noqa: BLE001
                pending.put(("error", exc))
            finally:
                pending.put(("end", None))

        worker = threading.Thread(target=reader, name="clis-model-stream", daemon=True)
        worker.start()
        saw_token = False
        streamed_thinking = False
        announced_phase = ""
        last_wait = ""
        result = None
        headers = {}
        if getattr(config.api, "key", None):
            headers["Authorization"] = f"Bearer {config.api.key}"
        while True:
            if cancelled():
                return
            try:
                kind, payload = pending.get(timeout=POLL_SECONDS)
            except queue.Empty:
                if not saw_token:
                    extra: Dict[str, Any] = {
                        "elapsed_s": time.perf_counter() - started,
                        "packed_tokens": occupancy["packed"],
                        "window": occupancy["window"],
                    }
                    phase = "reading"
                    tool_name = ""
                    if config.provider == "strata":
                        progress = poll_strata_progress(config.api.base_url or "", headers)
                        if "prompt_read" in progress:
                            extra["prompt_read"] = progress["prompt_read"]
                        if "prompt_total" in progress:
                            extra["prompt_total"] = progress["prompt_total"]
                        live_phase = live_wait_phase(progress)
                        if live_phase:
                            phase = live_phase
                            tool_name = str(progress.get("tool") or "")
                    text = format_wait_status(
                        phase=phase,
                        packed_tokens=extra["packed_tokens"],
                        window=extra["window"],
                        elapsed_s=extra["elapsed_s"],
                        prompt_read=extra.get("prompt_read"),
                        prompt_total=extra.get("prompt_total"),
                        tool=tool_name,
                    )
                    if text != last_wait:
                        last_wait = text
                        announced_phase = phase
                        yield AgentEvent(
                            type="status",
                            content=text,
                            meta={"phase": phase, "tool": tool_name, **extra},
                        )
                continue
            if kind == "end":
                break
            if kind == "error":
                raise payload
            piece = payload
            if piece.result is not None:
                result = piece.result
                continue
            if piece.reasoning:
                saw_token = True
                streamed_thinking = True
                if announced_phase != "thinking":
                    announced_phase = "thinking"
                    yield AgentEvent(
                        type="status",
                        content="thinking",
                        meta={
                            "phase": "thinking",
                            "packed_tokens": occupancy["packed"],
                            "window": occupancy["window"],
                        },
                    )
                yield AgentEvent(
                    type="thinking",
                    content=piece.reasoning,
                    meta={"stream": "delta"},
                )
            if piece.content:
                saw_token = True
                if announced_phase != "writing":
                    announced_phase = "writing"
                    yield AgentEvent(
                        type="status",
                        content="writing",
                        meta={
                            "phase": "writing",
                            "packed_tokens": occupancy["packed"],
                            "window": occupancy["window"],
                        },
                    )
                yield AgentEvent(
                    type="text",
                    content=piece.content,
                    meta={"stream": "delta"},
                )
            if piece.seal:
                saw_token = True
                if announced_phase not in ("writing", "tool"):
                    announced_phase = "writing"
                    yield AgentEvent(
                        type="status",
                        content="writing",
                        meta={
                            "phase": "writing",
                            "packed_tokens": occupancy["packed"],
                            "window": occupancy["window"],
                        },
                    )
                yield AgentEvent(type="stream", meta={"stream": "seal"})
        yield AgentEvent(
            type="result",
            meta={"result": result, "streamed_thinking": streamed_thinking},
        )

    def _authorize(
        self,
        session: Session,
        name: str,
        arguments: dict,
        preview: str,
        cancelled,
    ) -> Generator[AgentEvent, None, tuple]:
        if plan_blocks(name, session.permission_mode):
            run_log.note_permission(name, "plan", arguments)
            return False, "Plan mode is on. Confirm the plan before editing or running commands."
        if name == "execute_command":
            blocked = _blacklist_hit(self.config_manager, str(arguments.get("command") or ""))
            if blocked:
                run_log.note_permission(name, "blacklist", arguments)
                return False, blocked
        denied = headless_denial(
            self.headless_permission,
            name,
            arguments,
            session.cwd or "",
        )
        if denied:
            run_log.note_permission(name, "deny", arguments)
            return False, denied
        if not needs_confirmation(
            name,
            session.permission_mode,
            auto_approve=self.auto_approve,
            session_allowed=self.permission_gate.session_allowed,
        ):
            if name in ("write_file", "edit_file", "execute_command"):
                run_log.note_permission(name, "auto", arguments)
            return True, ""
        self.permission_gate.reset_turn()
        yield AgentEvent(
            type="status",
            content="confirm",
            meta={"phase": "confirm"},
        )
        yield AgentEvent(
            type="permission",
            content=permission_prompt(name, arguments),
            meta={"tool": name, "params": arguments, "preview": preview},
        )
        decision = self.permission_gate.wait(cancelled)
        run_log.note_permission(name, decision or "deny", arguments)
        if decision == "allow_session":
            self.permission_gate.session_allowed.add(name)
            return True, ""
        if decision == "allow_once":
            return True, ""
        return False, "The user refused this operation."

    def _run_prepared(self, prepared, calls: TurnCallCache, cancelled) -> Dict[int, tuple]:
        runnable = []
        for call, arguments, allowed, _reason, _preview in prepared:
            if not allowed:
                continue
            if calls.repeat_hint(call.name, arguments, self.memory) is not None:
                continue
            runnable.append((call, arguments))
        results: Dict[int, tuple] = {}
        parallel = len(runnable) > 1 and all(
            call.name in _PARALLEL_READONLY for call, _arguments in runnable
        )
        if parallel:

            def one(item):
                call, _arguments = item
                started = time.perf_counter()
                output, success = self._execute(call)
                elapsed = (time.perf_counter() - started) * 1000.0
                return id(call), (output, success, elapsed)

            with ThreadPoolExecutor(max_workers=min(4, len(runnable))) as pool:
                for key, value in pool.map(one, runnable):
                    results[key] = value
            return results
        for call, _arguments in runnable:
            if cancelled():
                break
            started = time.perf_counter()
            output, success = self._execute(call)
            elapsed = (time.perf_counter() - started) * 1000.0
            results[id(call)] = (output, success, elapsed)
        return results

    def _execute(self, call: ToolCall) -> tuple:
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        from clis.agent.sensors import append_edit_sensor, capture_edit_baseline

        baseline = capture_edit_baseline(call.name, arguments)
        try:
            result = self.executor.execute(call.name, arguments)
        except Exception as exc:
            return str(exc), False
        self._note(call.name, arguments)
        text = result.output or ""
        if result.error and not result.success:
            text = result.error if not text else f"{text}\n{result.error}"
        if result.success:
            text = append_edit_sensor(text, call.name, arguments, baseline)
        return text or ("ok" if result.success else "tool failed"), bool(result.success)

    def _note(self, name: str, arguments: dict) -> None:
        _note_tool(self.memory, name, arguments)


def _drain_followups(followups: queue.Queue) -> List[str]:
    items: List[str] = []
    while True:
        try:
            text = followups.get_nowait()
        except queue.Empty:
            break
        if isinstance(text, str) and text.strip():
            items.append(text.strip())
    return items


def _blacklist_hit(config_manager: ConfigManager, command: str) -> str:
    if not command.strip():
        return ""
    try:
        from clis.safety.blacklist import BlacklistChecker

        blocked, pattern = BlacklistChecker(config_manager).check(command)
    except Exception as exc:
        logger.warning("Blacklist check failed: %s", exc)
        return f"Command blocked: safety check failed: {exc}"
    if blocked:
        return f"Command blocked by safety policy: {pattern}"
    return ""


def _line_change_counts(original: str, modified: str) -> Tuple[int, int]:
    """Return added and removed line counts for a short preview header."""
    lines_added = modified.count("\n") - original.count("\n")
    if lines_added == 0:
        changed = sum(
            1 for old, new in zip(original.splitlines(), modified.splitlines()) if old != new
        )
        return changed, changed
    return max(0, lines_added), abs(min(0, lines_added))


def _preview_text(added: int, removed: int, diff: str) -> str:
    """Join a one-line change count with the compact diff."""
    header = f"+{added} -{removed}"
    body = (diff or "").strip()
    if not body:
        return header
    return f"{header}\n{body}"


def _preview_change(executor: ToolExecutor, name: str, arguments: dict) -> str:
    """Build a diff preview without writing."""
    try:
        if name == "edit_file":
            args = dict(arguments)
            args["dry_run"] = True
            result = executor.execute(name, args)
            if not result.success:
                return result.error or result.output or ""
            meta = result.metadata or {}
            diff = str(meta.get("diff") or "")
            added = meta.get("lines_added")
            removed = meta.get("lines_removed")
            if isinstance(added, int) and isinstance(removed, int) and diff:
                return _preview_text(added, removed, diff)
            return result.output or ""
        if name == "write_file":
            from clis.tools.filesystem.edit_file import _compact_diff
            from clis.tools.workspace import resolve_path

            path = str(arguments.get("path") or "")
            content = str(arguments.get("content") or "")
            mode = str(arguments.get("mode") or "write")
            target = resolve_path(path) if path else None
            original = ""
            if target is not None and target.is_file():
                original = target.read_text(encoding="utf-8")
            modified = original + content if mode == "append" else content
            added, removed = _line_change_counts(original, modified)
            return _preview_text(added, removed, _compact_diff(original, modified, path or "file"))
    except Exception as exc:
        return f"Preview unavailable: {exc}"
    return ""


def _update_task_steps(session: Session, items: List[dict]) -> None:
    from clis.agent.task_memory import note_todos

    note_todos(session, items)
