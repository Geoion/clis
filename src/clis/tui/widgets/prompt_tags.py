"""
Warp-style context tags above the input (branch, path, model).

Pills use ANSI semantic styles so they stay readable on transparent light/dark
backgrounds — avoid opaque hex ``on`` colors.
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static

_SPIN = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_QUIET = ("", "idle", "load failed")
_SECONDS = re.compile(r"(?:^| · )\d+s(?: · |$)")
_SHOWN_QUIET = ("load failed", "confirm")


@dataclass
class ContextTag:
    """One pill/tag shown above the composer."""

    key: str
    label: str
    value: str
    tone: str = "default"  # default | accent | success | warning | muted

    def render_markup(self) -> str:
        # ANSI / theme-friendly styles (no opaque hex backgrounds)
        styles = {
            "default": "bold",
            "accent": "bold cyan",
            "success": "bold green",
            "warning": "bold yellow",
            "muted": "dim",
            "purple": "bold magenta",
        }
        style = styles.get(self.tone, styles["default"])
        text = f"{self.label} {self.value}".strip() if self.label else self.value
        return f"[{style}]{text}[/]"


def _git_branch(cwd: str) -> Optional[str]:
    """Return current branch name, or short sha when detached."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        if result.returncode == 0:
            branch = result.stdout.strip()
            if branch and branch != "HEAD":
                return branch
            # Detached HEAD — show short sha
            sha = subprocess.run(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=1.0,
                check=False,
            )
            if sha.returncode == 0 and sha.stdout.strip():
                return f"detached:{sha.stdout.strip()}"
    except Exception:
        return None
    return None


def _short_path(cwd: str) -> str:
    """Shorten cwd with ~ and ellipsis for the tag strip."""
    path = Path(cwd).expanduser().resolve()
    try:
        home = Path.home().resolve()
        if path == home:
            return "~"
        if home in path.parents or path == home:
            return "~/" + str(path.relative_to(home))
    except Exception:
        pass
    parts = path.parts
    if len(parts) > 3:
        return "…/" + "/".join(parts[-2:])
    return str(path)


def collect_context_tags(
    cwd: Optional[str] = None,
    model: Optional[str] = None,
    session_id: Optional[str] = None,
) -> List[ContextTag]:
    """Gather context tags for the prompt strip."""
    del session_id
    cwd = cwd or os.getcwd()
    tags: List[ContextTag] = []

    branch = _git_branch(cwd)
    if branch:
        tags.append(ContextTag("branch", "⎇", branch, tone="success"))

    tags.append(ContextTag("path", "", _short_path(cwd), tone="accent"))

    if model:
        short_model = model if len(model) <= 28 else model[:25] + "…"
        tags.append(ContextTag("model", "", short_model, tone="muted"))

    return tags


