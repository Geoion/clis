"""
Warp-style context tags above the input (branch, path, env, version, …).

Pills use ANSI semantic styles so they stay readable on transparent light/dark
backgrounds — avoid opaque hex ``on`` colors.
"""

from __future__ import annotations

import os
import platform
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.widgets import Static

from clis import __version__ as CLIS_VERSION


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


def _python_env_label() -> str:
    """Prefer venv/conda name + short Python version."""
    # Prefer venv name when VIRTUAL_ENV is set
    venv = os.environ.get("VIRTUAL_ENV") or os.environ.get("CONDA_DEFAULT_ENV")
    py = f"{sys.version_info.major}.{sys.version_info.minor}"
    if venv:
        name = Path(venv).name
        if name in ("venv", ".venv", "env", ".env"):
            name = Path(venv).parent.name
        return f"{name} · py{py}"
    return f"py{py}"


def collect_context_tags(
    cwd: Optional[str] = None,
    model: Optional[str] = None,
    session_id: Optional[str] = None,
) -> List[ContextTag]:
    """Gather context tags for the prompt strip."""
    cwd = cwd or os.getcwd()
    tags: List[ContextTag] = []

    branch = _git_branch(cwd)
    if branch:
        tags.append(ContextTag("branch", "⎇", branch, tone="success"))

    tags.append(ContextTag("path", "", _short_path(cwd), tone="accent"))
    tags.append(ContextTag("env", "", _python_env_label(), tone="warning"))
    tags.append(ContextTag("version", "clis", CLIS_VERSION, tone="purple"))

    if model:
        short_model = model if len(model) <= 28 else model[:25] + "…"
        tags.append(ContextTag("model", "", short_model, tone="muted"))

    system = platform.system().lower()
    if system == "darwin":
        system = "macos"
    tags.append(ContextTag("os", "", system, tone="muted"))

    if session_id:
        tags.append(ContextTag("session", "sess", session_id[:8], tone="muted"))

    return tags


class PromptTags(Horizontal):
    """
    Warp-style input prompt tags above the composer.

    Shows branch, cwd, Python/env, CLIS version, model, OS as pills.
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

    def compose(self) -> ComposeResult:
        yield Static("", id="prompt-tags-row", markup=True)

    def refresh_tags(
        self,
        cwd: Optional[str] = None,
        model: Optional[str] = None,
        session_id: Optional[str] = None,
        rate: Optional[str] = None,
        todos: Optional[int] = None,
    ) -> None:
        """Recompute context tags. ``rate`` is tok/s, shown after the folder."""
        if rate is not None:
            self._rate = rate
        if todos is not None:
            self._todos = todos
        tags = collect_context_tags(cwd=cwd, model=model, session_id=session_id)
        parts: List[str] = []
        shown_rate = getattr(self, "_rate", "")
        open_todos = getattr(self, "_todos", 0)
        for tag in tags:
            parts.append(tag.render_markup())
            if tag.key == "path" and shown_rate:
                parts.append(f"[dim]{shown_rate}[/]")
        if open_todos:
            parts.append(f"[dim]todo {open_todos}[/]")
        sep = "[dim] · [/]"
        self.query_one("#prompt-tags-row", Static).update(sep.join(parts))
