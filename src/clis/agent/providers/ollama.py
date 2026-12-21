"""
Ollama LLM provider implementation.
"""

import json
from typing import Any, Callable, Dict, Generator, List, Optional, Union

import requests

from clis.agent.interrupt import iter_cancellable_lines
from clis.agent.providers.base import LLMProvider
from clis.agent.providers.chat_types import ChatMessage, ChatResult
from clis.agent.providers.payloads import (
    ChatPiece,
    StreamAssembler,
    decode_utf8_line,
    ollama_chat_payload,
    parse_ollama_chat,
)
from clis.utils.logger import get_logger

logger = get_logger(__name__)


class OllamaProvider(LLMProvider):
    """Ollama LLM provider for local models."""

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "llama3",
        temperature: float = 0.1,
        max_tokens: int = 2000,
        timeout: int = 30,
        num_ctx: Optional[int] = None,
        top_p: Optional[float] = None,
        top_k: Optional[int] = None,
        presence_penalty: Optional[float] = None,
        min_p: float = 0.0,
        think: Optional[Union[bool, str]] = None,
        keep_alive: str = "30m",
    ):
        """
        Initialize Ollama provider.
        
        Args:
            base_url: Ollama API base URL
            model: Model name (llama3, codellama, mistral, etc.)
            temperature: Temperature for generation
            max_tokens: Maximum tokens in response
            timeout: Request timeout in seconds
        """
        super().__init__(None, base_url, model, temperature, max_tokens, timeout)
        self.num_ctx = num_ctx
        self.top_p = top_p
        self.top_k = top_k
        self.presence_penalty = presence_penalty
        self.min_p = min_p
        self.think = think
        self.keep_alive = keep_alive
        self.last_prompt_tokens = 0
        self.last_eval_duration_ms = 0
        
        # Check if Ollama is running
        try:
            response = requests.get(f"{base_url}/api/tags", timeout=2)
            if response.status_code != 200:
                logger.warning("Ollama is not responding correctly")
        except Exception as e:
            logger.warning(f"Cannot connect to Ollama: {e}")
            logger.warning("Make sure Ollama is running: https://ollama.ai/download")

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        max_reasoning_tokens: Optional[int] = None,
    ) -> str:
        """
        Generate text from prompt using Ollama.
        
        Args:
            prompt: User prompt
            system_prompt: System prompt
            temperature: Temperature override
            max_tokens: Max tokens override
            
        Returns:
            Generated text
        """
        messages: List[ChatMessage] = []
        if system_prompt:
            messages.append(ChatMessage(role="system", content=system_prompt))
        messages.append(ChatMessage(role="user", content=prompt))
        if max_tokens is not None:
            self.max_tokens = max_tokens
        if temperature is not None:
            self.temperature = temperature
        result = self.chat(messages)
        return result.content

    def chat(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        num_ctx: Optional[int] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        think: Optional[Union[bool, str]] = None,
    ) -> ChatResult:
        """
        Call Ollama ``/api/chat``.

        ``num_ctx`` is sent on every request because the OpenAI-compatible
        shim on the same server does not change the context window.
        """
        ctx = num_ctx if num_ctx is not None else self.num_ctx
        temp = temperature if temperature is not None else self.temperature
        predict = max_tokens if max_tokens is not None else self.max_tokens
        thinking = self.think if think is None else think
        payload = ollama_chat_payload(
            self.model,
            messages,
            tools=tools,
            temperature=temp,
            top_p=self.top_p,
            top_k=self.top_k,
            presence_penalty=self.presence_penalty,
            min_p=self.min_p,
            num_predict=predict,
            num_ctx=ctx,
            think=thinking,
            keep_alive=self.keep_alive,
        )
        logger.debug(
            "Ollama /api/chat model=%s num_ctx=%s num_predict=%s",
            self.model,
            ctx,
            predict,
        )
        try:
            response = requests.post(
                f"{self.base_url.rstrip('/')}/api/chat",
                json=payload,
                timeout=self.timeout,
            )
            response.raise_for_status()
            result = parse_ollama_chat(response.json())
        except requests.exceptions.ConnectionError as exc:
            logger.error("Cannot connect to Ollama. Is it running?")
            raise RuntimeError(
                "Cannot connect to Ollama. Please ensure Ollama is running.\n"
                "Install: https://ollama.ai/download\n"
                f"Then run: ollama pull {self.model}"
            ) from exc
        except Exception as exc:
            logger.error(f"Ollama API error: {exc}")
            raise

        self.last_prompt_tokens = result.prompt_tokens
        self.last_eval_duration_ms = result.eval_duration_ms
        if result.prompt_tokens or result.completion_tokens:
            logger.info(
                "Token usage - Input: %s, Output: %s, prefill_ms: %s",
                result.prompt_tokens,
                result.completion_tokens,
                result.eval_duration_ms,
            )
        return result

    def chat_stream(
        self,
        messages: List[ChatMessage],
        tools: Optional[List[Dict[str, Any]]] = None,
        num_ctx: Optional[int] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        think: Optional[Union[bool, str]] = None,
        stop: Optional[Callable[[], bool]] = None,
    ) -> Generator[ChatPiece, None, None]:
        """Stream ``/api/chat``. The last piece carries the assembled result."""
        ctx = num_ctx if num_ctx is not None else self.num_ctx
        temp = temperature if temperature is not None else self.temperature
        predict = max_tokens if max_tokens is not None else self.max_tokens
        thinking = self.think if think is None else think
        payload = ollama_chat_payload(
            self.model,
            messages,
            tools=tools,
            temperature=temp,
            top_p=self.top_p,
            top_k=self.top_k,
            presence_penalty=self.presence_penalty,
            min_p=self.min_p,
            num_predict=predict,
            num_ctx=ctx,
            think=thinking,
            keep_alive=self.keep_alive,
        )
        payload["stream"] = True
        assembler = StreamAssembler()
        try:
            with requests.post(
                f"{self.base_url.rstrip('/')}/api/chat",
                json=payload,
                timeout=self.timeout,
                stream=True,
            ) as response:
                response.raise_for_status()
                response.encoding = "utf-8"
                for line in iter_cancellable_lines(response, stop):
                    if not line:
                        continue
                    try:
                        piece = assembler.add_ollama(json.loads(decode_utf8_line(line)))
                    except json.JSONDecodeError:
                        logger.warning("Skipping a malformed Ollama stream line")
                        continue
                    if piece.content or piece.reasoning or piece.seal:
                        yield piece
        except requests.exceptions.ConnectionError as exc:
            raise RuntimeError(
                "Cannot connect to Ollama. Please ensure Ollama is running.\n"
                "Install: https://ollama.ai/download\n"
                f"Then run: ollama pull {self.model}"
            ) from exc
        tail = assembler.flush_pending()
        if tail.content or tail.reasoning:
            yield tail
        result = assembler.finish_ollama()
        self.last_prompt_tokens = result.prompt_tokens
        self.last_eval_duration_ms = result.eval_duration_ms
        yield ChatPiece(result=result)

    def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> Generator[str, None, None]:
        """
        Generate text from prompt using Ollama with streaming.
        
        Args:
            prompt: User prompt
            system_prompt: System prompt
            temperature: Temperature override
            max_tokens: Max tokens override
            
        Yields:
            Text chunks as they are generated
        """
        messages: List[ChatMessage] = []
        if system_prompt:
            messages.append(ChatMessage(role="system", content=system_prompt))
        messages.append(ChatMessage(role="user", content=prompt))
        payload = ollama_chat_payload(
            self.model,
            messages,
            temperature=temperature if temperature is not None else self.temperature,
            top_p=self.top_p,
            top_k=self.top_k,
            presence_penalty=self.presence_penalty,
            min_p=self.min_p,
            num_predict=max_tokens if max_tokens is not None else self.max_tokens,
            num_ctx=self.num_ctx,
            think=self.think,
            keep_alive=self.keep_alive,
        )
        payload["stream"] = True
        logger.debug("Calling Ollama /api/chat (streaming) model=%s", self.model)

        try:
            response = requests.post(
                f"{self.base_url.rstrip('/')}/api/chat",
                json=payload,
                timeout=self.timeout,
                stream=True,
            )
            response.raise_for_status()

            response.encoding = "utf-8"
            for line in response.iter_lines():
                if line:
                    try:
                        result = json.loads(decode_utf8_line(line))
                        chunk = (result.get("message") or {}).get("content") or ""
                        if chunk:
                            yield chunk
                        if result.get("done", False):
                            if "eval_count" in result:
                                logger.info(
                                    "Token usage - Input: %s, Output: %s",
                                    result.get("prompt_eval_count", 0),
                                    result.get("eval_count", 0),
                                )
                            break
                    except Exception as exc:
                        logger.warning(f"Error parsing streaming response: {exc}")
                        continue
        
        except requests.exceptions.ConnectionError:
            logger.error("Cannot connect to Ollama. Is it running?")
            raise RuntimeError(
                "Cannot connect to Ollama. Please ensure Ollama is running.\n"
                "Install: https://ollama.ai/download\n"
                f"Then run: ollama pull {self.model}"
            )
        except Exception as e:
            logger.error(f"Ollama streaming API error: {e}")
            raise

    def estimate_cost(self, input_tokens: int, output_tokens: int) -> float:
        """
        Estimate cost for Ollama API call.
        
        Ollama is free (local), so cost is always 0.
        
        Args:
            input_tokens: Number of input tokens
            output_tokens: Number of output tokens
            
        Returns:
            Cost (always 0 for Ollama)
        """
        return 0.0

    def is_available(self) -> bool:
        """
        Check if Ollama is available.
        
        Returns:
            True if Ollama is running and model is available
        """
        try:
            # Check if Ollama is running
            response = requests.get(f"{self.base_url}/api/tags", timeout=2)
            if response.status_code != 200:
                return False
            
            # Check if model is available
            models = response.json().get("models", [])
            model_names = [m["name"] for m in models]
            
            return any(self.model in name for name in model_names)
        
        except Exception:
            return False
