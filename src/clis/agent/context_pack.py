"""Three-tier context compaction for a long local window.

Tier 1 drops old tool bodies to stubs (the bytes live in an artifact file).
Tier 2 rebuilds older turns from the task file plus verbatim user text.
Tier 3 asks the model for a nine-section summary only after the first two
tiers are still over the threshold. Recent messages stay raw.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Sequence

from clis.agent.providers.chat_types import ChatMessage, ToolCall
from clis.config.context_budget import (
    CHARS_PER_TOKEN,
    QUALITY_TOOL_TOKENS,
    compact_threshold,
    count_tokens,
)
from clis.session.models import Message
from clis.session.transcript import head_tail

logger = logging.getLogger(__name__)

KEEP_RECENT_TOOL_BODIES = 3
TOOL_STUB_CHARS = 1500
TAIL_MESSAGES = 6


@dataclass
class PackReport:
    """What one packing pass changed."""

    microcompacted: int = 0
    zero_call: bool = False
    full_compact: bool = False

    def notices(self) -> List[str]:
        notes: List[str] = []
        if self.microcompacted:
            noun = "result" if self.microcompacted == 1 else "results"
            notes.append(f"Shortened {self.microcompacted} older tool {noun}.")
        if self.zero_call and not self.full_compact:
            notes.append("Compacted older turns. Recent messages stay intact.")
        if self.full_compact:
            notes.append("Rewrote older history into a summary.")
        return notes

SUMMARIZE = Callable[[str], str]

NINE_SECTION_PROMPT = """Your task is to write a detailed summary of the conversation so work can continue without losing the user's intent.

Use these sections:
1. Primary Request and Intent
2. Key Technical Concepts
3. Files and Code Sections
4. Errors and Fixes
5. Problem Solving
6. All user messages
7. Pending Tasks
8. Current Work
9. Optional Next Step

