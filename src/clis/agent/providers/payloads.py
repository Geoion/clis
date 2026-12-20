"""Request and response shapes for the local runtimes.

Ollama's native ``/api/chat`` is the only place ``num_ctx`` is honored.
Strata and Unsloth speak OpenAI chat completions and do not take ``num_ctx``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from clis.agent.providers.chat_types import ChatMessage, ChatResult, ToolCall


def decode_utf8_line(line: Any) -> str:
    """Decode one HTTP stream line as UTF-8.

    ``requests.iter_lines(decode_unicode=True)`` uses ``Response.encoding``.
    Servers that omit charset (common for ``text/event-stream``) fall back to
    ISO-8859-1, so Chinese UTF-8 becomes mojibake. Pass the raw bytes from
    ``iter_lines()`` instead.
    """
    if line is None:
        return ""
    if isinstance(line, bytes):
        return line.decode("utf-8")
    if isinstance(line, str):
        return line
    return str(line)


def _arguments(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {"_raw": raw}
        if isinstance(parsed, dict):
            return parsed
    return {}


def ollama_messages(messages: List[ChatMessage]) -> List[Dict[str, Any]]:
    """Translate neutral messages into Ollama chat messages."""
    payload: List[Dict[str, Any]] = []
    for message in messages:
        item: Dict[str, Any] = {"role": message.role, "content": message.content or ""}
        if message.reasoning:
            item["thinking"] = message.reasoning
        if message.role == "tool" and message.name:
            item["tool_name"] = message.name
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "function": {
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                }
                for call in message.tool_calls
            ]
        payload.append(item)
    return payload


def ollama_chat_payload(
    model: str,
    messages: List[ChatMessage],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    temperature: float = 1.0,
    top_p: Optional[float] = None,
    top_k: Optional[int] = None,
    presence_penalty: Optional[float] = None,
    min_p: float = 0.0,
    num_predict: int = 8192,
    num_ctx: Optional[int] = None,
    think: Optional[Any] = None,
    keep_alive: str = "30m",
) -> Dict[str, Any]:
    """Build an Ollama ``/api/chat`` body. ``num_ctx`` is omitted when unset.

    ``think`` is false, or a level string such as ``low``. ``presence_penalty``
    is sent even when it is zero so the sampling card is complete. ``min_p``
    is always sent, including zero, so a server default cannot trim thinking.
    """
    options: Dict[str, Any] = {
        "temperature": temperature,
        "num_predict": num_predict,
        "min_p": min_p,
    }
    if top_p is not None:
        options["top_p"] = top_p
    if top_k is not None:
        options["top_k"] = top_k
    if presence_penalty is not None:
        options["presence_penalty"] = presence_penalty
    if num_ctx is not None and num_ctx > 0:
        options["num_ctx"] = num_ctx
    body: Dict[str, Any] = {
        "model": model,
        "messages": ollama_messages(messages),
        "stream": False,
        "options": options,
        "keep_alive": keep_alive,
    }
    if tools:
        body["tools"] = tools
    if think is not None:
        body["think"] = think
    return body


def openai_messages(messages: List[ChatMessage]) -> List[Dict[str, Any]]:
    """Translate neutral messages into OpenAI chat messages."""
    payload: List[Dict[str, Any]] = []
    for message in messages:
        item: Dict[str, Any] = {"role": message.role, "content": message.content or ""}
        if message.reasoning and message.role == "assistant":
            item["reasoning_content"] = message.reasoning
        if message.role == "tool":
            if message.tool_call_id:
                item["tool_call_id"] = message.tool_call_id
            if message.name:
                item["name"] = message.name
        if message.tool_calls:
            item["tool_calls"] = [
                {
                    "id": call.id or f"call_{index}",
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments, ensure_ascii=False),
                    },
                }
                for index, call in enumerate(message.tool_calls, start=1)
            ]
        payload.append(item)
    return payload


# A stable first character of the first user message. Strata checkpoints a
# shared prefix only when the boundary sits before the text that changes.
_STRATA_PREFIX_MARK = "\n"


def apply_strata_prefix(
    messages: List[ChatMessage],
) -> tuple[List[ChatMessage], Optional[Dict[str, int]]]:
    """Pin the tool prompt so a new question does not reread it.

    Strata's turn checkpoint sits at the last turn token. A coding prompt is
    shorter than the message-boundary checkpoint (8192 tokens), so a new user
    message used to miss the cache and the first thinking token waited on a
    full read of the tool schemas. The mark is added on a copy. The session
    transcript stays as the user typed it.
    """
    index = next((i for i, message in enumerate(messages) if message.role == "user"), None)
    if index is None:
        return messages, None
    current = messages[index]
    content = current.content or ""
    if not content.startswith(_STRATA_PREFIX_MARK):
        content = _STRATA_PREFIX_MARK + content
        current = ChatMessage(
            role=current.role,
            content=content,
            tool_calls=list(current.tool_calls),
            tool_call_id=current.tool_call_id,
            name=current.name,
            reasoning=current.reasoning,
        )
        messages = list(messages)
        messages[index] = current
    if len(content) < 2:
        return messages, None
    return messages, {"message": index, "chars": len(_STRATA_PREFIX_MARK)}


def openai_chat_payload(
    model: str,
    messages: List[ChatMessage],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    temperature: float = 1.0,
    top_p: Optional[float] = None,
    top_k: Optional[int] = None,
    presence_penalty: Optional[float] = None,
    min_p: float = 0.0,
    max_tokens: int = 8192,
    reasoning_effort: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a ``/v1/chat/completions`` body. Context length is not a field here."""
    body: Dict[str, Any] = {
        "model": model,
        "messages": openai_messages(messages),
        "temperature": temperature,
        "max_tokens": max_tokens,
        "min_p": min_p,
        "stream": False,
    }
    if top_p is not None:
        body["top_p"] = top_p
    if top_k is not None:
        body["top_k"] = top_k
    if presence_penalty is not None:
        body["presence_penalty"] = presence_penalty
    if reasoning_effort:
        body["reasoning_effort"] = reasoning_effort
    if tools:
        body["tools"] = tools
    return body


