"""Built-in command registry (command-mode), searchable like Claude Code /model."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class SlashCommand:
    name: str
    description: str
    handler_key: str  # mapped inside the app


COMMANDS: Dict[str, SlashCommand] = {
    "help": SlashCommand("help", "Show available commands", "help"),
    "model": SlashCommand("model", "Show or set the active LLM model", "model"),
    "config": SlashCommand("config", "Show configuration summary", "config"),
    "session": SlashCommand("session", "Show current session info", "session"),
    "new": SlashCommand("new", "Start a new session", "new"),
    "resume": SlashCommand("resume", "Resume a session: resume <id>", "resume"),
    "clear": SlashCommand("clear", "Clear the message view", "clear"),
    "doctor": SlashCommand("doctor", "Run environment health checks", "doctor"),
    "version": SlashCommand("version", "Show CLIS version", "version"),
    "exit": SlashCommand("exit", "Exit CLIS", "exit"),
    "quit": SlashCommand("quit", "Exit CLIS", "quit"),
}


def parse_slash(text: str) -> Optional[Tuple[str, str]]:
    """
    Parse a slash or bare command name.

    Accepts ``/help``, ``help``, ``model gpt-4``, etc.
    """
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith("/"):
        stripped = stripped[1:].strip()
        if not stripped:
            return ("help", "")
    parts = stripped.split(maxsplit=1)
    name = parts[0].lower()
    arg = parts[1] if len(parts) > 1 else ""
    return name, arg


def resolve(name: str) -> Optional[SlashCommand]:
    return COMMANDS.get(name.lower())


def search_commands(query: str, limit: int = 8) -> List[SlashCommand]:
    """
    Fuzzy-ish filter of built-in commands for command mode.

    Empty query returns the full catalog (minus quit alias).
    """
    q = query.strip().lstrip("/").lower()
    items = [c for c in COMMANDS.values() if c.name != "quit"]
    if not q:
        return items[:limit]

    scored: List[Tuple[int, SlashCommand]] = []
    for cmd in items:
        name = cmd.name
        desc = cmd.description.lower()
        if name.startswith(q):
            score = 0
        elif q in name:
            score = 1
        elif q in desc:
            score = 2
        else:
            continue
        scored.append((score, cmd))
    scored.sort(key=lambda x: (x[0], x[1].name))
    return [c for _, c in scored[:limit]]


def format_command_matches(matches: List[SlashCommand], query: str = "") -> str:
    """Render a compact match list for the suggest panel / transcript."""
    if not matches:
        q = query.strip() or "(empty)"
        return f"No commands matching {q!r}. Try /help"
    lines = ["Built-in commands (Enter to run):", ""]
    for cmd in matches:
        lines.append(f"  /{cmd.name:<10} {cmd.description}")
    return "\n".join(lines)


def list_help() -> str:
    """Format help text for built-in commands and modes."""
    lines = ["Built-in commands (command mode):", ""]
    for cmd in COMMANDS.values():
        if cmd.name == "quit":
            continue
        lines.append(f"  /{cmd.name:<10} {cmd.description}")
    lines.append("")
    lines.append("Modes:")
    lines.append("  shell >    user shell profile (no LLM)")
    lines.append("  agent >    AI coding agent (LLM)")
    lines.append("  command >  built-in CLIS commands (search as you type)")
    lines.append("")
    lines.append("Tab: short = shell ↔ agent · long = enter command")
    lines.append("In command >: short Tab returns to previous mode")
    lines.append("Keys: Enter send · Alt+Enter newline · Esc cancel · Ctrl+C quit")
    return "\n".join(lines)
