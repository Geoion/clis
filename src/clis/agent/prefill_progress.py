"""Live wait status for a local model step.

Occupancy uses the packed estimate. Strata can also report how far the
current prompt read has gone. Other runtimes only have the estimate and
the seconds already spent waiting.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

import requests

from clis.agent.providers.local_openai import server_origin

logger = logging.getLogger(__name__)

POLL_SECONDS = 0.25
POLL_TIMEOUT = 0.4


def format_token_count(tokens: int) -> str:
    """Render a token count as ``12.4k`` once it reaches 1024."""
    value = max(0, int(tokens))
    if value < 1024:
        return str(value)
    scaled = value / 1024.0
    if abs(scaled - round(scaled)) < 0.05:
        return f"{int(round(scaled))}k"
    return f"{scaled:.1f}k"


def format_occupancy(packed: int, window: int) -> str:
    """Packed tokens against the live window, such as ``12.4k / 256k``."""
    return f"{format_token_count(packed)} / {format_token_count(window)}"


def format_wait_status(
    *,
    phase: str,
    packed_tokens: int = 0,
    window: int = 0,
    elapsed_s: float = 0.0,
    prompt_read: Optional[int] = None,
    prompt_total: Optional[int] = None,
    tool: str = "",
) -> str:
    """One status-bar phrase for the current wait."""
    occupancy = format_occupancy(packed_tokens, window) if window else ""
    if phase == "starting":
        return "starting"
    if phase == "preparing":
        return "preparing runtime"
    if phase == "packing":
        return "packing"
    if phase == "compacting":
        return "compacting"
    if phase == "confirm":
        return "confirm"
    if phase == "thinking":
        return "thinking"
    if phase == "writing":
        return "writing"
    if phase == "tool":
        name = (tool or "").strip()
        return f"tool {name}" if name else "writing"
    if phase == "reading":
        if prompt_read is not None and prompt_total:
            head = f"reading {format_token_count(prompt_read)}/{format_token_count(prompt_total)}"
        else:
            waited = f"{int(elapsed_s)}s" if elapsed_s >= 1 else ""
            estimate = f"~{format_token_count(packed_tokens)}" if packed_tokens else ""
            parts = ["reading"]
            if estimate:
                parts.append(estimate)
            if waited:
                parts.append(waited)
            head = " ".join(parts) if len(parts) == 1 else f"{parts[0]} {' · '.join(parts[1:])}"
        if occupancy:
            return f"{head} · {occupancy}"
        return head
    if occupancy:
        return occupancy
    return phase or "running"


def parse_strata_progress(payload: Any) -> Dict[str, Any]:
    """Pull prompt-read counters out of a Strata metrics or status payload."""
    found: Dict[str, Any] = {}
    if not isinstance(payload, dict):
        return found
    live = payload.get("live")
    source = live if isinstance(live, dict) else payload
    phase = source.get("phase") or payload.get("phase")
    if isinstance(phase, str) and phase:
        found["phase"] = phase
    for key in ("prompt_read", "prompt_total", "generated"):
        value = source.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            found[key] = int(value)
    tool = source.get("tool") or payload.get("tool")
    if isinstance(tool, str) and tool:
        found["tool"] = tool
    slots = payload.get("slots")
    if "prompt_total" not in found and isinstance(slots, list) and slots:
        first = slots[0] if isinstance(slots[0], dict) else {}
        total = first.get("n_prompt_tokens")
        if isinstance(total, (int, float)) and total > 0:
            found["prompt_total"] = int(total)
    return found


def live_wait_phase(progress: Dict[str, Any]) -> Optional[str]:
    """Map a Strata live payload to thinking, writing, or tool.

    Prompt-read stays ``None`` so the caller can keep the reading status.
    Tool-call generation often emits no text deltas, so the live phase is
    the only signal that the wait has left prefill.
    """
    phase = str(progress.get("phase") or "").strip().lower()
    tool = str(progress.get("tool") or "").strip()
    generated = progress.get("generated")
    if "reading" in phase:
        return None
    if tool or "tool call" in phase:
        return "tool"
    if "think" in phase:
        return "thinking"
    if "writ" in phase or "answer" in phase:
        return "writing"
    if isinstance(generated, int) and generated > 0:
        return "thinking"
    return None


def poll_strata_progress(base_url: str, headers: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Read Strata prompt progress. A failed poll returns an empty dict."""
    origin = server_origin(base_url or "")
    if not origin:
        return {}
    request_headers = dict(headers or {})
    for path in ("/metrics", "/status"):
        try:
            response = requests.get(
                origin.rstrip("/") + path,
                headers=request_headers,
                timeout=POLL_TIMEOUT,
            )
        except Exception as exc:
            logger.debug("Strata progress poll failed for %s: %s", path, exc)
            continue
        if response.status_code != 200:
            continue
        try:
            parsed = parse_strata_progress(response.json())
        except ValueError:
            continue
        if parsed:
            return parsed
    return {}
