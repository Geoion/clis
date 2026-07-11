"""Warp-style context tags above the input (branch, path, env, version)."""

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

from clis import __version__ as CLIS_FALLBACK_VERSION

try:
    from importlib.metadata import version as _pkg_version

    CLIS_VERSION = _pkg_version("clis")
except Exception:
    CLIS_VERSION = CLIS_FALLBACK_VERSION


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
    ) -> None:
        """Recompute and redraw context tags."""
        tags = collect_context_tags(cwd=cwd, model=model, session_id=session_id)
        sep = "[dim] · [/]"
        line = sep.join(t.render_markup() for t in tags)
        self.query_one("#prompt-tags-row", Static).update(line)
