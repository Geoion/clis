"""Neutral chat types shared by Ollama and the local OpenAI-compatible servers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ToolCall:
    """One tool call requested by the model."""

    id: str
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ChatMessage:
    """One message in a provider-neutral transcript."""

    role: str
    content: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    tool_call_id: str = ""
    name: str = ""
    reasoning: str = ""


@dataclass
class ChatResult:
    """One non-streaming chat response."""

    content: str = ""
    reasoning: str = ""
    tool_calls: List[ToolCall] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    eval_duration_ms: int = 0
    prefill_per_second: Optional[float] = None
    decode_per_second: Optional[float] = None
    truncated: bool = False
    raw: Optional[Dict[str, Any]] = None