def parse_ollama_chat(data: Dict[str, Any]) -> ChatResult:
    message = data.get("message") or {}
    calls: List[ToolCall] = []
    for index, raw in enumerate(message.get("tool_calls") or [], start=1):
        function = raw.get("function") or raw
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{index}"),
                name=str(function.get("name") or ""),
                arguments=_arguments(function.get("arguments")),
            )
        )
    duration_ns = int(data.get("eval_duration") or 0)
    prompt_ns = int(data.get("prompt_eval_duration") or 0)
    prompt_n = int(data.get("prompt_eval_count") or 0)
    completion_n = int(data.get("eval_count") or 0)
    result = ChatResult(
        content=message.get("content") or "",
        reasoning=message.get("thinking") or message.get("reasoning") or "",
        tool_calls=calls,
        prompt_tokens=prompt_n,
        completion_tokens=completion_n,
        eval_duration_ms=duration_ns // 1_000_000,
        truncated=data.get("done_reason") == "length",
        raw=data,
    )
    if prompt_n >= 1 and prompt_ns > 0:
        result.prefill_per_second = round(prompt_n / (prompt_ns / 1_000_000_000), 1)
    if completion_n >= 2 and duration_ns > 0:
        result.decode_per_second = round(completion_n / (duration_ns / 1_000_000_000), 1)
    return result


def parse_openai_chat(data: Dict[str, Any]) -> ChatResult:
    choices = data.get("choices") or [{}]
    message = (choices[0] or {}).get("message") or {}
    reasoning = (
        message.get("reasoning_content")
        or message.get("reasoning")
        or message.get("thinking")
        or ""
    )
    if not isinstance(reasoning, str):
        reasoning = json.dumps(reasoning, ensure_ascii=False)
    calls: List[ToolCall] = []
    for index, raw in enumerate(message.get("tool_calls") or [], start=1):
        function = raw.get("function") or {}
        calls.append(
            ToolCall(
                id=str(raw.get("id") or f"call_{index}"),
                name=str(function.get("name") or ""),
                arguments=_arguments(function.get("arguments")),
            )
        )
    usage = data.get("usage") or {}
    finish_reason = (choices[0] or {}).get("finish_reason")
    result = ChatResult(
        content=message.get("content") or "",
        reasoning=reasoning,
        tool_calls=calls,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
        truncated=finish_reason == "length",
        raw=data,
    )
    timings = data.get("timings") if isinstance(data.get("timings"), dict) else {}
    prefill = timings.get("prompt_per_second")
    decode = timings.get("predicted_per_second")
    if isinstance(prefill, (int, float)) and prefill > 0:
        result.prefill_per_second = float(prefill)
    if isinstance(decode, (int, float)) and decode > 0:
        result.decode_per_second = float(decode)
    predicted_ms = timings.get("predicted_ms")
    if isinstance(predicted_ms, (int, float)) and predicted_ms > 0:
        result.eval_duration_ms = int(predicted_ms)
    return result


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"


