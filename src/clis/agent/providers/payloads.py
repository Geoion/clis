"""Request and response shapes for the local runtimes.

Ollama's native ``/api/chat`` is the only place ``num_ctx`` is honored.
Strata and Unsloth speak OpenAI chat completions and do not take ``num_ctx``.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from clis.agent.providers.chat_types import ChatMessage, ChatResult, ToolCall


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
    num_predict: int = 8192,
    num_ctx: Optional[int] = None,
    think: Optional[bool] = None,
    keep_alive: str = "30m",
) -> Dict[str, Any]:
    """Build an Ollama ``/api/chat`` body. ``num_ctx`` is omitted when unset."""
    options: Dict[str, Any] = {
        "temperature": temperature,
        "num_predict": num_predict,
    }
    if top_p is not None:
        options["top_p"] = top_p
    if top_k is not None:
        options["top_k"] = top_k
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


def openai_chat_payload(
    model: str,
    messages: List[ChatMessage],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    temperature: float = 1.0,
    top_p: Optional[float] = None,
    top_k: Optional[int] = None,
    presence_penalty: Optional[float] = None,
    max_tokens: int = 8192,
    reasoning_effort: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a ``/v1/chat/completions`` body. Context length is not a field here."""
    body: Dict[str, Any] = {
        "model": model,
        "messages": openai_messages(messages),
        "temperature": temperature,
        "max_tokens": max_tokens,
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
    result = ChatResult(
        content=message.get("content") or "",
        reasoning=reasoning,
        tool_calls=calls,
        prompt_tokens=int(usage.get("prompt_tokens") or 0),
        completion_tokens=int(usage.get("completion_tokens") or 0),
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
