"""Local LLM providers for CLIS."""

from clis.agent.providers.base import LLMProvider
from clis.agent.providers.local_openai import LocalOpenAIProvider
from clis.agent.providers.ollama import OllamaProvider

__all__ = [
    "LLMProvider",
    "LocalOpenAIProvider",
    "OllamaProvider",
]
