"""Token budgets for local long-context models.

The context window is a hard ceiling. A single file or tool result uses a
fixed quality cap so a 256k window is not filled with one log.
"""

from __future__ import annotations

# One evidence block. Sparse attention fully reads about 2048 tokens;
# 8k is enough for a titled code span and still leaves room for several blocks.
QUALITY_FILE_TOKENS = 8192
QUALITY_TOOL_TOKENS = 4096
QUALITY_TOTAL_TOOL_TOKENS = 16384

# Room for thinking plus the final answer, then a buffer before the hard wall.
RESERVED_OUTPUT_TOKENS = 16384
COMPACT_BUFFER_TOKENS = 13312

CHARS_PER_TOKEN = 4

# Local agent steps. Cloud max_tokens stays at its own default.
LOCAL_AGENT_MAX_TOKENS = 8192
LOCAL_AGENT_MAX_TOKENS_CAP = 16384
LOCAL_PREFILL_TIMEOUT_SECONDS = 600

# Compaction summary. Thinking is off for this call, so the cap is the summary itself.
SUMMARY_MAX_TOKENS = 2048


def file_chunk_threshold(window_size: int, reserved_tokens: int, manual: int) -> int:
    """Return the file-block cap in tokens.

    ``manual`` overrides the quality cap when it is greater than zero.
    The result never exceeds the tokens left in the window.
    """
    cap = manual if manual > 0 else QUALITY_FILE_TOKENS
    hard = max(1, int(window_size) - int(reserved_tokens))
    return min(cap, hard)


def compact_threshold(actual_window: int) -> int:
    """Token count at which conversation compaction should start."""
    return max(1024, int(actual_window) - RESERVED_OUTPUT_TOKENS - COMPACT_BUFFER_TOKENS)


def chars_for_tokens(tokens: int) -> int:
    return max(1, int(tokens) * CHARS_PER_TOKEN)


def count_tokens(text: str, empty_floor: int = 1) -> int:
    """Count tokens with the runtime tokenizer, or with characters.

    ``empty_floor`` matches the previous character estimate: message bodies
    counted at least one token, reasoning counted zero when empty.
    """
    from clis.config.runtime_tokenizer import runtime_count

    counted = runtime_count(text)
    if counted is not None:
        return counted
    counted = len(text) // CHARS_PER_TOKEN
    if empty_floor:
        return max(empty_floor, counted)
    return counted
