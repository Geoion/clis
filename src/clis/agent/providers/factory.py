"""Construct the provider configured in llm.yaml."""

from __future__ import annotations

from clis.agent.providers.base import LLMProvider
from clis.agent.providers.local_openai import LocalOpenAIProvider
from clis.agent.providers.ollama import OllamaProvider
from clis.config.context_budget import LOCAL_PREFILL_TIMEOUT_SECONDS
from clis.config.models import LLMConfig
from clis.config.profiles import (
    effective_sampling,
    is_local_provider,
    local_generation_tokens,
    ollama_think_value,
    resolve_desired_window,
)


def build_local_provider(config: LLMConfig) -> LLMProvider:
    """Build an Ollama, Strata, Unsloth, or llama.cpp client from the current config."""
    if not is_local_provider(config.provider):
        raise ValueError(f"Provider {config.provider} is not a local runtime")

    sampling = effective_sampling(config)
    timeout = max(config.api.timeout, LOCAL_PREFILL_TIMEOUT_SECONDS)
    max_tokens = local_generation_tokens(config)
    if config.provider == "ollama":
        effort = str(sampling.get("reasoning_effort") or "high")
        return OllamaProvider(
            base_url=config.api.base_url or "http://127.0.0.1:11434",
            model=config.model.name or "qwen4",
            temperature=float(sampling["temperature"]),
            max_tokens=max_tokens,
            timeout=timeout,
            num_ctx=resolve_desired_window(config),
            top_p=sampling.get("top_p"),
            top_k=sampling.get("top_k"),
            presence_penalty=sampling.get("presence_penalty"),
            min_p=0.0,
            think=ollama_think_value(effort),
            keep_alive=config.runtime.keep_alive or "30m",
        )

    # Strata chat uses the id the server reports. runtime.model is the launch size.
    if config.provider == "strata":
        chat_model = config.model.name or config.runtime.model or config.provider
    else:
        chat_model = config.runtime.model or config.model.name or config.provider
    return LocalOpenAIProvider(
        base_url=config.api.base_url,
        model=chat_model,
        kind=config.provider,
        api_key=config.api.key,
        temperature=float(sampling["temperature"]),
        max_tokens=max_tokens,
        timeout=timeout,
        top_p=sampling.get("top_p"),
        top_k=sampling.get("top_k"),
        presence_penalty=sampling.get("presence_penalty"),
        min_p=0.0,
        reasoning_effort=sampling.get("reasoning_effort"),
    )
