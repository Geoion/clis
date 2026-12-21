"""OpenAI-compatible client for Strata, Unsloth, and llama.cpp.

These servers choose the context window at launch. This client reads that
window from ``/health`` or ``/v1/models`` and never sends ``num_ctx``.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, Generator, List, Optional
from urllib.parse import urlparse, urlunparse

import requests

from clis.agent.interrupt import iter_cancellable_lines
from clis.agent.providers.base import LLMProvider
from clis.agent.providers.chat_types import ChatMessage, ChatResult
from clis.agent.providers.payloads import (
    ChatPiece,
    StreamAssembler,
    decode_utf8_line,
    apply_strata_prefix,
    openai_chat_payload,
    parse_openai_chat,
    read_model_context,
)
from clis.utils.logger import get_logger

logger = get_logger(__name__)


def server_origin(base_url: str) -> str:
    """Strip a trailing ``/v1`` so health checks hit the server root."""
    trimmed = base_url.rstrip("/")
    if trimmed.endswith("/v1"):
        trimmed = trimmed[: -len("/v1")]
    return trimmed


class LocalOpenAIProvider(LLMProvider):
    """Chat client for a locally launched OpenAI-compatible runtime."""

    def __init__(
        self,
        base_url: str,
        model: str,
        kind: str = "strata",
        api_key: Optional[str] = None,
        temperature: float = 1.0,
        max_tokens: int = 8192,
        timeout: int = 600,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        presence_penalty: Optional[float] = None,
        min_p: float = 0.0,
        reasoning_effort: Optional[str] = None,
    ):
        super().__init__(api_key, base_url, model, temperature, max_tokens, timeout)
        self.kind = kind
        self.top_p = top_p
        self.top_k = top_k
        self.presence_penalty = presence_penalty
        self.min_p = min_p
        self.reasoning_effort = reasoning_effort
        self.last_prompt_tokens = 0
        self.probed_window: Optional[int] = None

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def probe_window(self) -> Optional[int]:
        """Read the context length the running server was launched with."""
        origin = server_origin(self.base_url or "")
        candidates = []
        if self.kind in ("strata", "llamacpp"):
            candidates.append(f"{origin}/health")
        candidates.append(f"{(self.base_url or '').rstrip('/')}/models")
        candidates.append(f"{origin}/v1/models")
        for url in candidates:
            try:
                response = requests.get(url, headers=self._headers(), timeout=5)
            except requests.RequestException as exc:
                logger.debug("Context probe failed for %s: %s", url, exc)
                continue
            if response.status_code != 200:
                continue
            try:
                found = read_model_context(response.json())
            except ValueError:
                continue
            if found:
                self.probed_window = found
                logger.info("%s reported context window %s", self.kind, found)
                return found
        return self.probed_window

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        max_reasoning_tokens: Optional[int] = None,
    ) -> str:
        messages: List[ChatMessage] = []
        if system_prompt:
            messages.append(ChatMessage(role="system", content=system_prompt))
        messages.append(ChatMessage(role="user", content=prompt))
        return self.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        ).content

    def _payload(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Dict[str, Any]]],
        temperature: Optional[float],
        max_tokens: Optional[int],
        reasoning_effort: Optional[str],
    ) -> Dict[str, Any]:
        """Chat body. Strata pins the shared prefix before the user text."""
        effort = reasoning_effort if reasoning_effort is not None else self.reasoning_effort
        outbound = messages
        prefix = None
        if self.kind == "strata":
            outbound, prefix = apply_strata_prefix(messages)
        payload = openai_chat_payload(
            self.model or self.kind,
            outbound,
            tools=tools,
            temperature=temperature if temperature is not None else self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            presence_penalty=self.presence_penalty,
            min_p=self.min_p,
            max_tokens=max_tokens if max_tokens is not None else self.max_tokens,
            reasoning_effort=effort,
        )
        if prefix:
            payload["strata_prefix"] = prefix
        return payload

    def chat(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> ChatResult:
        """POST ``/v1/chat/completions``. One request at a time for Strata."""
        if self.kind == "unsloth" and not self.api_key:
            raise RuntimeError(
                "Unsloth requires an API key (sk-unsloth-...). "
                "Set it with clis config set llm.api.key <key>."
            )
        payload = self._payload(
            messages,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        url = f"{(self.base_url or '').rstrip('/')}/chat/completions"
        logger.debug("POST %s model=%s tools=%s", url, payload["model"], bool(tools))
        try:
            response = requests.post(
                url,
                json=payload,
                headers=self._headers(),
                timeout=self.timeout,
            )
            response.raise_for_status()
            result = parse_openai_chat(response.json())
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot connect to {self.kind} at {self.base_url}. "
                "Start the runtime and check the port."
            ) from exc
        except Exception as exc:
            logger.error("%s API error: %s", self.kind, exc)
            raise

        self.last_prompt_tokens = result.prompt_tokens
        if result.prompt_tokens or result.completion_tokens:
            logger.info(
                "Token usage - Input: %s, Output: %s",
                result.prompt_tokens,
                result.completion_tokens,
            )
        return result

    def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        stop: Optional[Callable[[], bool]] = None,
    ) -> Generator[ChatPiece, None, None]:
        """Stream ``/v1/chat/completions``. The last piece carries the assembled result."""
        if self.kind == "unsloth" and not self.api_key:
            raise RuntimeError(
                "Unsloth requires an API key (sk-unsloth-...). "
                "Set it with clis config set llm.api.key <key>."
            )
        payload = self._payload(
            messages,
            tools=tools,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        url = f"{(self.base_url or '').rstrip('/')}/chat/completions"
        assembler = StreamAssembler()
        try:
            with requests.post(
                url,
                json=payload,
                headers=self._headers(),
                timeout=self.timeout,
                stream=True,
            ) as response:
                response.raise_for_status()
                response.encoding = "utf-8"
                for line in iter_cancellable_lines(response, stop):
                    data = _sse_data(line)
                    if data is None:
                        continue
                    if data == "[DONE]":
                        break
                    try:
                        piece = assembler.add_openai(json.loads(data))
                    except json.JSONDecodeError:
                        logger.warning("Skipping a malformed %s stream line", self.kind)
                        continue
                    if piece.content or piece.reasoning or piece.seal:
                        yield piece
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot connect to {self.kind} at {self.base_url}. "
                "Start the runtime and check the port."
            ) from exc
        tail = assembler.flush_pending()
        if tail.content or tail.reasoning:
            yield tail
        result = assembler.finish_openai()
        self.last_prompt_tokens = result.prompt_tokens
        yield ChatPiece(result=result)

    def is_available(self) -> bool:
        return self.probe_window() is not None or self._models_ok()

    def _models_ok(self) -> bool:
        try:
            response = requests.get(
                f"{(self.base_url or '').rstrip('/')}/models",
                headers=self._headers(),
                timeout=3,
            )
            return response.status_code == 200
        except requests.RequestException:
            return False


def _sse_data(line: Any) -> Optional[str]:
    """Return the payload of one server-sent line, or None when it should be skipped."""
    if line is None:
        return None
    text = decode_utf8_line(line).strip()
    if not text or text.startswith(":"):
        return None
    if text.startswith("data:"):
        text = text[5:].strip()
    if not text:
        return None
    return text


def redact_url(base_url: str) -> str:
    """Drop userinfo from a URL before logging it."""
    parsed = urlparse(base_url)
    if not parsed.scheme:
        return base_url
    return urlunparse(parsed._replace(netloc=parsed.hostname or ""))