class PromptTags(Horizontal):
    """
    Warp-style input prompt tags above the composer.

    Shows branch, cwd, wait state, and model as pills.
    """

    DEFAULT_CSS = """
    PromptTags {
        height: 1;
        margin: 0 1 0 1;
        padding: 0;
        background: transparent;
        overflow-x: hidden;
    }
    PromptTags #prompt-tags-row {
        height: 1;
        width: 100%;
        color: $text-muted;
        background: transparent;
    }
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._state = "idle"
        self._timing = ""
        self._frame = 0
        self._phase_started = 0.0
        self._row_markup = ""

    def compose(self) -> ComposeResult:
        yield Static("", id="prompt-tags-row", markup=True)

    def on_mount(self) -> None:
        self.set_interval(0.1, self._tick)

    def on_resize(self) -> None:
        self._render_row()

    def update_status(
        self,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        cwd: Optional[str] = None,
        state: Optional[str] = None,
        timing: Optional[str] = None,
    ) -> None:
        """Update the wait phrase, model, or path shown above the composer."""
        del session_id
        refresh = False
        if model is not None:
            self._model = model
            refresh = True
        if cwd is not None:
            self._cwd = cwd
            refresh = True
        if state is not None:
            if state != self._state:
                self._phase_started = time.monotonic()
            self._state = state
            if self._busy():
                self._timing = ""
        if timing is not None:
            self._timing = timing
        if refresh:
            self.refresh_tags(cwd=getattr(self, "_cwd", None), model=getattr(self, "_model", None))
            return
        self._render_row()

    def _tick(self) -> None:
        if not self._busy():
            return
        self._frame = (self._frame + 1) % len(_SPIN)
        self._render_row()

    def _busy(self) -> bool:
        state = self._state or ""
        if state in _QUIET or state.startswith("shell:") or state.startswith("mode:"):
            return False
        return True

    def wait_label(self) -> str:
        """Spinner and wait phrase after the path. Empty while idle."""
        if self._busy():
            return f"{_SPIN[self._frame]} {self._shown_state()}".strip()
        state = self._state or ""
        if state in _SHOWN_QUIET:
            return state
        return ""

    def _shown_state(self) -> str:
        state = self._state or ""
        if not self._busy() or _SECONDS.search(state) or self._phase_started <= 0:
            return state
        elapsed = int(time.monotonic() - self._phase_started)
        if elapsed >= 1:
            return f"{state} · {elapsed}s"
        return state

    def refresh_tags(
        self,
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        rate: Optional[str] = None,
        todos: Optional[int] = None,
    ) -> None:
        """Recompute context tags. ``rate`` is tok/s, shown after the folder."""
        if cwd is not None:
            self._cwd = cwd
        if model is not None:
            self._model = model
        if rate is not None:
            self._rate = rate
        if todos is not None:
            self._todos = todos
        self._tags = collect_context_tags(
            cwd=getattr(self, "_cwd", None),
            model=getattr(self, "_model", None),
            session_id=session_id,
        )
        self._render_row()

    def _render_row(self) -> None:
        tags = getattr(self, "_tags", None)
        if not tags:
            return
        shown_rate = getattr(self, "_rate", "")
        open_todos = getattr(self, "_todos", 0)
        wait = self.wait_label()
        timing = "" if self._busy() else getattr(self, "_timing", "")
        path_budget = self._path_budget(tags, shown_rate, open_todos, wait, timing)
        parts: List[str] = []
        for tag in tags:
            value = tag.value
            if tag.key == "path" and path_budget and len(value) > path_budget:
                value = "…" + value[-(path_budget - 1) :] if path_budget > 1 else "…"
            shown = ContextTag(tag.key, tag.label, value, tag.tone)
            parts.append(shown.render_markup())
            if tag.key == "path" and wait:
                parts.append(f"[bold]{wait}[/]")
            if tag.key == "path" and shown_rate:
                parts.append(f"[dim]{shown_rate}[/]")
            if tag.key == "path" and timing:
                parts.append(f"[dim]{timing}[/]")
        if open_todos:
            parts.append(f"[dim]todo {open_todos}[/]")
        sep = "[dim] · [/]"
        markup = sep.join(parts)
        self._row_markup = markup
        try:
            self.query_one("#prompt-tags-row", Static).update(markup)
        except Exception:
            return

    def _path_budget(
        self,
        tags: List[ContextTag],
        rate: str,
        todos: int,
        wait: str,
        timing: str = "",
    ) -> int:
        try:
            row = self.query_one("#prompt-tags-row", Static)
        except Exception:
            return 0
        width = row.size.width
        if width <= 0:
            return 0
        used = 0
        path_len = 0
        pieces = 0
        for tag in tags:
            text = f"{tag.label} {tag.value}".strip() if tag.label else tag.value
            if tag.key == "path":
                path_len = len(text)
            else:
                used += len(text)
            pieces += 1
        extras = [item for item in (wait, rate, timing, f"todo {todos}" if todos else "") if item]
        used += sum(len(item) for item in extras)
        pieces += len(extras)
        if pieces > 1:
            used += 3 * (pieces - 1)
        room = width - used
        if path_len <= room:
            return 0
        return max(1, room)
