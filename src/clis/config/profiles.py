"""Sampling and window profile for local Qwen4-class runtimes.

Ollama, Strata, Unsloth, and llama.cpp are the local providers. Sampling
values stored on the config are what the next request sends.
"""

from __future__ import annotations

from typing import Any, Dict

from clis.config.context_budget import (
    LOCAL_AGENT_MAX_TOKENS,
    LOCAL_AGENT_MAX_TOKENS_CAP,
    LOCAL_PREFILL_TIMEOUT_SECONDS,
    RESERVED_OUTPUT_TOKENS,
)
from clis.config.models import LLMConfig

LOCAL_PROVIDERS = ("ollama", "strata", "unsloth", "llamacpp")

DEFAULT_BASE_URLS = {
    "ollama": "http://127.0.0.1:11434",
    "strata": "http://127.0.0.1:8080/v1",
    "unsloth": "http://127.0.0.1:8000/v1",
    "llamacpp": "http://127.0.0.1:9931/v1",
}

DEFAULT_PORTS = {
    "ollama": 11434,
    "strata": 8080,
    "unsloth": 8000,
    "llamacpp": 9931,
}

# Qwen4 thinking-mode card. Shared by Ollama, Strata, and Unsloth.
THINKING_SAMPLING = {
    "temperature": 1.0,
    "top_p": 0.95,
    "top_k": 20,
    "presence_penalty": 0.0,
    "reasoning_effort": "high",
}

# Qwen4 non-thinking card. Copy these into llm.yaml when reasoning_effort is none.
NON_THINKING_SAMPLING = {
    "temperature": 0.7,
    "top_p": 0.8,
    "top_k": 20,
    "presence_penalty": 1.5,
    "reasoning_effort": "none",
}

QWEN4_DESIRED_WINDOW = 262144
QWEN4_WINDOW_CEILING = 524288


def is_local_provider(provider: str) -> bool:
    return provider in LOCAL_PROVIDERS


def cloud_provider_message(provider: str) -> str:
    """Explain a refused provider without changing the config file."""
    return (
        f"Provider {provider!r} is not a local runtime. "
        "CLIS only runs ollama, strata, unsloth, and llamacpp. "
        "The config file was not changed. "
        "Switch with /runtime ollama|strata|unsloth|llamacpp or edit llm.yaml."
    )


def resolve_desired_window(config: LLMConfig) -> int:
    """Window CLIS asks for. Zero ``desired_window`` means the yaml window_size."""
    desired = config.model.context.desired_window
    if desired and desired > 0:
        return min(int(desired), QWEN4_WINDOW_CEILING)
    return int(config.model.context.window_size)


def resolve_actual_window(config: LLMConfig, probed: int | None = None) -> int:
    """Smaller of the desired window and what the server last reported."""
    desired = resolve_desired_window(config)
    reported = probed if probed and probed > 0 else config.model.context.actual_window
    if reported and reported > 0:
        return min(desired, int(reported))
    return desired


def step_max_tokens(configured: str, step_index: int) -> int:
    """Generation cap for one agent step.

    The first high or medium step keeps the reserved output budget so a tool
    call is not cut off. Later steps use the shorter cap. The effort string
    itself stays put; see ``step_reasoning_effort``.
    """
    effort = step_reasoning_effort(configured, 0)
    if step_index > 0 and effort in ("high", "medium"):
        effort = "low"
    budget = RESERVED_OUTPUT_TOKENS if effort in ("high", "medium") else LOCAL_AGENT_MAX_TOKENS
    return min(LOCAL_AGENT_MAX_TOKENS_CAP, budget)


def local_generation_tokens(config: LLMConfig) -> int:
    """Cap a local agent step so a thinking trace cannot consume the window."""
    effort = config.model.reasoning_effort or "high"
    if effort == "none":
        return min(LOCAL_AGENT_MAX_TOKENS_CAP, max(config.model.max_tokens, 2048))
    return min(
        LOCAL_AGENT_MAX_TOKENS_CAP,
        max(config.model.max_tokens, LOCAL_AGENT_MAX_TOKENS),
    )


_THINKING_LEVELS = {
    "off": "none",
    "none": "none",
    "on": "high",
    "low": "low",
    "medium": "medium",
    "high": "high",
}


