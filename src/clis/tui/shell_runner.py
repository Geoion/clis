"""Run commands through the user's default shell profile (no LLM)."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import Optional

from clis.utils.platform import get_shell


@dataclass
class ShellResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    shell: str
    cwd: str

    @property
    def output(self) -> str:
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
    timeout: Optional[float] = 120.0,
) -> ShellResult:
    """
    Execute a command with the user's default shell profile loaded.

    Uses ``$SHELL -lc`` so zsh/bash startup files apply (like a normal terminal).
    """
    cwd = cwd or os.getcwd()
    shell = resolve_shell_path()
    # -l: login shell (load profile); -c: run command string
    # On Windows powershell this path differs; keep simple for unix first.
    try:
        completed = subprocess.run(
            [shell, "-lc", command],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=os.environ.copy(),
        )
        return ShellResult(
            command=command,
            exit_code=completed.returncode,
            stdout=completed.stdout or "",
            stderr=completed.stderr or "",
            shell=shell,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        err = (exc.stderr or "") if isinstance(exc.stderr, str) else ""
        return ShellResult(
            command=command,
            exit_code=124,
            stdout=out,
            stderr=(err + f"\nCommand timed out after {timeout}s").strip(),
            shell=shell,
            cwd=cwd,
        )
    except Exception as exc:
        return ShellResult(
            command=command,
            exit_code=1,
            stdout="",
            stderr=str(exc),
            shell=shell,
            cwd=cwd,
        )
