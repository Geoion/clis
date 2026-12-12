"""Native tool loop for Ollama, Strata, and Unsloth.

The system prompt stays short and fixed for the whole turn. Tool schemas are
a small candidate set, not the full catalog. Only the latest thinking trace
is sent back, so the model keeps the current step without re-reading older ones.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Generator, List, Optional

from clis.agent.context_pack import (
    ArtifactStore,
    keep_latest_reasoning,
    prepare_conversation,
    titled_tool_block,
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
    step_reasoning_effort,
)
from clis.session.models import Session
from clis.skills import note_for_query
from clis.tools.base import Tool, ToolExecutor
from clis.utils.platform import get_clis_dir, get_platform, get_shell

logger = logging.getLogger(__name__)

MAX_TOOLS = 8
MAX_ITERATIONS = 12

_CORE = ("read_file", "grep", "edit_file", "write_file", "list_files", "execute_command")
# Parameters published to the model. Extra fields stay on the tool, but they
# are duplicates of these or only inflate the schema.
_PUBLISHED = {
    "read_file": ("path", "max_lines", "chunk_index"),
    "grep": ("pattern", "path", "regex", "file_pattern", "max_results"),
    "edit_file": ("path", "old_content", "new_content"),
    "write_file": ("path", "content", "mode"),
    "list_files": ("path", "pattern", "recursive"),
    "execute_command": ("command", "working_directory"),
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
        return (
            f"Already ran {name} with these arguments this turn. "
            "Use the earlier tool result."
        )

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


def _chat(
    provider: Any,
    messages: List[ChatMessage],
    tools: Optional[List[dict]],
    effort: str,
    max_tokens: Optional[int] = None,
) -> ChatResult:
    """One model call. Older thinking traces are removed from this payload only."""
    keep_latest_reasoning(messages)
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


def _open_stream(provider: Any, messages: List[ChatMessage], tools: Optional[List[dict]], effort: str, stop):
    """Stream one model call. The last piece carries the assembled result."""
    keep_latest_reasoning(messages)
    if isinstance(provider, LocalOpenAIProvider):
        return provider.chat_stream(
            messages,
            tools=tools,
            reasoning_effort=effort,
            stop=stop,
        )
    return provider.chat_stream(
        messages,
        tools=tools,
        think=ollama_think_value(effort),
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
    published = {
        name: _brief_property(properties[name])
        for name in names
        if name in properties
    }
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


def _system_prompt(memory: WorkingMemory) -> str:
    return (
        f"You are a coding agent on {get_platform()} using {get_shell()}.\n"
        "Use the provided tools to inspect and edit the workspace. "
        "Do not invent tool results. When the task is finished, reply with a "
        "short summary and do not call a tool.\n\n"
        f"{_brief_memory(memory)}"
    )


def _task_text(session: Session, query: str) -> str:
    from clis.agent.episodic_memory import EpisodicMemory

    memory = EpisodicMemory(session.id, memory_dir=str(get_clis_dir() / "task_memory"))
    memory.load_or_create(query)
    return memory.inject_to_prompt(include_log=False)


def _note_tool(memory: WorkingMemory, name: str, arguments: dict) -> None:
    path = str(arguments.get("path") or "")
    if name == "read_file" and path:
        memory.add_file_read(path)
    elif name in ("write_file", "edit_file", "search_replace", "insert_code", "delete_lines") and path:
        memory.add_file_written(path)
        memory.add_known_fact(f"File {path} modified")
    memory.increment_tool(name)


class LocalToolLoop:
    """One user turn against a local runtime."""

    def __init__(
        self,
        config_manager: ConfigManager,
        tools: List[Tool],
        memory: Optional[WorkingMemory] = None,
    ):
        self.config_manager = config_manager
        self.tools = tools
        self.memory = memory if memory is not None else WorkingMemory()
        self.executor = ToolExecutor(tools)

    def run(
        self,
        session: Session,
        user_query: str,
        cancelled,
        sessions_dir,
    ) -> Generator[AgentEvent, None, None]:
        config = self.config_manager.load_llm_config()
        provider = build_local_provider(config)
        desired = resolve_desired_window(config)
        probed = None
        if isinstance(provider, LocalOpenAIProvider):
            probed = provider.probe_window()
        actual = desired if config.provider == "ollama" else resolve_actual_window(config, probed)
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
        system_text = _system_prompt(self.memory)
        task_text = _task_text(session, user_query)
        schemas = [tool_schema(tool) for tool in select_tools(self.tools, user_query)]
        calls = TurnCallCache()
        configured = config.model.reasoning_effort or "high"

        def summarize(prompt: str) -> str:
            result = _chat(
                provider,
                [
                    ChatMessage(role="system", content="Summarize only. Do not call tools."),
                    ChatMessage(role="user", content=prompt),
                ],
                tools=None,
                effort="none",
                max_tokens=SUMMARY_MAX_TOKENS,
            )
            return result.content or result.reasoning

        def pack():
            try:
                packed = prepare_conversation(
                    session.messages,
                    actual,
                    task_text,
                    store,
                    summarize=summarize,
                )
            except Exception as exc:
                logger.warning("Summary compaction failed, keeping the zero-call form: %s", exc)
                packed = prepare_conversation(
                    session.messages,
                    actual,
                    task_text,
                    store,
                    summarize=None,
                )
            messages = [ChatMessage(role="system", content=system_text)] + [
                message for message in packed if message.role != "system"
            ]
            return _attach_skill_note(messages, user_query, note_for_query(user_query))

        conversation = pack()
        limit = compact_threshold(actual)
        final = ""
        reported_prefill = False

        for step in range(MAX_ITERATIONS):
            if cancelled():
                yield AgentEvent(type="cancelled", content="Turn cancelled")
                return
            streamed_thinking = False
            result = None
            for piece in _open_stream(
                provider,
                conversation,
                schemas,
                step_reasoning_effort(configured, step),
                cancelled,
            ):
                if piece.result is not None:
                    result = piece.result
                    continue
                if piece.reasoning:
                    streamed_thinking = True
                    yield AgentEvent(
                        type="thinking",
                        content=piece.reasoning,
                        meta={"stream": "delta"},
                    )
                if piece.content:
                    yield AgentEvent(
                        type="text",
                        content=piece.content,
                        meta={"stream": "delta"},
                    )
                if piece.seal:
                    yield AgentEvent(type="stream", meta={"stream": "seal"})
            if cancelled():
                yield AgentEvent(type="cancelled", content="Turn cancelled")
                return
            if result is None:
                yield AgentEvent(type="error", content="The model returned an empty stream.")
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
                    },
                )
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
                final = result.content or result.reasoning or "Task finished."
                yield AgentEvent(type="done", content=final)
                return

            for call in result.tool_calls:
                if cancelled():
                    yield AgentEvent(type="cancelled", content="Turn cancelled")
                    return
                yield AgentEvent(
                    type="tool_start",
                    content=f"Calling {call.name}",
                    meta={"tool": call.name, "params": call.arguments},
                )
                arguments = call.arguments if isinstance(call.arguments, dict) else {}
                hint = calls.repeat_hint(call.name, arguments, self.memory)
                if hint is not None:
                    output, success = hint, True
                else:
                    output, success = self._execute(call)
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
                yield AgentEvent(
                    type="tool_result",
                    content=stored[:4000],
                    meta={"tool": call.name, "success": success, "artifact_id": artifact_id},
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

            from clis.agent.context_pack import estimate_messages

            if estimate_messages(conversation) > limit:
                conversation = pack()

        final = final or "Stopped after the iteration limit."
        yield AgentEvent(type="done", content=final)

    def _execute(self, call: ToolCall) -> tuple:
        arguments = call.arguments if isinstance(call.arguments, dict) else {}
        try:
            result = self.executor.execute(call.name, arguments)
        except Exception as exc:
            return str(exc), False
        self._note(call.name, arguments)
        text = result.output or ""
        if result.error and not result.success:
            text = result.error if not text else f"{text}\n{result.error}"
        return text or ("ok" if result.success else "tool failed"), bool(result.success)

    def _note(self, name: str, arguments: dict) -> None:
        _note_tool(self.memory, name, arguments)