Section 6 must repeat every user message given below, verbatim. Section 9 must quote the most recent user request. Do not call tools. Do not drop constraints or corrections the user stated.
"""


class ArtifactStore:
    """Full tool output saved beside the session, outside the prompt."""

    def __init__(self, root: Path, session_id: str):
        safe = "".join(char for char in session_id if char.isalnum() or char in "-_")
        self.directory = root / safe / "artifacts"

    def spill(self, text: str) -> str:
        self.directory.mkdir(parents=True, exist_ok=True)
        artifact_id = uuid.uuid4().hex[:12]
        (self.directory / f"{artifact_id}.txt").write_text(text, encoding="utf-8")
        return artifact_id

    def read(self, artifact_id: str) -> str:
        path = self.directory / f"{artifact_id}.txt"
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8")


def estimate_messages(messages: Sequence[ChatMessage]) -> int:
    from clis.config.runtime_tokenizer import runtime_count
    from clis.native import count_texts, tokenizer_loaded

    if tokenizer_loaded():
        texts: List[str] = []
        for message in messages:
            texts.append(message.content or "")
            texts.append(message.reasoning or "")
            for call in message.tool_calls:
                texts.append(call.name + str(call.arguments))
        counted = count_texts(texts)
        if counted is not None and len(counted) == len(texts):
            return sum(counted)

    total = 0
    for message in messages:
        total += count_tokens(message.content, empty_floor=1)
        total += count_tokens(message.reasoning, empty_floor=0)
        for call in message.tool_calls:
            piece = call.name + str(call.arguments)
            counted = runtime_count(piece)
            if counted is not None:
                total += counted
            else:
                total += max(1, len(piece)) // CHARS_PER_TOKEN
    return total


def keep_latest_reasoning(messages: List[ChatMessage]) -> None:
    """Drop thinking on every assistant message except the newest one.

    The live tool loop does not call this. Stripping an older trace changes
    the cached prefix, so the next thinking token waits on a full reread.
    The session store keeps the full trace either way.
    """
    latest = None
    for message in messages:
        if message.role == "assistant":
            latest = message
    if latest is None:
        return
    for message in messages:
        if message.role == "assistant" and message is not latest:
            message.reasoning = ""


def titled_tool_block(
    tool_name: str,
    content: str,
    artifact_id: str = "",
    success: Optional[bool] = None,
    path: str = "",
    max_chars: int = 2000,
) -> str:
    """Titled evidence. The indexer can land on the header instead of a log wall."""
    title = f"[tool {tool_name}]"
    if success is not None:
        title += f" success={str(success).lower()}"
    if path:
        title += f" path={path}"
    if artifact_id:
        title += f" artifact={artifact_id}"
        title += f" read=artifact:{artifact_id}"
    body = head_tail(content, max_chars=max_chars)
    return f"{title}\n{body}"


def evidence_block(tool_name: str, content: str, artifact_id: str) -> str:
    """Short stub used after a tool result ages out of the recent window."""
    return titled_tool_block(tool_name, content, artifact_id=artifact_id, max_chars=2000)


def _message_payload(message: Message) -> Dict[str, Any]:
    """Fields the native packer needs. Tool-call text stays in Python."""
    meta = message.meta or {}
    success = meta.get("success")
    if not isinstance(success, bool):
        success = None
    return {
        "role": message.role,
        "content": message.content,
        "name": str(meta.get("tool") or ""),
        "stub": bool(meta.get("stub")),
        "path": str(meta.get("path") or ""),
        "success": success,
    }


def _title(tool_name: str, artifact_id: str, success: Optional[bool], path: str) -> str:
    title = f"[tool {tool_name}]"
    if success is not None:
        title += f" success={str(success).lower()}"
    if path:
        title += f" path={path}"
    if artifact_id:
        title += f" artifact={artifact_id}"
        title += f" read=artifact:{artifact_id}"
    return title


def _apply_micro_action(message: Message, store: ArtifactStore, action: Dict[str, Any]) -> None:
    original = message.content
    artifact_id = store.spill(original)
    success = action.get("success")
    if not isinstance(success, bool):
        success = None
    message.meta = dict(message.meta)
    message.meta["artifact_id"] = artifact_id
    message.meta["original_chars"] = len(original)
    if action.get("recent"):
        message.meta["capped"] = True
    else:
        message.meta["stub"] = True
    tool_name = str(action.get("tool_name") or "tool")
    path = str(action.get("path") or "")
    message.content = f"{_title(tool_name, artifact_id, success, path)}\n{action.get('body') or ''}"


def _apply_chat_sequence(messages: Sequence[ChatMessage], sequence: Sequence[Dict[str, Any]]) -> List[ChatMessage]:
    out: List[ChatMessage] = []
    for step in sequence:
        if step.get("kind") == "copy":
            out.append(messages[int(step["index"])])
        else:
            out.append(ChatMessage(role="assistant", content=str(step.get("content") or "")))
    return out


def _apply_message_sequence(messages: Sequence[Message], sequence: Sequence[Dict[str, Any]]) -> List[ChatMessage]:
    out: List[ChatMessage] = []
    for step in sequence:
        if step.get("kind") == "copy":
            out.extend(session_to_chat([messages[int(step["index"])]]))
        else:
            out.append(ChatMessage(role="assistant", content=str(step.get("content") or "")))
    return out


def microcompact_messages(messages: List[Message], store: ArtifactStore) -> int:
    """Cap or stub tool messages. User messages are not modified.

    The most recent tool results stay as titled blocks up to the quality cap.
    Older long results become short stubs. The full text is on disk either way.
    """
    from clis.native import plan_microcompact

    quality_chars = QUALITY_TOOL_TOKENS * CHARS_PER_TOKEN
    planned = None
    try:
        planned = plan_microcompact(
            [_message_payload(message) for message in messages],
            quality_chars,
            KEEP_RECENT_TOOL_BODIES,
            TOOL_STUB_CHARS,
        )
    except Exception:
        logger.warning("Native microcompact failed", exc_info=True)
        planned = None
    if planned is not None:
        for action in planned:
            _apply_micro_action(messages[int(action["index"])], store, action)
        return len(planned)
    return _microcompact_python(messages, store)


def _microcompact_python(messages: List[Message], store: ArtifactStore) -> int:
    """Python fallback for :func:`microcompact_messages`."""
    quality_chars = QUALITY_TOOL_TOKENS * CHARS_PER_TOKEN
    tool_indexes = [index for index, message in enumerate(messages) if message.role == "tool"]
    keep = set(tool_indexes[-KEEP_RECENT_TOOL_BODIES:])
    compacted = 0
    for index, message in enumerate(messages):
        if message.role != "tool":
            continue
        if message.meta.get("stub"):
            continue
        recent = index in keep
        if recent and len(message.content) <= quality_chars:
            continue
        if not recent and len(message.content) < TOOL_STUB_CHARS:
            continue
        tool_name = str(message.meta.get("tool") or "tool")
        path = str(message.meta.get("path") or "")
        success = message.meta.get("success")
        if not isinstance(success, bool):
            success = None
        artifact_id = store.spill(message.content)
        original = message.content
        message.meta = dict(message.meta)
        message.meta["artifact_id"] = artifact_id
        message.meta["original_chars"] = len(original)
        if recent:
            message.meta["capped"] = True
            message.content = titled_tool_block(
                tool_name,
                original,
                artifact_id=artifact_id,
                success=success,
                path=path,
                max_chars=quality_chars,
            )
        else:
            message.meta["stub"] = True
            message.content = titled_tool_block(
                tool_name,
                original,
                artifact_id=artifact_id,
                success=success,
                path=path,
                max_chars=2000,
            )
        compacted += 1
    return compacted


def session_to_chat(messages: Sequence[Message]) -> List[ChatMessage]:
    converted: List[ChatMessage] = []
    for message in messages:
        meta = message.meta or {}
        calls: List[ToolCall] = []
        for raw in meta.get("tool_calls") or []:
            if not isinstance(raw, dict):
                continue
            arguments = raw.get("arguments") or {}
            if not isinstance(arguments, dict):
                arguments = {"_raw": arguments}
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or ""),
                    name=str(raw.get("name") or ""),
                    arguments=arguments,
                )
            )
        converted.append(
            ChatMessage(
                role=message.role,
                content=message.content,
                tool_calls=calls,
                tool_call_id=str(meta.get("tool_call_id") or ""),
                name=str(meta.get("tool") or ""),
                reasoning=str(meta.get("reasoning") or ""),
            )
        )
    return converted


def chat_to_messages(messages: Sequence[ChatMessage]) -> List[Message]:
    stored: List[Message] = []
    for message in messages:
        meta = {}
        if message.reasoning:
            meta["reasoning"] = message.reasoning
        if message.name:
            meta["tool"] = message.name
        if message.tool_call_id:
            meta["tool_call_id"] = message.tool_call_id
        if message.tool_calls:
            meta["tool_calls"] = [
                {"id": call.id, "name": call.name, "arguments": call.arguments}
                for call in message.tool_calls
            ]
        stored.append(Message(role=message.role, content=message.content, meta=meta))  # type: ignore[arg-type]
    return stored


def _user_texts(messages: Sequence[ChatMessage]) -> List[str]:
    return [message.content.strip() for message in messages if message.role == "user" and message.content.strip()]


def zero_call_compact(messages: List[ChatMessage], task_text: str) -> List[ChatMessage]:
    """Replace older turns with the task file and verbatim user messages."""
    from clis.native import zero_call_compact as native_zero_call

    try:
        sequence = native_zero_call(
            [{"role": message.role, "content": message.content} for message in messages],
            task_text,
            TAIL_MESSAGES,
        )
    except Exception:
        logger.warning("Native zero-call compact failed", exc_info=True)
        sequence = None
    if sequence is not None:
        return _apply_chat_sequence(messages, sequence)
    return _zero_call_python(messages, task_text)


def _zero_call_python(messages: List[ChatMessage], task_text: str) -> List[ChatMessage]:
    """Python fallback for :func:`zero_call_compact`."""
    system = [message for message in messages if message.role == "system"]
    rest = [message for message in messages if message.role != "system"]
    if len(rest) <= TAIL_MESSAGES:
        return messages
    head = rest[:-TAIL_MESSAGES]
    tail = rest[-TAIL_MESSAGES:]
    users = _user_texts(head)
    if not users and not task_text.strip():
        return messages
    lines = [
        "Session memory (older turns compacted without a model call).",
        "User messages below are copied verbatim.",
        "",
    ]
    if task_text.strip():
        lines.append(task_text.strip())
        lines.append("")
    lines.append("6. All user messages:")
    for text in users:
        lines.append(text)
        lines.append("---")
    summary = ChatMessage(role="assistant", content="\n".join(lines).strip())
    return system + [summary] + tail


def ensure_user_section(summary: str, user_texts: Sequence[str]) -> str:
    """Append any user message the model failed to repeat."""
    missing = [text for text in user_texts if text and text not in summary]
    if not missing:
        return summary
    block = "\n".join(missing)
    return summary.rstrip() + "\n\n6. All user messages:\n" + block


def _render_for_summary(messages: Sequence[ChatMessage]) -> str:
    lines: List[str] = []
    for message in messages:
        body = message.content.strip()
        if message.role != "user":
            body = head_tail(body, max_chars=4000)
        lines.append(f"{message.role.upper()}: {body}")
    return "\n".join(lines)


def full_compact(messages: List[ChatMessage], summarize: SUMMARIZE) -> List[ChatMessage]:
    """One structured summary. The newest messages stay outside it."""
    system = [message for message in messages if message.role == "system"]
    rest = [message for message in messages if message.role != "system"]
    if len(rest) <= TAIL_MESSAGES:
        return messages
    head = rest[:-TAIL_MESSAGES]
    tail = rest[-TAIL_MESSAGES:]
    users = _user_texts(head)
    prompt = (
        NINE_SECTION_PROMPT
        + "\n\nUser messages that must appear verbatim in section 6:\n"
        + "\n---\n".join(users)
        + "\n\nConversation:\n"
        + _render_for_summary(head)
    )
    summary = ensure_user_section(summarize(prompt), users)
    return system + [ChatMessage(role="assistant", content=summary)] + tail


def prepare_conversation(
    session_messages: List[Message],
    actual_window: int,
    task_text: str,
    store: ArtifactStore,
    summarize: Optional[SUMMARIZE] = None,
    report: Optional[PackReport] = None,
) -> List[ChatMessage]:
    """Microcompact, then compact further only when the estimate crosses the line.

    ``session_messages`` is mutated in place when history is replaced.
    """
    from clis.native import local_stage

    stage = None
    try:
        stage = local_stage(
            [_message_payload(message) for message in session_messages],
            task_text,
            TAIL_MESSAGES,
            QUALITY_TOOL_TOKENS * CHARS_PER_TOKEN,
            KEEP_RECENT_TOOL_BODIES,
            TOOL_STUB_CHARS,
        )
    except Exception:
        logger.warning("Native context pack failed", exc_info=True)
        stage = None
    if stage is None:
        return _prepare_python(
            session_messages, actual_window, task_text, store, summarize, report
        )

    for action in stage["actions"]:
        _apply_micro_action(session_messages[int(action["index"])], store, action)
    if report is not None:
        report.microcompacted = len(stage["actions"])
    chat = session_to_chat(session_messages)
    limit = compact_threshold(actual_window)
    if estimate_messages(chat) <= limit:
        return chat

    user_texts = _user_texts(chat)
    chat = _apply_message_sequence(session_messages, stage["sequence"])
    if report is not None:
        report.zero_call = True
    if estimate_messages(chat) <= limit or summarize is None:
        session_messages[:] = chat_to_messages(chat)
        return chat

    chat = full_compact(chat, summarize)
    chat = _pin_user_texts(chat, user_texts)
    session_messages[:] = chat_to_messages(chat)
    if report is not None:
        report.full_compact = True
    return chat


def _prepare_python(
    session_messages: List[Message],
    actual_window: int,
    task_text: str,
    store: ArtifactStore,
    summarize: Optional[SUMMARIZE] = None,
    report: Optional[PackReport] = None,
) -> List[ChatMessage]:
    """Python fallback for :func:`prepare_conversation`."""
    compacted = microcompact_messages(session_messages, store)
    if report is not None:
        report.microcompacted = compacted
    chat = session_to_chat(session_messages)
    limit = compact_threshold(actual_window)
    if estimate_messages(chat) <= limit:
        return chat

    # Captured before zero-call folds user turns into an assistant summary.
    user_texts = _user_texts(chat)
    chat = zero_call_compact(chat, task_text)
    if report is not None:
        report.zero_call = True
    if estimate_messages(chat) <= limit or summarize is None:
        session_messages[:] = chat_to_messages(chat)
        return chat

    chat = full_compact(chat, summarize)
    chat = _pin_user_texts(chat, user_texts)
    session_messages[:] = chat_to_messages(chat)
    if report is not None:
        report.full_compact = True
    return chat


def _pin_user_texts(messages: List[ChatMessage], user_texts: Sequence[str]) -> List[ChatMessage]:
    """Keep every user message in the summary even if the model omitted it."""
    pinned: List[ChatMessage] = []
    placed = False
    for message in messages:
        if not placed and message.role == "assistant":
            pinned.append(
                ChatMessage(
                    role="assistant",
                    content=ensure_user_section(message.content, user_texts),
                    reasoning=message.reasoning,
                )
            )
            placed = True
            continue
        pinned.append(message)
    return pinned
