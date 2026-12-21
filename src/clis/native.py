"""Lazy access to the optional ``clis_native`` extension.

The extension is imported on the first search or context-pack call.
``CLIS_NATIVE=0`` keeps the pure Python implementations.
"""

from __future__ import annotations

import os
from typing import Any

_module: Any = None
_failed = False


def native_module() -> Any:
    """Return the extension module, or None when it should not be used."""
    global _module, _failed
    if os.environ.get("CLIS_NATIVE", "1") == "0":
        return None
    if _failed:
        return None
    if _module is not None:
        return _module
    try:
        import clis_native as module
    except (ImportError, OSError):
        _failed = True
        return None
    _module = module
    return _module


def native_available() -> bool:
    """True when the extension is importable and not disabled."""
    return native_module() is not None


def native_status() -> str:
    """One-line status for ``clis doctor``."""
    if os.environ.get("CLIS_NATIVE", "1") == "0":
        return "disabled (CLIS_NATIVE=0)"
    if native_available():
        return "loaded"
    return "python fallback"


def reset_native_cache() -> None:
    """Drop a cached import failure. Tests use this after toggling the env var."""
    global _module, _failed
    _module = None
    _failed = False


def list_files(
    path: str,
    pattern: str = "*",
    recursive: bool = False,
    max_files: int = 400,
) -> dict[str, Any] | None:
    """Ignore-aware listing, or None when the extension is unavailable."""
    module = native_module()
    if module is None or not hasattr(module, "list_files"):
        return None
    return module.list_files(path, pattern, recursive, max_files)


def grep_search(
    pattern: str,
    path: str,
    regex: bool = False,
    ignore_case: bool = False,
    file_pattern: str = "*",
    max_results: int = 100,
    context_lines: int = 0,
) -> dict[str, Any] | None:
    """Structured search, or None when the extension is unavailable."""
    module = native_module()
    if module is None:
        return None
    return module.grep_search(
        pattern,
        path,
        regex,
        ignore_case,
        file_pattern,
        max_results,
        context_lines,
    )


def head_tail(
    text: str,
    head_lines: int = 40,
    tail_lines: int = 15,
    max_chars: int = 2000,
) -> str | None:
    """Truncated text, or None when the extension is unavailable."""
    module = native_module()
    if module is None:
        return None
    return module.head_tail(text, head_lines, tail_lines, max_chars)


def plan_microcompact(
    messages: list[dict[str, Any]],
    quality_chars: int,
    keep_recent: int,
    tool_stub_chars: int,
) -> list[dict[str, Any]] | None:
    module = native_module()
    if module is None:
        return None
    return module.plan_microcompact(messages, quality_chars, keep_recent, tool_stub_chars)


def zero_call_compact(
    messages: list[dict[str, str]],
    task_text: str,
    tail_messages: int,
) -> list[dict[str, Any]] | None:
    module = native_module()
    if module is None:
        return None
    return module.zero_call_compact(messages, task_text, tail_messages)


def clear_walk_cache() -> None:
    """Drop the native walk index when the extension is loaded."""
    module = native_module()
    if module is None or not hasattr(module, "clear_walk_cache"):
        return
    module.clear_walk_cache()


def walk_cache_hits() -> int:
    """How many native walks reused the session index."""
    module = native_module()
    if module is None or not hasattr(module, "walk_cache_hits"):
        return 0
    return int(module.walk_cache_hits())


def load_tokenizer(path: str) -> bool:
    """Load a HuggingFace tokenizer file into the native module."""
    module = native_module()
    if module is None or not hasattr(module, "load_tokenizer"):
        return False
    try:
        module.load_tokenizer(path)
    except Exception:
        return False
    return True


def clear_tokenizer() -> None:
    module = native_module()
    if module is None or not hasattr(module, "clear_tokenizer"):
        return
    module.clear_tokenizer()


def tokenizer_loaded() -> bool:
    module = native_module()
    if module is None or not hasattr(module, "tokenizer_loaded"):
        return False
    return bool(module.tokenizer_loaded())


def count_tokens(text: str) -> int | None:
    """Native token count, or None when no tokenizer is loaded."""
    module = native_module()
    if module is None or not hasattr(module, "count_tokens"):
        return None
    if hasattr(module, "tokenizer_loaded") and not module.tokenizer_loaded():
        return None
    try:
        return int(module.count_tokens(text))
    except Exception:
        return None


def count_texts(texts: list[str]) -> list[int] | None:
    """Batch native token counts, or None when no tokenizer is loaded."""
    module = native_module()
    if module is None or not hasattr(module, "count_texts"):
        return None
    if hasattr(module, "tokenizer_loaded") and not module.tokenizer_loaded():
        return None
    try:
        return [int(item) for item in module.count_texts(list(texts))]
    except Exception:
        return None


def read_text_window(
    path: str,
    max_lines: int = -1,
    quality_chars: int = 32768,
    default_lines: int = 400,
) -> dict[str, Any] | None:
    """Read a text window, or None when the extension is unavailable."""
    module = native_module()
    if module is None or not hasattr(module, "read_text_window"):
        return None
    try:
        return module.read_text_window(path, max_lines, quality_chars, default_lines)
    except Exception:
        return None


def match_span(original: str, old_content: str) -> dict[str, Any] | None:
    """Exact or whitespace-aligned span, or None when the extension is unavailable."""
    module = native_module()
    if module is None or not hasattr(module, "match_span"):
        return None
    try:
        return module.match_span(original, old_content)
    except Exception:
        return None


def replace_in_files(
    pattern: str,
    replacement: str,
    path: str,
    file_pattern: str = "*",
    regex: bool = False,
    ignore_case: bool = False,
    dry_run: bool = False,
    max_files: int = 100,
) -> dict[str, Any] | None:
    """Ignore-aware replace, or None when the extension is unavailable."""
    module = native_module()
    if module is None or not hasattr(module, "replace_in_files"):
        return None
    try:
        return module.replace_in_files(
            pattern,
            replacement,
            path,
            file_pattern,
            regex,
            ignore_case,
            dry_run,
            max_files,
        )
    except Exception:
        return None


def local_stage(
    messages: list[dict[str, Any]],
    task_text: str,
    tail_messages: int,
    quality_chars: int,
    keep_recent: int,
    tool_stub_chars: int,
) -> dict[str, Any] | None:
    module = native_module()
    if module is None:
        return None
    return module.local_stage(
        messages,
        task_text,
        tail_messages,
        quality_chars,
        keep_recent,
        tool_stub_chars,
    )
