"""Token counts from the runtime that is currently loaded.

The character estimate stays in place until a turn binds a runtime and that
runtime exposes its tokenizer. A missing server, a missing tokenizer file,
or a failed count leaves the character estimate unchanged.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import requests

from clis.agent.providers.local_openai import server_origin
from clis.config.models import LLMConfig
from clis.config.profiles import DEFAULT_BASE_URLS

logger = logging.getLogger(__name__)

_DISCOVER_TIMEOUT = 2
_COUNT_TIMEOUT = 5

_bound = False
_bound_key: tuple[str, str, str] | None = None
_counts: dict[str, int] = {}
_http_tokenize: str | None = None
_strata_count_url: str | None = None
_strata_baseline: int | None = None


def reset_runtime_tokenizer() -> None:
    """Drop the bound tokenizer. Tests call this between cases."""
    global _bound, _bound_key, _http_tokenize, _strata_count_url, _strata_baseline
    _bound = False
    _bound_key = None
    _counts.clear()
    _http_tokenize = None
    _strata_count_url = None
    _strata_baseline = None
    from clis.native import clear_tokenizer

    clear_tokenizer()


def bind_runtime(config: LLMConfig) -> None:
    """Read the current runtime tokenizer, or keep the character estimate."""
    global _bound, _bound_key
    key = (
        config.provider,
        config.api.base_url or "",
        config.model.name or "",
    )
    if _bound and _bound_key == key:
        return
    reset_runtime_tokenizer()
    _bound = True
    _bound_key = key
    try:
        _bind(config)
    except Exception:
        logger.debug("Runtime tokenizer bind failed", exc_info=True)


def runtime_count(text: str) -> int | None:
    """Token count from the bound runtime, or None to use characters."""
    if not _bound:
        return None
    cached = _counts.get(text)
    if cached is not None:
        return cached
    counted = _count_uncached(text)
    if counted is None:
        return None
    if len(_counts) > 4096:
        _counts.clear()
    _counts[text] = counted
    return counted


def _bind(config: LLMConfig) -> None:
    provider = config.provider
    base_url = config.api.base_url or DEFAULT_BASE_URLS.get(provider, "")
    if not base_url:
        return
    origin = server_origin(base_url)
    headers = _headers(config)

    tokenizer_path = _tokenizer_path(provider, origin, headers, config)
    if tokenizer_path is not None:
        from clis.native import load_tokenizer

        if load_tokenizer(str(tokenizer_path)):
            logger.info("Context estimates use tokenizer %s", tokenizer_path)
            return

    tokenize_url = _probe_tokenize(origin, headers)
    if tokenize_url:
        global _http_tokenize
        _http_tokenize = tokenize_url
        logger.info("Context estimates use %s", tokenize_url)
        return

    if provider == "strata":
        count_url = origin.rstrip("/") + "/v1/messages/count_tokens"
        baseline = _strata_count(count_url, "", headers)
        if baseline is not None:
            global _strata_count_url, _strata_baseline
            _strata_count_url = count_url
            _strata_baseline = baseline
            logger.info("Context estimates use %s", count_url)


def _headers(config: LLMConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.api.key:
        headers["Authorization"] = f"Bearer {config.api.key}"
    return headers


def _tokenizer_path(
    provider: str,
    origin: str,
    headers: dict[str, str],
    config: LLMConfig,
) -> Path | None:
    model_path = _model_path(provider, origin, headers, config)
    if model_path is None:
        return None
    for candidate in _tokenizer_candidates(model_path):
        if _looks_like_hf_tokenizer(candidate):
            return candidate
    return None


def _model_path(
    provider: str,
    origin: str,
    headers: dict[str, str],
    config: LLMConfig,
) -> Path | None:
    if provider in ("strata", "unsloth", "llamacpp"):
        props = _get_json(origin.rstrip("/") + "/props", headers)
        raw = ""
        if isinstance(props, dict):
            raw = str(props.get("model_path") or "")
        if raw:
            path = Path(raw).expanduser()
            if path.exists():
                return path
    if provider == "ollama":
        shown = _post_json(
            origin.rstrip("/") + "/api/show",
            {"name": config.model.name},
            headers,
        )
        if isinstance(shown, dict):
            modelfile = str(shown.get("modelfile") or "")
            for line in modelfile.splitlines():
                if line.startswith("FROM "):
                    path = Path(line[5:].strip()).expanduser()
                    if path.exists():
                        return path
    return None


def _tokenizer_candidates(model_path: Path) -> list:
    parent = model_path.parent if model_path.is_file() else model_path
    return [
        parent / "hf" / "tokenizer-compat" / "tokenizer.json",
        parent / "tokenizer.json",
        parent / "hf" / "tokenizer.json",
        parent.parent / "hf" / "tokenizer-compat" / "tokenizer.json",
    ]


def _looks_like_hf_tokenizer(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        with path.open("r", encoding="utf-8") as handle:
            head = handle.read(200)
    except OSError:
        return False
    return '"model"' in head or '"version"' in head


def _probe_tokenize(origin: str, headers: dict[str, str]) -> str | None:
    for path in ("/tokenize", "/v1/tokenize"):
        url = origin.rstrip("/") + path
        counted = _http_token_count(url, "ping", headers)
        if counted is not None:
            return url
    return None


def _count_uncached(text: str) -> int | None:
    from clis.native import count_tokens

    native = count_tokens(text)
    if native is not None:
        return native
    if _http_tokenize:
        return _http_token_count(_http_tokenize, text, {"Content-Type": "application/json"})
    if _strata_count_url is not None and _strata_baseline is not None:
        counted = _strata_count(_strata_count_url, text, {"Content-Type": "application/json"})
        if counted is None:
            return None
        return max(0, counted - _strata_baseline)
    return None


def _http_token_count(url: str, text: str, headers: dict[str, str]) -> int | None:
    payload = _post_json(url, {"content": text, "add_special": False}, headers)
    if not isinstance(payload, dict):
        payload = _post_json(url, {"prompt": text}, headers)
    if not isinstance(payload, dict):
        return None
    tokens = payload.get("tokens")
    if isinstance(tokens, list):
        return len(tokens)
    count = payload.get("count")
    if isinstance(count, int):
        return count
    return None


def _strata_count(url: str, text: str, headers: dict[str, str]) -> int | None:
    payload = _post_json(
        url,
        {"messages": [{"role": "user", "content": text}]},
        headers,
    )
    if not isinstance(payload, dict):
        return None
    counted = payload.get("input_tokens")
    if isinstance(counted, int):
        return counted
    return None


def _get_json(url: str, headers: dict[str, str]) -> Any | None:
    try:
        response = requests.get(url, headers=headers, timeout=_DISCOVER_TIMEOUT)
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> Any | None:
    try:
        response = requests.post(url, headers=headers, json=body, timeout=_COUNT_TIMEOUT)
    except requests.RequestException:
        return None
    if response.status_code != 200:
        return None
    try:
        return response.json()
    except ValueError:
        return None