def _channel_delta(previous: str, incoming: str, cumulative: bool) -> tuple:
    """Return ``(full, visible_delta, cumulative)``.

    A longer string that starts with the text so far is a snapshot, not a new
    token. Tool-call payloads are not passed through here.
    """
    if not incoming:
        return previous, "", cumulative
    if previous and len(incoming) > len(previous) and incoming.startswith(previous):
        return incoming, incoming[len(previous) :], True
    if previous and incoming == previous and (cumulative or len(previous) > 32):
        return previous, "", cumulative
    return previous + incoming, incoming, cumulative


def _tag_hold(text: str) -> int:
    """Length of a suffix that could still grow into a think tag."""
    best = 0
    for tag in (_THINK_OPEN, _THINK_CLOSE):
        limit = min(len(tag) - 1, len(text))
        for size in range(limit, 0, -1):
            if text.endswith(tag[:size]):
                best = max(best, size)
                break
    return best


class ThinkSplitter:
    """Pull ``<think>`` blocks out of a content stream, across chunk boundaries."""

    def __init__(self) -> None:
        self.inside = False
        self.hold = ""

    def feed(self, text: str) -> tuple:
        """Return ``(reasoning_delta, content_delta)``."""
        data = self.hold + (text or "")
        self.hold = ""
        reasoning: List[str] = []
        content: List[str] = []
        while data:
            tag = _THINK_CLOSE if self.inside else _THINK_OPEN
            at = data.find(tag)
            if at >= 0:
                head = data[:at]
                (reasoning if self.inside else content).append(head)
                data = data[at + len(tag) :]
                self.inside = not self.inside
                continue
            hold = _tag_hold(data)
            if hold:
                self.hold = data[-hold:]
                data = data[:-hold]
            if data:
                (reasoning if self.inside else content).append(data)
            break
        return "".join(reasoning), "".join(content)

    def flush(self) -> tuple:
        """Emit a tag fragment that was still waiting when the stream ended."""
        if not self.hold:
            return "", ""
        text, self.hold = self.hold, ""
        if self.inside:
            return text, ""
        return "", text


@dataclass
class ChatPiece:
    """One streamed fragment. ``result`` is set only on the closing piece.

    ``seal`` means a tool call started in this chunk. The visible text above
    it should stop growing before argument fragments arrive.
    """

    content: str = ""
    reasoning: str = ""
    seal: bool = False
    result: Optional[ChatResult] = None


