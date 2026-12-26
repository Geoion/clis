"""Optional permission tiers for headless ``clis -p`` runs.

The default tier is ``full`` and keeps the current auto-approve behavior.
``workspace`` and ``readonly`` must be selected explicitly. These checks
are best-effort: ``execute_command`` still runs through a shell, so a
determined command can bypass string matching. They are not a sandbox.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Dict, List, Optional, Sequence

HEADLESS_PERMISSIONS = ("full", "workspace", "readonly")

_WRITE_TOOLS = frozenset(
    {
        "write_file",
        "edit_file",
        "delete_file",
        "search_replace",
        "insert_code",
        "delete_lines",
    }
)
_READ_TOOLS = frozenset(
    {
        "read_file",
        "grep",
        "list_files",
        "file_tree",
        "get_symbols",
        "search_files",
        "get_file_info",
        "find_definition",
        "find_references",
        "codebase_search",
        "read_lints",
        "lsp_definition",
        "lsp_references",
        "check_command",
        "get_env",
        "list_processes",
        "system_info",
        "list_terminals",
        "read_terminal_output",
        "todo_write",
    }
)
_NETWORK_TOOLS = frozenset({"http_request", "check_port"})
_MUTATING_TOOLS = frozenset({"start_service"})

_PRIVILEGE = re.compile(
    r"(^|[\n;|&]|&&|\|\|)\s*(sudo|su|doas|pkexec)\b",
    re.IGNORECASE,
)
_NETWORK_CMD = re.compile(
    r"(^|[\n;|&]|&&|\|\|)\s*(curl|wget|ssh|scp|sftp|nc|ncat|netcat|telnet)\b"
    r"|\bgit\s+(push|pull|fetch|clone)\b"
    r"|\b(pip3?|npm|yarn|pnpm|uv)\s+(install|add)\b",
    re.IGNORECASE,
)
_DISK_DESTROY = re.compile(
    r"\b(mkfs(\.\w+)?|dd)\b|\brm\s+(-[a-zA-Z]*f[a-zA-Z]*\s+)*(/|~|/home|/usr|/etc|/var|/boot)\b",
    re.IGNORECASE,
)
_PIPE_TO_SHELL = re.compile(
    r"\|\s*(sudo\s+)?(ba)?sh\b|\|\s*(sudo\s+)?(zsh|dash|ksh|fish)\b",
    re.IGNORECASE,
)
_FILE_REDIRECT = re.compile(r"(^|[^<>&])>>?\s*([^&\s;|]+)")
_TEE_TARGET = re.compile(r"(^|[\s;|&])tee(?:\s+-a)?\s+([^\s;|&]+)", re.IGNORECASE)
_FIND_WRITE = re.compile(r"\s-(delete|exec|execdir|ok|okdir|fprint|fprintf|fls)\b")
_GIT_READONLY = frozenset(
    {
        "status",
        "log",
        "diff",
        "show",
        "blame",
        "rev-parse",
        "describe",
        "ls-files",
        "ls-tree",
        "cat-file",
        "grep",
        "shortlog",
        "whatchanged",
    }
)
_READONLY_BINS = frozenset(
    {
        "ls",
        "pwd",
        "cat",
        "head",
        "tail",
        "find",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "which",
        "whereis",
        "file",
        "stat",
        "wc",
        "tree",
        "du",
        "df",
        "ps",
        "echo",
        "printf",
        "true",
        "false",
        "test",
        "[",
        "uname",
        "whoami",
        "id",
        "date",
        "basename",
        "dirname",
        "realpath",
        "readlink",
        "sort",
        "uniq",
        "cut",
        "tr",
        "diff",
        "cmp",
        "md5sum",
        "sha256sum",
        "nl",
        "column",
        "git",
    }
)
_SAFE_REDIRECT_TARGETS = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})
_COPY_BINS = frozenset({"cp", "mv", "install", "ln"})


def normalize_headless_permission(value: Optional[str]) -> str:
    """Return a known tier. Empty values keep the current ``full`` default."""
    cleaned = (value or "full").strip().lower()
    if cleaned in HEADLESS_PERMISSIONS:
        return cleaned
    return ""


def path_inside_workspace(path: str, workspace: str) -> bool:
    """True when ``path`` resolves inside ``workspace``, following symlinks."""
    if not workspace:
        return False
    try:
        root = Path(workspace).expanduser().resolve()
        raw = Path(path or ".").expanduser()
        target = raw if raw.is_absolute() else (root / raw)
        target = target.resolve()
        target.relative_to(root)
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def headless_denial(
    permission: str,
    tool_name: str,
    arguments: Dict,
    workspace: str,
) -> str:
    """Return a denial reason, or an empty string when the call may proceed."""
    tier = normalize_headless_permission(permission)
    if not tier:
        return f"Unknown headless permission tier: {permission}"
    if tier == "full":
        return ""
    if tool_name in _READ_TOOLS:
        return ""
    if tool_name in _NETWORK_TOOLS:
        return (
            f"Headless {tier} permission refuses network tool {tool_name}. "
            "Select --permission full to keep the previous unrestricted behavior."
        )
    if tool_name in _MUTATING_TOOLS:
        return f"Headless {tier} permission refuses {tool_name}."
    if tool_name in _WRITE_TOOLS:
        return _deny_write(tier, tool_name, arguments, workspace)
    if tool_name == "execute_command":
        return _deny_command(tier, arguments, workspace)
    return (
        f"Headless {tier} permission refuses tool {tool_name}. "
        "Only read tools, workspace writes, and inspected commands are allowed."
    )


def _deny_write(tier: str, tool_name: str, arguments: Dict, workspace: str) -> str:
    if tier == "readonly":
        return f"Headless readonly permission refuses {tool_name}. " "This run cannot write files."
    path = str(arguments.get("path") or arguments.get("file") or ".")
    if path_inside_workspace(path, workspace):
        return ""
    return f"Headless workspace permission refuses {tool_name} outside the workspace: {path}"


def _deny_command(tier: str, arguments: Dict, workspace: str) -> str:
    command = str(arguments.get("command") or "")
    if not command.strip():
        return "Headless permission refuses an empty shell command."
    danger = _dangerous_command(command)
    if danger:
        return f"Headless {tier} permission refuses this command: {danger}"
    workdir = str(arguments.get("working_directory") or workspace or ".")
    if not path_inside_workspace(workdir, workspace):
        return (
            f"Headless {tier} permission refuses a working directory outside "
            f"the workspace: {workdir}"
        )
    outside = _outside_write_reason(command, workdir, workspace)
    if outside:
        return f"Headless {tier} permission refuses a write outside the workspace: {outside}"
    if tier == "readonly" and not _command_looks_readonly(command):
        return (
            "Headless readonly permission refuses this command. "
            "Only inspected read-only commands are allowed."
        )
    return ""


def _dangerous_command(command: str) -> str:
    if _PRIVILEGE.search(command):
        return "privilege escalation (sudo/su/doas/pkexec)"
    if _NETWORK_CMD.search(command):
        return "network or remote package/git operation"
    if _DISK_DESTROY.search(command):
        return "disk or recursive root delete pattern"
    if _PIPE_TO_SHELL.search(command):
        return "pipe into a shell"
    if "$(" in command or "`" in command:
        return "command substitution"
    return ""


def _outside_write_reason(command: str, workdir: str, workspace: str) -> str:
    for target in _redirect_targets(command):
        if target in _SAFE_REDIRECT_TARGETS:
            continue
        resolved = _resolve_against(target, workdir)
        if not path_inside_workspace(str(resolved), workspace):
            return target
    for target in _copy_destinations(command):
        resolved = _resolve_against(target, workdir)
        if not path_inside_workspace(str(resolved), workspace):
            return target
    return ""


def _redirect_targets(command: str) -> List[str]:
    found: List[str] = []
    for match in _FILE_REDIRECT.finditer(command):
        found.append(_strip_quotes(match.group(2)))
    for match in _TEE_TARGET.finditer(command):
        found.append(_strip_quotes(match.group(2)))
    return found


def _copy_destinations(command: str) -> List[str]:
    destinations: List[str] = []
    for stage in _split_stages(command):
        tokens = _tokens(stage)
        if not tokens:
            continue
        name = Path(tokens[0]).name
        if name not in _COPY_BINS:
            continue
        args = [token for token in tokens[1:] if not token.startswith("-")]
        if args:
            destinations.append(args[-1])
    return destinations


def _command_looks_readonly(command: str) -> bool:
    if _FILE_REDIRECT.search(command) or _TEE_TARGET.search(command):
        return False
    stages = _split_stages(command)
    if not stages:
        return False
    return all(_stage_looks_readonly(stage) for stage in stages)


def _stage_looks_readonly(stage: str) -> bool:
    tokens = _tokens(stage)
    if not tokens:
        return False
    binary = Path(tokens[0]).name
    if binary not in _READONLY_BINS:
        return False
    joined = " ".join(tokens)
    if binary == "find" and _FIND_WRITE.search(" " + joined):
        return False
    if binary == "git":
        return _git_looks_readonly(tokens[1:])
    return True


def _git_looks_readonly(args: Sequence[str]) -> bool:
    cleaned = [item for item in args if item != "--"]
    while cleaned and cleaned[0].startswith("-"):
        cleaned = cleaned[1:]
    if not cleaned:
        return True
    action = cleaned[0]
    if action == "branch":
        rest = cleaned[1:]
        return all(item.startswith("-") for item in rest)
    return action in _GIT_READONLY


def _split_stages(command: str) -> List[str]:
    parts = re.split(r"\s*(?:&&|\|\||[;|\n])\s*", command)
    return [part.strip() for part in parts if part.strip()]


def _tokens(stage: str) -> List[str]:
    try:
        return shlex.split(stage, posix=True)
    except ValueError:
        return stage.split()


def _resolve_against(path: str, workdir: str) -> Path:
    raw = Path(path).expanduser()
    if raw.is_absolute():
        return raw
    base = Path(workdir or ".").expanduser()
    return base / raw


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value
