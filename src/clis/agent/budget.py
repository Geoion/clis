"""Turn-level wall-clock and token budgets.

Defaults stay off so interactive turns keep the current step cap only.
A positive limit can come from llm.yaml, CLIS_MAX_SECONDS / CLIS_MAX_TOKENS,
or ``clis -p --max-seconds/--max-tokens``.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

from clis.session.models import Session

OUTCOME_COMPLETED = "completed"
OUTCOME_STEP_CAP = "step_cap"
OUTCOME_WALL_CLOCK = "wall_clock"
OUTCOME_TOKEN_BUDGET = "token_budget"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_ERROR = "error"

INCOMPLETE_OUTCOMES = frozenset(
    {OUTCOME_STEP_CAP, OUTCOME_WALL_CLOCK, OUTCOME_TOKEN_BUDGET}
)
# Distinct from 1 (error), 2 (`clis run` stub), and 130 (cancel).
EXIT_INCOMPLETE = 3

_WARN_RATIO = 0.85
_BUDGET_STEER = (
    "Turn budget is nearly used. Stop exploring. Reply with what changed and what is still open. "
    "Call a tool only to verify one command."
)
_BUDGET_NOTICE = "Nearing the turn budget; asking for a summary."


def _positive_number(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number <= 0:
        return 0.0
    return number


def _env_limit(name: str) -> Optional[float]:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return None
    return _positive_number(raw)


class TurnBudget:
    """Wall clock, token totals, and step count for one user turn."""

    def __init__(
        self,
        *,
        max_wall_seconds: float = 0.0,
        max_total_tokens: int = 0,
        warn_ratio: float = _WARN_RATIO,
    ) -> None:
        self.max_wall_seconds = _positive_number(max_wall_seconds)
        self.max_total_tokens = int(_positive_number(max_total_tokens))
        self.warn_ratio = warn_ratio if 0 < warn_ratio < 1 else _WARN_RATIO
        self.started = 0.0
        self.steps = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._warned = False

    def start(self) -> None:
        """Start the wall clock after runtime load, at the beginning of packing."""
        self.started = time.monotonic()

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def elapsed(self) -> float:
        if not self.started:
            return 0.0
        return max(0.0, time.monotonic() - self.started)

    def remaining_seconds(self) -> Optional[float]:
        if self.max_wall_seconds <= 0:
            return None
        return max(0.0, self.max_wall_seconds - self.elapsed())

    def wall_expired(self) -> bool:
        remaining = self.remaining_seconds()
        return remaining is not None and remaining <= 0

    def tokens_exhausted(self) -> bool:
        return self.max_total_tokens > 0 and self.total_tokens >= self.max_total_tokens

    def add_usage(self, prompt_tokens: int = 0, completion_tokens: int = 0) -> None:
        self.prompt_tokens += max(0, int(prompt_tokens or 0))
        self.completion_tokens += max(0, int(completion_tokens or 0))

    def note_step(self) -> None:
        self.steps += 1

    def limit_hit(self) -> Optional[str]:
        """Return the outcome that should stop another model call, if any."""
        if self.wall_expired():
            return OUTCOME_WALL_CLOCK
        if self.tokens_exhausted():
            return OUTCOME_TOKEN_BUDGET
        return None

    def near_limit_steer(self) -> Optional[tuple]:
        """One tail reminder when a configured budget is nearly used."""
        if self._warned:
            return None
        near_wall = (
            self.max_wall_seconds > 0 and self.elapsed() >= self.max_wall_seconds * self.warn_ratio
        )
        near_tokens = (
            self.max_total_tokens > 0
            and self.total_tokens >= int(self.max_total_tokens * self.warn_ratio)
        )
        if not near_wall and not near_tokens:
            return None
        self._warned = True
        return (_BUDGET_STEER, _BUDGET_NOTICE)

    def clamp_timeout(self, timeout: int) -> int:
        """Keep one command from running past the remaining wall clock."""
        remaining = self.remaining_seconds()
        if remaining is None:
            return timeout
        if remaining <= 0:
            return 1
        return max(1, min(int(timeout), int(remaining) or 1))

    def snapshot(self) -> Dict[str, Any]:
        return {
            "steps": self.steps,
            "elapsed_s": round(self.elapsed(), 3),
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "max_wall_seconds": self.max_wall_seconds,
            "max_total_tokens": self.max_total_tokens,
        }


def resolve_turn_budget(
    config: Any,
    *,
    max_wall_seconds: Optional[float] = None,
    max_total_tokens: Optional[int] = None,
) -> TurnBudget:
    """CLI overrides beat environment variables, which beat llm.yaml."""
    budget_cfg = getattr(config, "budget", None)
    wall = _positive_number(getattr(budget_cfg, "max_wall_seconds", 0) if budget_cfg else 0)
    tokens = int(_positive_number(getattr(budget_cfg, "max_total_tokens", 0) if budget_cfg else 0))
    env_wall = _env_limit("CLIS_MAX_SECONDS")
    env_tokens = _env_limit("CLIS_MAX_TOKENS")
    if env_wall is not None:
        wall = env_wall
    if env_tokens is not None:
        tokens = int(env_tokens)
    if max_wall_seconds is not None:
        wall = _positive_number(max_wall_seconds)
    if max_total_tokens is not None:
        tokens = int(_positive_number(max_total_tokens))
    return TurnBudget(max_wall_seconds=wall, max_total_tokens=tokens)


def unfinished_todos(session: Session) -> List[str]:
    items = []
    for item in session.todos or []:
        if item.get("status") == "done":
            continue
        text = str(item.get("content") or item.get("id") or "").strip()
        if text:
            items.append(text)
    return items


def last_failed_tool(session: Session) -> str:
    for message in reversed(session.messages or []):
        if message.role != "tool":
            continue
        if message.meta.get("success") is False:
            return str(message.meta.get("tool") or message.name or "tool")
        return ""
    return ""


def completed_hint(session: Session) -> str:
    """Note open todos after a normal finish. Outcome stays completed."""
    open_todos = unfinished_todos(session)
    if not open_todos:
        return ""
    return "Open todos remain: " + "; ".join(open_todos)


def incomplete_report(
    outcome: str,
    session: Session,
    budget: TurnBudget,
    *,
    partial: str = "",
) -> str:
    """Deterministic unfinished-turn report. Does not ask the model."""
    files = [str(path) for path in (session.task_state.files_written or []) if str(path).strip()]
    open_todos = unfinished_todos(session)
    failed = last_failed_tool(session)
    lines = [
        f"Turn incomplete: {outcome}",
        f"Steps: {budget.steps}",
        f"Elapsed: {budget.elapsed():.1f}s",
        (
            "Tokens: "
            f"{budget.total_tokens} "
            f"(prompt {budget.prompt_tokens}, completion {budget.completion_tokens})"
        ),
        "Files written: " + (", ".join(files) if files else "none"),
        "Unfinished todos: " + ("; ".join(open_todos) if open_todos else "none"),
        "Last failed tool: " + (failed or "none"),
    ]
    text = (partial or "").strip()
    if text:
        lines.extend(["", "Partial reply:", text])
    return "\n".join(lines)
