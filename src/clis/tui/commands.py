"""
Built-in command registry for ``command >`` mode (Claude Code–style /model etc.).

Also used as slash shortcuts from shell/agent when the user types ``/help``.
Keep handler_key values in sync with ClisApp._handle_slash().
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


@dataclass
class SlashCommand:
    """One built-in command entry."""

    name: str
    description: str
    # Dispatched in ClisApp._handle_slash (e.g. "model", "help")
    handler_key: str


COMMANDS: Dict[str, SlashCommand] = {
    "help": SlashCommand("help", "Show available commands", "help"),
    "effort": SlashCommand("effort", "Thinking level: off, low, medium, high", "effort"),
    "thinking": SlashCommand("thinking", "Same as /effort", "effort"),
    "model": SlashCommand("model", "Show or set the active LLM model", "model"),
    "runtime": SlashCommand("runtime", "Switch local runtime: ollama, strata, unsloth", "runtime"),
    "context": SlashCommand("context", "Set context size (256k). Add --restart to relaunch", "context"),
    "kv": SlashCommand("kv", "Set Strata --kv (q4_0, int8, k8v4, fp16)", "kv"),
    "port": SlashCommand("port", "Set the local runtime port", "port"),
    "apply": SlashCommand("apply", "Show or run the runtime launch command (--restart)", "apply"),
    "config": SlashCommand("config", "List, get, or set a setting", "config"),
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
    """Exact lookup by command name."""
    return COMMANDS.get(name.lower())


def search_commands(query: str, limit: int = 24) -> List[SlashCommand]:
    """
    Filter the catalog for the command-mode suggest panel.

    Ranking: name prefix > name substring > description substring.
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


@dataclass
class SlashCompletion:
    """One row in the slash menu. ``text`` is what Tab and Enter insert."""

    text: str
    label: str
    description: str
    name: str


_EFFORT_LEVELS = (
    ("off", "Disable thinking"),
    ("low", "Light reasoning"),
    ("medium", "Balanced reasoning"),
    ("high", "Full reasoning"),
)

_CONFIG_ACTIONS = (
    ("list", "Show the settings changed from here"),
    ("get", "Print one setting"),
    ("set", "Write one setting"),
)

_CONFIG_KEYS = (
    ("model.reasoning_effort", "Thinking level: off, low, medium, high"),
    ("model.hide_thinking", "Hide thinking text. true or false"),
    ("model.temperature", "Sampling temperature"),
    ("model.name", "Model name"),
    ("provider", "Local runtime: ollama, strata, unsloth"),
)

_CONFIG_VALUES = {
    "model.reasoning_effort": _EFFORT_LEVELS,
    "model.hide_thinking": (("true", "Hide the thinking text"), ("false", "Show the thinking text")),
    "provider": (
        ("ollama", "Ollama on port 11434"),
        ("strata", "Strata on port 8080"),
        ("unsloth", "Unsloth on port 8000"),
    ),
}


def search_slash(text: str) -> List[SlashCompletion]:
    """Command names, then the arguments omp completes after the command."""
    body = text[1:] if text.startswith("/") else text
    in_args = any(ch.isspace() for ch in body)
    if not in_args:
        return [
            SlashCompletion(f"/{cmd.name}", f"/{cmd.name}", cmd.description, cmd.name)
            for cmd in search_commands(body)
        ]
    parts = body.split(None, 1)
    name = parts[0].lower()
    rest = parts[1] if len(parts) > 1 else " "
    if resolve(name) is None:
        return []
    if name in ("effort", "thinking"):
        return _filter_words(f"/{name}", rest, _EFFORT_LEVELS)
    if name == "config":
        return _config_completions(rest)
    return []


def _filter_words(prefix: str, rest: str, words: Tuple[Tuple[str, str], ...]) -> List[SlashCompletion]:
    trailing = rest.endswith((" ", "\t"))
    tokens = rest.split()
    if trailing:
        typed = ""
        stem = tokens
    else:
        typed = tokens[-1].lower() if tokens else ""
        stem = tokens[:-1]
    if stem:
        return []
    rows: List[SlashCompletion] = []
    for word, desc in words:
        if typed and not word.startswith(typed):
            continue
        rows.append(SlashCompletion(f"{prefix} {word}", word, desc, word))
    return rows


def _config_completions(rest: str) -> List[SlashCompletion]:
    trailing = rest.endswith((" ", "\t"))
    tokens = rest.split()
    if trailing:
        typed = ""
        done = tokens
    else:
        typed = tokens[-1] if tokens else ""
        done = tokens[:-1]
    if not done:
        return _filter_actions(typed)
    action = done[0].lower()
    if action == "list":
        return []
    if action in ("get", "set") and len(done) == 1:
        return _filter_keys(action, typed)
    if action == "set" and len(done) == 2:
        return _filter_value(done[1], typed)
    return []


def _filter_actions(typed: str) -> List[SlashCompletion]:
    query = typed.lower()
    rows: List[SlashCompletion] = []
    for word, desc in _CONFIG_ACTIONS:
        if query and not word.startswith(query):
            continue
        rows.append(SlashCompletion(f"/config {word}", word, desc, word))
    return rows


def _filter_keys(action: str, typed: str) -> List[SlashCompletion]:
    query = typed.lower()
    rows: List[SlashCompletion] = []
    for key, desc in _CONFIG_KEYS:
        if query and query not in key.lower():
            continue
        rows.append(SlashCompletion(f"/config {action} {key}", key, desc, key))
    return rows


def _filter_value(key: str, typed: str) -> List[SlashCompletion]:
    query = typed.lower()
    rows: List[SlashCompletion] = []
    for word, desc in _CONFIG_VALUES.get(key, ()):
        if query and not word.startswith(query):
            continue
        rows.append(SlashCompletion(f"/config set {key} {word}", word, desc, word))
    return rows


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
    lines = ["Built-in commands (type /name):", ""]
    for cmd in COMMANDS.values():
        if cmd.name == "quit":
            continue
        lines.append(f"  /{cmd.name:<10} {cmd.description}")
    lines.append("")
    lines.append("Type / to open this list. ↑↓ moves, Tab completes, Enter runs.")
    lines.append("Keys: Enter send · Alt+Enter newline · Esc cancel · Ctrl+C quit")
    return "\n".join(lines)





