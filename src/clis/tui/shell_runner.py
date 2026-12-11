"""
Run commands through the user's default shell profile (shell mode — no LLM).

Uses ``$SHELL -lc`` so login/startup files apply (zshrc, bashrc, …),
similar to typing in a normal interactive terminal.
"""

from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from typing import List, Optional

from clis.utils.platform import get_shell

# Match Oh My Pi–style default shell timeout shown in the output card footer
DEFAULT_SHELL_TIMEOUT = 300.0


@dataclass
class ShellResult:
    """Captured result of a profile-backed shell invocation."""

    command: str
    exit_code: int
    stdout: str
    stderr: str
    shell: str
    cwd: str
    # Wall-clock seconds for the card footer (⟦Wall: …⟧)
    wall_s: float = 0.0
    timeout_s: float = DEFAULT_SHELL_TIMEOUT

    @property
    def output(self) -> str:
        """Prefer stdout; append stderr; fallback to exit code note."""
        parts = []
        if self.stdout.strip():
            parts.append(self.stdout.rstrip())
        if self.stderr.strip():
            parts.append(self.stderr.rstrip())
        if not parts:
            parts.append(f"(exit {self.exit_code})")
        return "\n".join(parts)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def output_lines(self) -> List[str]:
        text = self.output
        if not text:
            return []
        return text.splitlines()


def resolve_shell_path() -> str:
    """Return path to the user's login shell (e.g. /bin/zsh)."""
    shell_env = os.environ.get("SHELL", "").strip()
    if shell_env and os.path.isfile(shell_env) and os.access(shell_env, os.X_OK):
        return shell_env
    name = get_shell()
    for candidate in (f"/bin/{name}", f"/usr/bin/{name}", name):
        if candidate == name or (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
            return candidate
    return "/bin/sh"


def run_in_user_shell(
    command: str,
    cwd: Optional[str] = None,
    timeout: Optional[float] = DEFAULT_SHELL_TIMEOUT,
) -> ShellResult:
    """
    Execute a command with the user's default shell profile loaded.

    Uses ``$SHELL -lc`` so zsh/bash startup files apply (like a normal terminal).
    """
    cwd = cwd or os.getcwd()
    shell = resolve_shell_path()
    timeout_s = float(timeout) if timeout is not None else DEFAULT_SHELL_TIMEOUT
    started = time.perf_counter()
    # -l: login shell (load profile); -c: run command string
    try:
        completed = subprocess.run(
            [shell, "-lc", command],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=os.environ.copy(),
        )
        wall = time.perf_counter() - started
        return ShellResult(
            command=command,
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            shell=shell,
            cwd=cwd,
            wall_s=wall,
            timeout_s=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        wall = time.perf_counter() - started
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        return ShellResult(
            command=command,
            exit_code=124,
            stdout=out,
            stderr=(err + f"\nCommand timed out after {timeout_s}s").strip(),
            shell=shell,
            cwd=cwd,
            wall_s=wall,
            timeout_s=timeout_s,
        )
    except Exception as exc:
        wall = time.perf_counter() - started
        return ShellResult(
            command=command,
            exit_code=1,
            stdout="",
            stderr=str(exc),
            shell=shell,
            cwd=cwd,
            wall_s=wall,
            timeout_s=timeout_s,
        )
