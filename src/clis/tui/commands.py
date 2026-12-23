"""
Built-in command registry for the agent slash palette.

Typing ``/`` opens the selector. ``handler_key`` values stay in sync
with ``ClisApp._handle_slash()``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from clis.config.context_size import _K_STEPS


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
    "runtime": SlashCommand("runtime", "Switch, install, start, or list runtime models", "runtime"),
    "context": SlashCommand(
        "context", "Set context size (256k). Add --restart to relaunch", "context"
    ),
    "kv": SlashCommand("kv", "Set Strata --kv (q4_0, int8, k8v4, fp16)", "kv"),
    "load-mode": SlashCommand("load-mode", "llama.cpp/Unsloth --load-mode", "load-mode"),
    "cache-k": SlashCommand("cache-k", "llama.cpp/Unsloth --cache-type-k", "cache-k"),
    "cache-v": SlashCommand("cache-v", "llama.cpp/Unsloth --cache-type-v", "cache-v"),
    "ple": SlashCommand("ple", "Strata --ple for Qwen4", "ple"),
    "mtp": SlashCommand("mtp", "Strata --mtp on|off|auto", "mtp"),
    "port": SlashCommand("port", "Set the local runtime port", "port"),
    "apply": SlashCommand("apply", "Show or run the runtime launch command (--restart)", "apply"),
    "config": SlashCommand("config", "List, get, or set a setting", "config"),
    "settings": SlashCommand("settings", "Change a setting from the list", "settings"),
    "tree": SlashCommand("tree", "Move within this session's branches", "tree"),
    "session": SlashCommand("session", "Show current session info", "session"),
    "new": SlashCommand("new", "Start a new session", "new"),
    "resume": SlashCommand("resume", "Resume a session: resume <id>", "resume"),
    "clear": SlashCommand("clear", "Clear the message view", "clear"),
    "compact": SlashCommand("compact", "Compact older history now", "compact"),
    "plan": SlashCommand("plan", "Plan mode: read only until the plan is confirmed", "plan"),
    "doctor": SlashCommand("doctor", "Show runtime memory. memory on|off toggles it", "doctor"),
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


def search_commands(query: str, limit: int = 40) -> List[SlashCommand]:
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


# Sentinel so a model named "other" does not collide with the custom-value row.
OTHER_NAME = "__other__"

_DRILL_COMMANDS = frozenset(
    {
        "effort",
        "thinking",
        "model",
        "runtime",
        "context",
        "kv",
        "load-mode",
        "cache-k",
        "cache-v",
        "ple",
        "mtp",
        "port",
        "apply",
        "config",
        "settings",
        "tree",
        "resume",
        "doctor",
    }
)

_EFFORT_LEVELS = (
    ("off", "Disable thinking"),
    ("low", "Light reasoning"),
    ("medium", "Balanced reasoning"),
    ("high", "Full reasoning"),
)

_RUNTIMES = (
    ("ollama", "Ollama on port 11434"),
    ("strata", "Strata on port 8080"),
    ("unsloth", "Unsloth on port 8000"),
    ("llamacpp", "llama.cpp on port 9931"),
)

_RUNTIME_ACTIONS = (
    ("install", "Install the current runtime"),
    ("upgrade", "Upgrade the current runtime"),
    ("start", "Start the current runtime"),
    ("stop", "Stop a runtime CLIS started"),
    ("models", "List models from this runtime"),
)

_KV_TYPES = (
    ("q4_0", "Strata KV cache q4_0"),
    ("int8", "Strata KV cache int8"),
    ("k8v4", "Strata KV cache k8v4"),
    ("fp16", "Strata KV cache fp16"),
)

_LOAD_MODES = (
    ("auto", "Runtime default loading"),
    ("mmap", "Memory-map the model"),
    ("mlock", "Keep weights in RAM"),
    ("mmap+mlock", "mmap and keep weights in RAM"),
    ("none", "No special loading mode"),
    ("dio", "Direct I/O when available"),
)

_CACHE_TYPES = (
    ("f16", "KV cache f16"),
    ("q8_0", "KV cache q8_0"),
    ("q4_0", "KV cache q4_0"),
    ("bf16", "KV cache bf16"),
)

_PLE_VALUES = (
    ("q4", "PLE table q4"),
    ("q8", "PLE table q8"),
    ("default", "Build default PLE table"),
    ("bf16", "PLE table bf16"),
)

_MTP_VALUES = (
    ("auto", "Let Strata decide"),
    ("on", "Enable MTP"),
    ("off", "Disable MTP"),
)

_PORTS = (
    ("11434", "Ollama default"),
    ("8080", "Strata default"),
    ("8000", "Unsloth default"),
    ("9931", "llama.cpp default"),
)

_CONTEXT_PRESETS = tuple((f"{step}k", f"{step}k context") for step in _K_STEPS)

_CONFIG_KEYS = (
    ("provider", "Local runtime: ollama, strata, unsloth, llamacpp"),
    ("model.name", "Model name"),
    ("model.reasoning_effort", "Thinking level: off, low, medium, high"),
    ("model.hide_thinking", "Hide thinking text. true or false"),
    ("model.temperature", "Sampling temperature"),
)

_TEMPERATURES = (
    ("1.0", "Thinking profile"),
    ("0.7", "Non-thinking profile"),
)

_HIDE = (
    ("true", "Hide the thinking text"),
    ("false", "Show the thinking text"),
)

_LAUNCH_COMMANDS = frozenset(
    {"model", "context", "kv", "port", "load-mode", "cache-k", "cache-v", "ple", "mtp"}
)


@dataclass
class SlashContext:
    """Current settings and live catalogs for marking and drilling."""

    effort: str = ""
    provider: str = ""
    model: str = ""
    kv: str = ""
    context: str = ""
    hide_thinking: str = ""
    temperature: str = ""
    port: str = ""
    load_mode: str = ""
    cache_k: str = ""
    cache_v: str = ""
    ple: str = ""
    mtp: str = ""
    permission_mode: str = "default"
    session_id: str = ""
    models: Tuple[str, ...] = ()
    # idle, loading, ready, empty, error
    models_state: str = "idle"
    refresh_note: str = ""
    runtime_status: Dict[str, str] = field(default_factory=dict)
    doctor_memory: str = "on"
    sessions: Tuple[Tuple[str, str], ...] = ()
    sessions_loaded: bool = False
    # (id, label, description) for the current session tree
    tree: Tuple[Tuple[str, str, str], ...] = ()


@dataclass
class SlashCompletion:
    """One row in the slash menu. ``text`` is what Enter inserts or runs."""

    text: str
    label: str
    description: str
    name: str
    # run submits, drill opens the next level, other asks for a typed value,
    # pick selects a session-tree entry
    action: str = "run"


@dataclass
class SlashDraft:
    """Parsed slash draft. ``done`` tokens keep their original case."""

    phase: str
    name: str
    done: List[str]
    typed: str


@dataclass
class SlashMenu:
    """One level of the slash palette."""

    title: str
    question: str
    rows: List[SlashCompletion] = field(default_factory=list)
    live: str = ""
    refresh_note: str = ""
    footer_override: str = ""
    custom: bool = False


def split_slash_draft(text: str) -> Optional[SlashDraft]:
    """Split a slash draft into the command filter or the argument level."""
    if "\n" in text or not text.startswith("/"):
        return None
    body = text[1:]
    trailing = bool(body) and body[-1].isspace()
    tokens = body.split()
    if not tokens:
        return SlashDraft("command", "", [], "")
    if not trailing and len(tokens) == 1:
        return SlashDraft("command", tokens[0].lower(), [], tokens[0])
    name = tokens[0].lower()
    if trailing:
        return SlashDraft("args", name, tokens[1:], "")
    return SlashDraft("args", name, tokens[1:-1], tokens[-1])


def live_catalog_kind(text: str) -> str:
    """Which third-party list this draft is showing, if any."""
    draft = split_slash_draft(text)
    if draft is None or draft.phase != "args":
        return ""
    done = [part.lower() for part in draft.done]
    if draft.name == "resume" and not done:
        return "sessions"
    if draft.name == "runtime" and not done:
        return "runtime"
    if draft.name == "model" and not done:
        return "models"
    if draft.name == "config" and len(done) == 2 and done[0] == "set":
        if done[1] == "provider":
            return "runtime"
        if done[1] == "model.name":
            return "models"
    if draft.name == "settings" and done:
        if done[0] == "provider":
            return "runtime"
        if done[0] == "model.name":
            return "models"
    return ""


def _needs_restart(ctx: SlashContext, command: str) -> bool:
    return ctx.provider in ("strata", "unsloth", "llamacpp") and command in _LAUNCH_COMMANDS


def _is_current(value: str, current: str) -> bool:
    if not current:
        return False
    if value.lower() == current.lower():
        return True
    try:
        return float(value) == float(current)
    except ValueError:
        return False


def _marked(description: str, selected: bool) -> str:
    if selected:
        return f"{description}  current"
    return description


def _row(text: str, label: str, description: str, name: str, action: str) -> SlashCompletion:
    return SlashCompletion(text, label, description, name, action)


def _other(description: str) -> SlashCompletion:
    return SlashCompletion("", "other", description, OTHER_NAME, "other")


def _filter_rows(rows: List[SlashCompletion], typed: str) -> List[SlashCompletion]:
    if not typed:
        return rows
    query = typed.lower()
    matched: List[SlashCompletion] = []
    for row in rows:
        name = row.name.lower()
        label = row.label.lower()
        if name.startswith(query) or label.startswith(query):
            matched.append(row)
            continue
        if "." in row.name and query in name:
            matched.append(row)
    return matched


def _with_current(
    choices: Sequence[Tuple[str, str]],
    current: str,
    current_label: str,
) -> List[Tuple[str, str]]:
    rows = list(choices)
    if current and not any(_is_current(word, current) for word, _desc in rows):
        rows.append((current, current_label))
    return rows


def _choice_rows(
    prefix: str,
    choices: Sequence[Tuple[str, str]],
    current: str,
    action: str,
) -> List[SlashCompletion]:
    rows: List[SlashCompletion] = []
    for word, desc in choices:
        rows.append(
            _row(
                f"{prefix} {word}",
                word,
                _marked(desc, _is_current(word, current)),
                word,
                action,
            )
        )
    return rows


def _runtime_rows(prefix: str, ctx: SlashContext, action: str) -> List[SlashCompletion]:
    rows: List[SlashCompletion] = []
    for name, desc in _RUNTIMES:
        status = ctx.runtime_status.get(name, "")
        shown = f"{desc}  {status}" if status else desc
        rows.append(
            _row(
                f"{prefix} {name}",
                name,
                _marked(shown, name == ctx.provider),
                name,
                action,
            )
        )
    if prefix == "/runtime":
        for name, desc in _RUNTIME_ACTIONS:
            rows.append(_row(f"{prefix} {name}", name, desc, name, action))
    return rows


def _restart_rows(prefix: str) -> List[SlashCompletion]:
    return [
        _row(prefix, "save", "write llm.yaml", "save", "run"),
        _row(f"{prefix} --restart", "restart", "relaunch the server", "--restart", "run"),
    ]


def _model_rows(prefix: str, ctx: SlashContext) -> Tuple[List[SlashCompletion], str, str]:
    """Model rows plus the question and an optional footer override."""
    action = "drill" if _needs_restart(ctx, "model") else "run"
    names = list(ctx.models)
    if ctx.model and ctx.model not in names:
        names.insert(0, ctx.model)
    rows = [
        _row(
            f"{prefix} {name}",
            name,
            _marked("Model on the server", name == ctx.model),
            name,
            action,
        )
        for name in names
    ]
    rows.append(_other("Type a model name"))
    if ctx.models_state == "loading":
        return rows, "Loading models…", "Loading models…"
    if ctx.models_state == "empty":
        return rows, "Server did not list models", ""
    if ctx.models_state == "error":
        return rows, ctx.refresh_note or "Server not running", ""
    return rows, "Choose a model", ""


def _command_menu(fragment: str) -> SlashMenu:
    if fragment.lower() == "quit":
        cmd = COMMANDS["quit"]
        rows = [_row("/quit", "/quit", cmd.description, "quit", "run")]
    else:
        rows = []
        for cmd in search_commands(fragment):
            action = "drill" if cmd.name in _DRILL_COMMANDS else "run"
            rows.append(_row(f"/{cmd.name}", f"/{cmd.name}", cmd.description, cmd.name, action))
    return SlashMenu(title="Commands", question="Filter commands", rows=rows)


def _apply_value(command: str, value: str, ctx: SlashContext) -> SlashMenu:
    prefix = f"/{command} {value}"
    title = f"/{command} › {value}"
    if _needs_restart(ctx, command):
        return SlashMenu(
            title=title,
            question="Save the setting, or relaunch the server",
            rows=_restart_rows(prefix),
        )
    return SlashMenu(
        title=title,
        question="Apply this value",
        rows=[_row(prefix, value, "Apply this value", value, "run")],
    )


def _effort_menu(command: str, ctx: SlashContext) -> SlashMenu:
    choices = _with_current(_EFFORT_LEVELS, ctx.effort, "Current thinking level")
    return SlashMenu(
        title=f"/{command}",
        question="Choose a thinking level",
        rows=_choice_rows(f"/{command}", choices, ctx.effort, "run"),
    )


def _resource_menu(command: str, ctx: SlashContext) -> SlashMenu:
    current = {
        "load-mode": ctx.load_mode,
        "cache-k": ctx.cache_k,
        "cache-v": ctx.cache_v,
        "ple": ctx.ple,
        "mtp": ctx.mtp,
    }.get(command, "")
    choices = {
        "load-mode": _LOAD_MODES,
        "cache-k": _CACHE_TYPES,
        "cache-v": _CACHE_TYPES,
        "ple": _PLE_VALUES,
        "mtp": _MTP_VALUES,
    }[command]
    question = f"Choose {command}"
    if command in ("load-mode", "cache-v") and ctx.provider not in ("llamacpp", "unsloth"):
        question = "llama.cpp and Unsloth use this. Choose a value"
    if command == "cache-k" and ctx.provider not in ("llamacpp", "unsloth", "ollama"):
        question = "llama.cpp, Unsloth, or Ollama use this. Choose a value"
    if command in ("ple", "mtp") and ctx.provider != "strata":
        question = "Only strata uses this. Choose a value"
    marked = _with_current(choices, current, f"Current {command}")
    action = "drill" if _needs_restart(ctx, command) else "run"
    return SlashMenu(
        title=f"/{command}",
        question=question,
        rows=_choice_rows(f"/{command}", marked, current, action),
    )


def _kv_menu(ctx: SlashContext) -> SlashMenu:
    question = "Choose a KV type"
    if ctx.provider != "strata":
        question = "Only strata uses this. Choose a KV type"
    choices = _with_current(_KV_TYPES, ctx.kv, "Current KV type")
    action = "drill" if _needs_restart(ctx, "kv") else "run"
    return SlashMenu(
        title="/kv",
        question=question,
        rows=_choice_rows("/kv", choices, ctx.kv, action),
    )


def _context_menu(ctx: SlashContext) -> SlashMenu:
    choices = _with_current(_CONTEXT_PRESETS, ctx.context, "Current context")
    action = "drill" if _needs_restart(ctx, "context") else "run"
    rows = _choice_rows("/context", choices, ctx.context, action)
    rows.append(_other("Type a context size, such as 200k"))
    return SlashMenu(title="/context", question="Choose a context size", rows=rows)


def _port_menu(ctx: SlashContext) -> SlashMenu:
    choices = _with_current(_PORTS, ctx.port, "Current port")
    action = "drill" if _needs_restart(ctx, "port") else "run"
    rows = _choice_rows("/port", choices, ctx.port, action)
    rows.append(_other("Type a port"))
    return SlashMenu(title="/port", question="Choose a port", rows=rows)


def _doctor_menu(done: List[str], ctx: SlashContext) -> SlashMenu:
    """Show or hide the observe-only runtime memory section."""
    showing = (ctx.doctor_memory or "on") != "off"
    if not done:
        return SlashMenu(
            title="/doctor",
            question="Show runtime memory, or hide that section",
            rows=[
                _row("/doctor show", "show", "Show the memory report", "show", "run"),
                _row(
                    "/doctor memory",
                    "memory",
                    "Memory section is on" if showing else "Memory section is off",
                    "memory",
                    "drill",
                ),
            ],
        )
    if done[0] == "show":
        return SlashMenu(
            title="/doctor › show",
            question="Show the report",
            rows=[_row("/doctor show", "show", "Show the memory report", "show", "run")],
        )
    if done[0] == "memory":
        if len(done) == 1:
            choices = _with_current(
                (
                    ("on", "Show RSS, footprint, compressed memory, and swap"),
                    ("off", "Hide the memory section"),
                ),
                "on" if showing else "off",
                "Current memory display",
            )
            return SlashMenu(
                title="/doctor › memory",
                question="Show or hide runtime memory",
                rows=_choice_rows("/doctor memory", choices, "on" if showing else "off", "run"),
            )
        value = done[1]
        return SlashMenu(
            title=f"/doctor › memory › {value}",
            question="Apply this value",
            rows=[_row(f"/doctor memory {value}", value, "Apply this value", value, "run")],
        )
    return SlashMenu(title="/doctor", question="Unknown option", rows=[])


def _apply_menu(done: List[str]) -> SlashMenu:
    if not done:
        return SlashMenu(
            title="/apply",
            question="Show the launch command, or relaunch",
            rows=[
                _row("/apply show", "show", "Print the launch command", "show", "run"),
                _row("/apply --restart", "restart", "relaunch the server", "--restart", "run"),
            ],
        )
    token = done[0]
    if token == "show":
        return SlashMenu(
            title="/apply › show",
            question="Run this command",
            rows=[_row("/apply show", "show", "Print the launch command", "show", "run")],
        )
    if token in ("restart", "--restart"):
        return SlashMenu(
            title="/apply › restart",
            question="Run this command",
            rows=[_row("/apply --restart", "restart", "relaunch the server", "--restart", "run")],
        )
    return SlashMenu(title="/apply", question="Unknown option", rows=[])


_SETTINGS_ROWS = (
    ("provider", "Runtime"),
    ("model.name", "Model"),
    ("model.reasoning_effort", "Thinking level"),
    ("model.hide_thinking", "Hide thinking text"),
    ("model.temperature", "Temperature"),
    ("context", "Context size"),
    ("kv", "Strata KV type"),
    ("load_mode", "Load mode"),
    ("cache_k", "Cache type K"),
    ("cache_v", "Cache type V"),
    ("ple", "Strata PLE"),
    ("mtp", "Strata MTP"),
    ("port", "Port"),
    ("permission_mode", "Permission mode"),
)


def _setting_visible(key: str, ctx: SlashContext) -> bool:
    if key in ("load_mode", "cache_v"):
        return ctx.provider in ("llamacpp", "unsloth")
    if key == "cache_k":
        return ctx.provider in ("llamacpp", "unsloth", "ollama")
    if key in ("kv", "ple", "mtp"):
        return ctx.provider == "strata"
    return True


def _setting_value(key: str, ctx: SlashContext) -> str:
    values = {
        "provider": ctx.provider,
        "model.name": ctx.model,
        "model.reasoning_effort": ctx.effort,
        "model.hide_thinking": ctx.hide_thinking,
        "model.temperature": ctx.temperature,
        "context": ctx.context,
        "kv": ctx.kv,
        "load_mode": ctx.load_mode,
        "cache_k": ctx.cache_k,
        "cache_v": ctx.cache_v,
        "ple": ctx.ple,
        "mtp": ctx.mtp,
        "port": ctx.port,
        "permission_mode": ctx.permission_mode,
    }
    return values.get(key) or "—"


def _settings_value_menu(key: str, ctx: SlashContext) -> SlashMenu:
    title = f"/settings › {key}"
    prefix = f"/settings {key}"
    if key == "provider":
        return SlashMenu(
            title=title,
            question="Choose a runtime",
            rows=_runtime_rows(prefix, ctx, "run"),
        )
    if key == "model.name":
        rows, question, override = _model_rows(prefix, ctx)
        return SlashMenu(title=title, question=question, rows=rows, footer_override=override)
    if key == "model.reasoning_effort":
        choices = _with_current(_EFFORT_LEVELS, ctx.effort, "Current thinking level")
        return SlashMenu(
            title=title,
            question="Choose a thinking level",
            rows=_choice_rows(prefix, choices, ctx.effort, "run"),
        )
    if key == "model.hide_thinking":
        return SlashMenu(
            title=title,
            question="Choose a value",
            rows=_choice_rows(prefix, _HIDE, ctx.hide_thinking, "run"),
        )
    if key == "model.temperature":
        choices = _with_current(_TEMPERATURES, ctx.temperature, "Current temperature")
        rows = _choice_rows(prefix, choices, ctx.temperature, "run")
        rows.append(_other("Type a temperature"))
        return SlashMenu(title=title, question="Choose a value", rows=rows)
    if key == "context":
        choices = _with_current(_CONTEXT_PRESETS, ctx.context, "Current context")
        action = "drill" if _needs_restart(ctx, "context") else "run"
        rows = _choice_rows(prefix, choices, ctx.context, action)
        rows.append(_other("Type a context size, such as 200k"))
        return SlashMenu(title=title, question="Choose a context size", rows=rows)
    if key == "kv":
        question = "Choose a KV type"
        if ctx.provider != "strata":
            question = "Only strata uses this. Choose a KV type"
        choices = _with_current(_KV_TYPES, ctx.kv, "Current KV type")
        action = "drill" if _needs_restart(ctx, "kv") else "run"
        return SlashMenu(
            title=title,
            question=question,
            rows=_choice_rows(prefix, choices, ctx.kv, action),
        )
    resource_commands = {
        "load_mode": "load-mode",
        "cache_k": "cache-k",
        "cache_v": "cache-v",
        "ple": "ple",
        "mtp": "mtp",
    }
    if key in resource_commands:
        menu = _resource_menu(resource_commands[key], ctx)
        return SlashMenu(
            title=title,
            question=menu.question,
            rows=_choice_rows(
                prefix,
                [
                    (item.name, item.description.replace("  current", ""))
                    for item in menu.rows
                    if item.action != "other"
                ],
                {
                    "load_mode": ctx.load_mode,
                    "cache_k": ctx.cache_k,
                    "cache_v": ctx.cache_v,
                    "ple": ctx.ple,
                    "mtp": ctx.mtp,
                }[key],
                "drill" if _needs_restart(ctx, resource_commands[key]) else "run",
            ),
        )
    if key == "permission_mode":
        choices = _with_current(
            (
                ("default", "Ask before writes and commands"),
                ("accept_edits", "Allow file edits this session"),
                ("bypass", "Allow writes and commands"),
                ("plan", "Read only until the plan is confirmed"),
            ),
            ctx.permission_mode,
            "Current permission mode",
        )
        return SlashMenu(
            title=title,
            question="Choose a permission mode",
            rows=_choice_rows(prefix, choices, ctx.permission_mode, "run"),
        )
    if key == "port":
        choices = _with_current(_PORTS, ctx.port, "Current port")
        action = "drill" if _needs_restart(ctx, "port") else "run"
        rows = _choice_rows(prefix, choices, ctx.port, action)
        rows.append(_other("Type a port"))
        return SlashMenu(title=title, question="Choose a port", rows=rows)
    return SlashMenu(title=title, question="Unknown setting", rows=[])


def _settings_menu(done: List[str], ctx: SlashContext) -> SlashMenu:
    if not done:
        rows = [
            _row(
                f"/settings {key}",
                key,
                _setting_value(key, ctx),
                key,
                "drill",
            )
            for key, _label in _SETTINGS_ROWS
            if _setting_visible(key, ctx)
        ]
        return SlashMenu(title="/settings", question="Choose a setting", rows=rows)
    key = done[0]
    if key not in {item[0] for item in _SETTINGS_ROWS}:
        return SlashMenu(title="/settings", question="Unknown setting", rows=[])
    if len(done) == 1:
        return _settings_value_menu(key, ctx)
    value = done[1]
    prefix = f"/settings {key} {value}"
    title = f"/settings › {key} › {value}"
    restart_key = {
        "model.name": "model",
        "context": "context",
        "kv": "kv",
        "port": "port",
        "load_mode": "load-mode",
        "cache_k": "cache-k",
        "cache_v": "cache-v",
        "ple": "ple",
        "mtp": "mtp",
    }.get(key)
    if restart_key and _needs_restart(ctx, restart_key):
        return SlashMenu(
            title=title,
            question="Save the setting, or relaunch the server",
            rows=_restart_rows(prefix),
        )
    return SlashMenu(
        title=title,
        question="Apply this value",
        rows=[_row(prefix, value, "Apply this value", value, "run")],
    )


def _tree_menu(ctx: SlashContext) -> SlashMenu:
    if not ctx.tree:
        return SlashMenu(
            title="/tree",
            question="This session has no messages yet",
            footer_override="Esc back",
        )
    rows = [
        _row(message_id, label, description, message_id, "pick")
        for message_id, label, description in ctx.tree
    ]
    return SlashMenu(title="/tree", question="Choose a point in this session", rows=rows)


def _resume_menu(ctx: SlashContext) -> SlashMenu:
    if not ctx.sessions_loaded:
        return SlashMenu(
            title="/resume",
            question="Choose a session",
            footer_override="Loading sessions…",
        )
    if not ctx.sessions:
        return SlashMenu(
            title="/resume",
            question="No saved sessions",
            footer_override="Esc back",
        )
    rows = [
        _row(
            f"/resume {session_id}",
            session_id,
            _marked(desc, session_id == ctx.session_id),
            session_id,
            "run",
        )
        for session_id, desc in ctx.sessions
    ]
    return SlashMenu(title="/resume", question="Choose a session", rows=rows)


def _config_keys(action: str) -> List[SlashCompletion]:
    action_name = "drill" if action == "set" else "run"
    return [
        _row(f"/config {action} {key}", key, desc, key, action_name) for key, desc in _CONFIG_KEYS
    ]


def _config_values(key: str, ctx: SlashContext) -> SlashMenu:
    title = f"/config › set › {key}"
    prefix = f"/config set {key}"
    if key == "provider":
        return SlashMenu(
            title=title,
            question="Choose a runtime",
            rows=_runtime_rows(prefix, ctx, "run"),
        )
    if key == "model.reasoning_effort":
        choices = _with_current(_EFFORT_LEVELS, ctx.effort, "Current thinking level")
        return SlashMenu(
            title=title,
            question="Choose a value",
            rows=_choice_rows(prefix, choices, ctx.effort, "run"),
        )
    if key == "model.hide_thinking":
        return SlashMenu(
            title=title,
            question="Choose a value",
            rows=_choice_rows(prefix, _HIDE, ctx.hide_thinking, "run"),
        )
    if key == "model.temperature":
        choices = _with_current(_TEMPERATURES, ctx.temperature, "Current temperature")
        rows = _choice_rows(prefix, choices, ctx.temperature, "run")
        rows.append(_other("Type a temperature"))
        return SlashMenu(title=title, question="Choose a value", rows=rows)
    if key == "model.name":
        rows, question, override = _model_rows(prefix, ctx)
        return SlashMenu(title=title, question=question, rows=rows, footer_override=override)
    return SlashMenu(title=title, question="Unknown setting", rows=[])


def _config_menu(done: List[str], ctx: SlashContext) -> SlashMenu:
    low = [part.lower() for part in done]
    if not low:
        return SlashMenu(
            title="/config",
            question="Choose an action",
            rows=[
                _row("/config list", "list", "Show the settings changed from here", "list", "run"),
                _row("/config get", "get", "Print one setting", "get", "drill"),
                _row("/config set", "set", "Write one setting", "set", "drill"),
            ],
        )
    action = low[0]
    if action == "list":
        return SlashMenu(
            title="/config › list",
            question="Run this command",
            rows=[
                _row("/config list", "list", "Show the settings changed from here", "list", "run")
            ],
        )
    if action not in ("get", "set"):
        return SlashMenu(title="/config", question="Unknown action", rows=[])
    if len(low) == 1:
        return SlashMenu(
            title=f"/config › {action}",
            question="Choose a setting",
            rows=_config_keys(action),
        )
    key = next((item for item, _desc in _CONFIG_KEYS if item == low[1]), "")
    if not key:
        return SlashMenu(title=f"/config › {action}", question="Unknown setting", rows=[])
    if action == "get" or len(done) == 2:
        if action == "get":
            text = f"/config get {key}"
            return SlashMenu(
                title=f"/config › get › {key}",
                question="Run this command",
                rows=[_row(text, key, "Print this setting", key, "run")],
            )
        return _config_values(key, ctx)
    value = done[2]
    prefix = f"/config set {key} {value}"
    title = f"/config › set › {key} › {value}"
    if key == "model.name" and _needs_restart(ctx, "model"):
        return SlashMenu(
            title=title,
            question="Save the setting, or relaunch the server",
            rows=_restart_rows(prefix),
        )
    return SlashMenu(
        title=title,
        question="Apply this value",
        rows=[_row(prefix, value, "Apply this value", value, "run")],
    )


def _arg_menu(draft: SlashDraft, ctx: SlashContext) -> SlashMenu:
    name = draft.name
    if resolve(name) is None:
        return SlashMenu(title=f"/{name}", question="Unknown command", rows=[])
    done = draft.done
    if name in ("effort", "thinking"):
        if done:
            value = done[0]
            return SlashMenu(
                title=f"/{name} › {value}",
                question="Apply this value",
                rows=[_row(f"/{name} {value}", value, "Apply this value", value, "run")],
            )
        return _effort_menu(name, ctx)
    if name == "runtime":
        if done:
            value = done[0]
            if value in ("pull", "rm") and len(done) > 1:
                target = done[1]
                return SlashMenu(
                    title=f"/runtime › {value}",
                    question="Apply this value",
                    rows=[
                        _row(
                            f"/runtime {value} {target}",
                            target,
                            "Apply this value",
                            f"{value} {target}",
                            "run",
                        )
                    ],
                )
            return SlashMenu(
                title=f"/runtime › {value}",
                question="Apply this value",
                rows=[_row(f"/runtime {value}", value, "Apply this value", value, "run")],
            )
        return SlashMenu(
            title="/runtime",
            question="Choose a runtime or an action",
            rows=_runtime_rows("/runtime", ctx, "run"),
        )
    if name == "kv":
        if done:
            return _apply_value("kv", done[0], ctx)
        return _kv_menu(ctx)
    if name in ("load-mode", "cache-k", "cache-v", "ple", "mtp"):
        if done:
            return _apply_value(name, done[0], ctx)
        return _resource_menu(name, ctx)
    if name == "context":
        if done:
            return _apply_value("context", done[0], ctx)
        return _context_menu(ctx)
    if name == "port":
        if done:
            return _apply_value("port", done[0], ctx)
        return _port_menu(ctx)
    if name == "model":
        if done:
            return _apply_value("model", done[0], ctx)
        rows, question, override = _model_rows("/model", ctx)
        return SlashMenu(title="/model", question=question, rows=rows, footer_override=override)
    if name == "apply":
        return _apply_menu(done)
    if name == "config":
        return _config_menu(done, ctx)
    if name == "plan":
        if done:
            value = done[0]
            return SlashMenu(
                title=f"/plan › {value}",
                question="Apply this value",
                rows=[_row(f"/plan {value}", value, "Apply this value", value, "run")],
            )
        return SlashMenu(
            title="/plan",
            question="Turn plan mode on or off",
            rows=[
                _row("/plan on", "on", "Read only until the plan is confirmed", "on", "run"),
                _row("/plan off", "off", "Leave plan mode", "off", "run"),
            ],
        )
    if name == "doctor":
        return _doctor_menu(done, ctx)
    if name == "settings":
        return _settings_menu(done, ctx)
    if name == "tree":
        return _tree_menu(ctx)
    if name == "resume":
        if done:
            value = done[0]
            return SlashMenu(
                title=f"/resume › {value}",
                question="Resume this session",
                rows=[_row(f"/resume {value}", value, "Resume this session", value, "run")],
            )
        return _resume_menu(ctx)
    if not done:
        cmd = COMMANDS[name]
        return SlashMenu(
            title=f"/{name}",
            question="Run this command",
            rows=[_row(f"/{name}", f"/{name}", cmd.description, name, "run")],
        )
    return SlashMenu(title=f"/{name}", question="This command takes no options", rows=[])


def search_slash(text: str, ctx: Optional[SlashContext] = None) -> SlashMenu:
    """Command names, then the options at the current argument level."""
    ctx = ctx or SlashContext()
    draft = split_slash_draft(text)
    if draft is None or draft.phase == "command":
        fragment = "" if draft is None else draft.typed
        menu = _command_menu(fragment)
    else:
        menu = _arg_menu(draft, ctx)
        menu.rows = _filter_rows(menu.rows, draft.typed)
    menu.live = live_catalog_kind(text) if draft is not None else ""
    if menu.footer_override:
        return menu
    if menu.live == "runtime":
        menu.refresh_note = ctx.refresh_note
    elif menu.live == "models" and ctx.models_state in ("ready", "idle"):
        menu.refresh_note = ctx.refresh_note
    return menu


def menu_footer(
    menu: SlashMenu,
    row: Optional[SlashCompletion],
    *,
    missing: bool = False,
) -> str:
    """Key hint for this level. Follows the highlighted row when actions differ."""
    if menu.custom:
        return "Type a value · Enter apply · Esc back to options"
    if menu.footer_override:
        return menu.footer_override
    if not menu.rows:
        base = "No matching option · Esc back"
    elif row is not None and row.action in ("run", "pick"):
        base = "↑↓ move · Enter apply · Esc back"
    else:
        base = "↑↓ move · Enter next · Tab fill · Esc back"
    notes: List[str] = []
    if menu.refresh_note:
        notes.append(menu.refresh_note)
    if missing:
        notes.append("no longer listed")
    if notes:
        return base + " · " + " · ".join(notes)
    return base


def highlight_index(
    rows: Sequence[SlashCompletion],
    previous_name: Optional[str],
    previous_index: int,
) -> Tuple[int, bool]:
    """Keep the highlight on the same option after a refresh."""
    if not rows:
        return 0, False
    if previous_name:
        for index, row in enumerate(rows):
            if row.name == previous_name:
                return index, False
        return min(max(previous_index, 0), len(rows) - 1), True
    return min(max(previous_index, 0), len(rows) - 1), False


def merge_model_probe(
    previous: Sequence[str],
    *,
    ok: bool,
    running: bool,
    models: Sequence[str],
) -> Tuple[Tuple[str, ...], str, str]:
    """Keep the last model list when a refresh fails or the server is down."""
    prev = tuple(previous)
    if not ok:
        note = "Refresh failed · showing the last list" if prev else "Refresh failed"
        return prev, "error", note
    if not running:
        note = "Server not running · showing the last list" if prev else "Server not running"
        return prev, "error", note
    if not models:
        return prev, "empty", "Server did not list models"
    return tuple(models), "ready", "Updated just now"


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
    lines.append("Type / to open the selector. ↑↓ moves. Enter opens the next option or runs.")
    lines.append("/settings changes a setting. /tree moves within this session.")
    lines.append("Esc goes back one level. Choose other to type a custom value.")
    lines.append(
        "Keys: Enter select · Tab fill · Esc back · Alt+Enter newline · "
        "Esc cancel turn · Ctrl+C cancel or clear · Ctrl+D quit · Ctrl+T thinking · Shift+Tab effort"
    )
    return "\n".join(lines)