@dataclass
class StreamAssembler:
    """Join Ollama or OpenAI stream chunks into one chat result."""

    content_parts: List[str] = field(default_factory=list)
    reasoning_parts: List[str] = field(default_factory=list)
    _ollama_calls: List[Any] = field(default_factory=list)
    _openai_calls: Dict[int, Dict[str, str]] = field(default_factory=dict)
    _usage: Dict[str, Any] = field(default_factory=dict)
    _timings: Dict[str, Any] = field(default_factory=dict)
    _ollama_done: Dict[str, Any] = field(default_factory=dict)
    _finish_reason: str = ""
    _content_raw: str = ""
    _reasoning_raw: str = ""
    _content_cumulative: bool = False
    _reasoning_cumulative: bool = False
    _think: ThinkSplitter = field(default_factory=ThinkSplitter)

    def add_ollama(self, data: Dict[str, Any]) -> ChatPiece:
        """Take one ``/api/chat`` stream object. Thinking and content are deltas or snapshots."""
        message = data.get("message") or {}
        content = message.get("content") or ""
        reasoning = message.get("thinking") or message.get("reasoning") or ""
        if not isinstance(content, str):
            content = ""
        if not isinstance(reasoning, str):
            reasoning = ""
        piece = self._visible(reasoning, content)
        calls = message.get("tool_calls") or []
        if calls:
            self._ollama_calls = list(calls)
            piece.seal = True
        if data.get("done"):
            self._ollama_done = data
        return piece

    def add_openai(self, data: Dict[str, Any]) -> ChatPiece:
        """Take one chat-completions stream object. Tool arguments stay out of the text."""
        choices = data.get("choices") or []
        delta = (choices[0] or {}).get("delta") if choices else {}
        delta = delta or {}
        content = delta.get("content") or ""
        reasoning = (
            delta.get("reasoning_content")
            or delta.get("reasoning")
            or delta.get("thinking")
            or ""
        )
        if not isinstance(content, str):
            content = ""
        if not isinstance(reasoning, str):
            reasoning = ""
        piece = self._visible(reasoning, content)
        if choices:
            reason = (choices[0] or {}).get("finish_reason")
            if reason:
                self._finish_reason = str(reason)
        raw_calls = delta.get("tool_calls") or []
        if raw_calls:
            piece.seal = True
        for raw in raw_calls:
            if isinstance(raw, dict):
                self._merge_openai_call(raw)
        usage = data.get("usage")
        if isinstance(usage, dict):
            self._usage = usage
        timings = data.get("timings")
        if isinstance(timings, dict):
            self._timings = timings
        return piece

    def flush_pending(self) -> ChatPiece:
        """Release a think-tag fragment held back at the end of the stream."""
        reasoning, content = self._think.flush()
        return self._record(reasoning, content)

    def _visible(self, reasoning: str, content: str) -> ChatPiece:
        self._reasoning_raw, reason_delta, self._reasoning_cumulative = _channel_delta(
            self._reasoning_raw, reasoning, self._reasoning_cumulative
        )
        self._content_raw, content_delta, self._content_cumulative = _channel_delta(
            self._content_raw, content, self._content_cumulative
        )
        tag_reason, tag_content = self._think.feed(content_delta)
        reason_delta = reason_delta.replace(_THINK_OPEN, "").replace(_THINK_CLOSE, "")
        return self._record(reason_delta + tag_reason, tag_content)

    def _record(self, reasoning: str, content: str) -> ChatPiece:
        if reasoning:
            self.reasoning_parts.append(reasoning)
        if content:
            self.content_parts.append(content)
        return ChatPiece(content=content, reasoning=reasoning)

    def finish_ollama(self) -> ChatResult:
        """Build the same result shape as a non-streaming Ollama response."""
        self.flush_pending()
        data = dict(self._ollama_done)
        message = dict(data.get("message") or {})
        message["content"] = "".join(self.content_parts)
        message["thinking"] = "".join(self.reasoning_parts)
        if self._ollama_calls:
            message["tool_calls"] = self._ollama_calls
        data["message"] = message
        return parse_ollama_chat(data)

    def finish_openai(self) -> ChatResult:
        """Build the same result shape as a non-streaming chat completion."""
        self.flush_pending()
        calls = []
        for index in sorted(self._openai_calls):
            slot = self._openai_calls[index]
            calls.append(
                {
                    "id": slot["id"] or f"call_{index + 1}",
                    "type": "function",
                    "function": {
                        "name": slot["name"],
                        "arguments": slot["arguments"],
                    },
                }
            )
        data = {
            "choices": [
                {
                    "finish_reason": self._finish_reason or None,
                    "message": {
                        "content": "".join(self.content_parts),
                        "reasoning_content": "".join(self.reasoning_parts),
                        "tool_calls": calls,
                    },
                }
            ],
            "usage": self._usage,
            "timings": self._timings,
        }
        return parse_openai_chat(data)

    def _merge_openai_call(self, raw: Dict[str, Any]) -> None:
        index = int(raw.get("index") or 0)
        slot = self._openai_calls.setdefault(
            index, {"id": "", "name": "", "arguments": ""}
        )
        if raw.get("id"):
            slot["id"] = str(raw["id"])
        function = raw.get("function") or {}
        name = function.get("name") or ""
        if name:
            slot["name"] = str(name)
        arguments = function.get("arguments") or ""
        if arguments:
            slot["arguments"] += str(arguments)


def format_occupancy(packed: int, window: int) -> str:
    """Packed tokens against the live window. Kept beside the rate formatter."""
    from clis.agent.prefill_progress import format_occupancy as _format

    return _format(packed, window)


def format_token_rate(result: ChatResult) -> str:
    """One speed and one token total.

    The speed is decode when the turn generated text. Prompt and completion
    counts are added together. Prefill is not labeled on its own.
    """
    total = int(result.prompt_tokens or 0) + int(result.completion_tokens or 0)
    rate = result.decode_per_second or result.prefill_per_second
    parts: List[str] = []
    if rate:
        parts.append(f"{float(rate):.1f} tok/s")
    if total:
        parts.append(f"{total} tok")
    return " · ".join(parts)


def read_model_context(payload: Any) -> Optional[int]:
    """Pull a context length out of a health or model-list payload."""
    if not isinstance(payload, dict):
        return None
    for key in ("max_context", "context_length", "max_model_len", "max_context_length", "n_ctx"):
        value = payload.get(key)
        if isinstance(value, int) and value > 0:
            return value
    meta = payload.get("meta")
    if isinstance(meta, dict):
        found = read_model_context(meta)
        if found:
            return found
    data = payload.get("data")
    if isinstance(data, list):
        for item in data:
            found = read_model_context(item)
            if found:
                return found
    models = payload.get("models")
    if isinstance(models, list):
        for item in models:
            found = read_model_context(item)
            if found:
                return found
    return None