def normalize_thinking_level(level: str) -> str:
    """Map an /effort word onto the stored reasoning_effort value."""
    key = level.strip().lower()
    if key not in _THINKING_LEVELS:
        raise ValueError("Unknown thinking level: " + key + ". Use off, low, medium, or high.")
    return _THINKING_LEVELS[key]


def thinking_level_label(effort: str) -> str:
    """Word shown for a stored effort. none is the off switch."""
    return "off" if effort == "none" else effort


def step_reasoning_effort(configured: str, step_index: int) -> str:
    """Effort sent on every model call in a turn.

    The level stays at the configured value. Qwen's chat template writes
    ``Reasoning effort is set to {effort}.`` into the first system line, so a
    later drop to low changes the start of the prompt. The runtime then
    cannot reuse the conversation cache and the next thinking token waits on
    a full read. ``step_index`` remains so callers do not change.
    """
    del step_index
    effort = (configured or "high").strip().lower()
    if effort not in ("none", "low", "medium", "high"):
        effort = "high"
    return effort


def ollama_think_value(effort: str) -> Any:
    """Ollama ``think`` field. Levels are strings; off is false."""
    if effort == "none":
        return False
    if effort in ("low", "medium", "high"):
        return effort
    return True


def save_thinking_level(config_manager: Any, level: str) -> str:
    """Write the thinking switch into llm.yaml. Returns off, low, medium, or high."""
    config = config_manager.load_llm_config()
    stored = apply_thinking_level(config, level)
    config_manager.save_llm_config(config)
    return thinking_level_label(stored)


def apply_thinking_level(config: LLMConfig, level: str) -> str:
    """Set the thinking switch and the matching Qwen sampling card."""
    effort = normalize_thinking_level(level)
    previous = config.model.reasoning_effort or "high"
    if effort == "none":
        card = NON_THINKING_SAMPLING
    elif previous == "none":
        card = THINKING_SAMPLING
    else:
        config.model.reasoning_effort = effort  # type: ignore[assignment]
        return effort
    config.model.temperature = card["temperature"]
    config.model.top_p = card["top_p"]
    config.model.top_k = card["top_k"]
    config.model.presence_penalty = card["presence_penalty"]
    config.model.reasoning_effort = effort  # type: ignore[assignment]
    return effort


def effective_sampling(config: LLMConfig) -> Dict[str, Any]:
    """Sampling payload for one request. Stored values are sent as-is."""
    effort = config.model.reasoning_effort or "high"
    if effort not in ("none", "low", "medium", "high"):
        effort = "high"
    payload: Dict[str, Any] = {
        "temperature": config.model.temperature,
        "reasoning_effort": effort,
    }
    if config.model.top_p is not None:
        payload["top_p"] = config.model.top_p
    if config.model.top_k is not None:
        payload["top_k"] = config.model.top_k
    if config.model.presence_penalty is not None:
        payload["presence_penalty"] = config.model.presence_penalty
    return payload


def apply_local_profile(config: LLMConfig, provider: str) -> LLMConfig:
    """Point config at a local runtime and apply the Qwen4 laptop profile.

    Does not launch the runtime.
    """
    if provider not in LOCAL_PROVIDERS:
        raise ValueError(f"Not a local runtime: {provider}")

    previous = config.provider
    config.provider = provider  # type: ignore[assignment]
    target = DEFAULT_BASE_URLS[provider]
    current = (config.api.base_url or "").rstrip("/")
    known = {url.rstrip("/") for url in DEFAULT_BASE_URLS.values()}
    if previous != provider and (not current or current in known):
        config.api.base_url = target

    sampling = THINKING_SAMPLING
    config.model.temperature = sampling["temperature"]
    config.model.top_p = sampling["top_p"]
    config.model.top_k = sampling["top_k"]
    config.model.presence_penalty = sampling["presence_penalty"]
    config.model.reasoning_effort = "high"
    config.model.max_tokens = max(config.model.max_tokens, LOCAL_AGENT_MAX_TOKENS)
    config.model.context.desired_window = QWEN4_DESIRED_WINDOW
    config.model.context.window_size = QWEN4_DESIRED_WINDOW
    if config.api.timeout < LOCAL_PREFILL_TIMEOUT_SECONDS:
        config.api.timeout = LOCAL_PREFILL_TIMEOUT_SECONDS
    return config
