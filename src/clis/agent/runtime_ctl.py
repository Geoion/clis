"""Change local runtime settings from CLIS using each runtime's own CLI.

Request-level fields are written and applied on the next chat call.
Launch-level fields for Strata, Unsloth, and llama.cpp are written immediately,
and the process is restarted only when the caller passes ``restart=True``.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any, List, Optional

import requests

from clis.config import ConfigManager
from clis.config.context_size import format_context_size, parse_context_size
from clis.config.models import LLMConfig
from clis.config.profiles import (
    DEFAULT_BASE_URLS,
    DEFAULT_PORTS,
    LOCAL_PROVIDERS,
    QWEN4_WINDOW_CEILING,
    apply_local_profile,
    is_local_provider,
    resolve_desired_window,
)
from clis.agent.providers.local_openai import server_origin
from clis.agent.providers.payloads import read_model_context

logger = logging.getLogger(__name__)

# Strata launch names the size and the family. The server reports a different
# id, ``<family>-<size>``. ``strata launch --model`` rejects that served id.
_STRATA_FAMILIES = (
    (
        "qwen4-35b-a3b",
        "Compact",
        (
            "Compact",
            "Balanced",
            "Ultra",
            "UD-Q4_K_XL",
            "UD-IQ4_XS",
            "UD-IQ3_XXS",
            "UD-Q5_K_XL",
            "UD-Q6_K_XL",
            "UD-Q8_K_XL",
            "GSQ-RCO-IQ2_S",
            "GSQ-RCO-IQ3_XXS",
            "GSQ-RCO-IQ3_S",
        ),
    ),
    ("hy4-flash", "SQ-64", ("SQ-64", "SQ-96", "SQ-128")),
    (
        "inkling-2-mini",
        "SQ-20",
        (
            "SQ-20",
            "SQ-15",
            "SQ-10",
            "GSQ-RCO-IQ3_S",
            "UD-Q8_K_XL",
            "UD-Q4_K_XL",
            "UD-Q4_K_M",
            "UD-IQ4_XS",
            "UD-Q3_K_XL",
            "UD-IQ3_XXS",
            "UD-Q2_K_XL",
            "UD-IQ2_XXS",
            "UD-IQ1_M",
            "UD-IQ1_S",
        ),
    ),
    ("ling-3.2-air", "SQ-96", ("SQ-96",)),
)


@dataclass
class RuntimeResult:
    """What a config command did, and the runtime command it corresponds to."""

    message: str
    argv: List[str]
    restarted: bool = False
    ok: bool = True


def _split_restart(arg: str) -> tuple:
    restart = False
    parts: List[str] = []
    for token in arg.split():
        if token == "--restart":
            restart = True
        else:
            parts.append(token)
    return " ".join(parts).strip(), restart


def desired_context_token(config: LLMConfig) -> int:
    # Strata launch reads ``runtime.context``. ``ctx_size`` is the Unsloth flag
    # and must not override a Strata window that was saved separately.
    if config.provider == "strata" and config.runtime.context:
        return min(parse_context_size(config.runtime.context), QWEN4_WINDOW_CEILING)
    if config.runtime.ctx_size:
        return min(int(config.runtime.ctx_size), QWEN4_WINDOW_CEILING)
    if config.runtime.context:
        return min(parse_context_size(config.runtime.context), QWEN4_WINDOW_CEILING)
    return resolve_desired_window(config)


def strata_names(raw: str, family: Optional[str] = None) -> tuple:
    """Map a Strata name onto launch flags and the id the server reports.

    Returns ``(family, launch_model, api_model)``. A served id such as
    ``qwen4-35b-a3b-ultra`` becomes family ``qwen4-35b-a3b`` and launch model
    ``ultra``. A size that belongs to only one family fills the family in.
    An unknown name is returned unchanged.
    """
    text = (raw or "").strip()
    if not text:
        return family, text, text
    low = text.lower()
    chosen = (family or "").strip().lower() or None

    for fam, default_build, builds in _STRATA_FAMILIES:
        if chosen and chosen != fam:
            continue
        if low == fam:
            launch = default_build.lower()
            return fam, launch, f"{fam}-{launch}"
        prefix = fam + "-"
        if low.startswith(prefix):
            build_key = low[len(prefix) :]
            for build in builds:
                if build_key == build.lower():
                    launch = build.lower()
                    return fam, launch, f"{fam}-{launch}"

    matches = []
    for fam, _default_build, builds in _STRATA_FAMILIES:
        if chosen and chosen != fam:
            continue
        for build in builds:
            if low == build.lower():
                launch = build.lower()
                matches.append((fam, launch, f"{fam}-{launch}"))
    if len(matches) == 1:
        return matches[0]
    if chosen:
        return chosen, text, text
    return family, text, text


def align_strata_launch(config: LLMConfig) -> LLMConfig:
    """Rewrite Strata launch fields so they match ``strata launch``.

    ``model.name`` stays the id used in chat requests. ``runtime.model`` and
    ``runtime.family`` become the ``--model`` and ``--family`` values.
    """
    if config.provider != "strata":
        return config
    raw = config.runtime.model or config.model.name
    if not raw:
        return config
    family, launch, api = strata_names(raw, config.runtime.family)
    if launch:
        config.runtime.model = launch
    if family:
        config.runtime.family = family
    if api:
        config.model.name = api
    return config


def strata_argv(config: LLMConfig, *, plan: bool = False, restart: bool = False) -> List[str]:
    """``strata launch`` with the flags stored on the config."""
    align_strata_launch(config)
    tokens = desired_context_token(config)
    argv = ["strata", "launch"]
    if config.runtime.family:
        argv.extend(["--family", config.runtime.family])
    model = config.runtime.model or config.model.name
    if model:
        argv.extend(["--model", model])
    argv.extend(["--context", format_context_size(tokens)])
    if config.runtime.kv:
        argv.extend(["--kv", config.runtime.kv])
    if config.runtime.port:
        argv.extend(["--port", str(config.runtime.port)])
    _append_optional_flags(argv, config)
    argv.extend(config.runtime.extra)
    if plan:
        argv.append("--plan")
    elif restart:
        argv.extend(["--restart", "--no-tui"])
    else:
        argv.append("--no-tui")
    return argv


def unsloth_argv(config: LLMConfig) -> List[str]:
    """``unsloth studio run`` including forwarded cache and MTP flags."""
    model = config.runtime.model or config.model.name
    if not model:
        raise ValueError("Unsloth needs a model path or id (runtime.model or model.name)")
    argv = [
        "unsloth",
        "studio",
        "run",
        "--model",
        model,
        "--ctx-size",
        str(desired_context_token(config)),
    ]
    _append_optional_flags(argv, config)
    argv.extend(config.runtime.extra)
    return argv


def runtime_binary(provider: str) -> str:
    """Command that must be on PATH for this runtime."""
    if provider == "llamacpp":
        return "llama-server"
    return provider


def runtime_port(config: LLMConfig) -> int:
    """Configured port, or the runtime default."""
    if config.runtime.port:
        return int(config.runtime.port)
    return int(DEFAULT_PORTS.get(config.provider, 8080))


def llamacpp_argv(config: LLMConfig) -> List[str]:
    """``llama-server`` with the saved model, port, and context."""
    from pathlib import Path

    model = config.runtime.model or config.model.name
    if not model:
        raise ValueError("llama.cpp needs a GGUF path or Hugging Face repo")
    argv = ["llama-server"]
    path = Path(model).expanduser()
    if model.endswith(".gguf") or path.exists():
        argv.extend(["--model", str(path) if path.exists() else model])
    else:
        argv.extend(["--hf-repo", model])
    argv.extend(["--port", str(runtime_port(config))])
    argv.extend(["--ctx-size", str(desired_context_token(config))])
    argv.extend(["--jinja", "-ngl", "99"])
    effort = config.model.reasoning_effort or "high"
    argv.extend(["--reasoning", "off" if effort == "none" else "on"])
    _append_optional_flags(argv, config)
    argv.extend(config.runtime.extra)
    return argv


_LOAD_MODES = ("auto", "none", "mmap", "mlock", "mmap+mlock", "dio")
_CACHE_TYPES = ("f16", "f32", "bf16", "q8_0", "q4_0", "q4_1", "q5_0", "q5_1")
_PLE_VALUES = ("q4", "q8", "default", "bf16")
_MTP_VALUES = ("on", "off", "auto")
_RESOURCE_FIELDS = {
    "load-mode": "load_mode",
    "cache-k": "cache_type_k",
    "cache-v": "cache_type_v",
    "ple": "ple",
    "mtp": "mtp",
}


def _append_optional_flags(argv: List[str], config: LLMConfig) -> None:
    """Add resource flags only when the user set them."""
    if config.provider in ("llamacpp", "unsloth"):
        if config.runtime.load_mode:
            argv.extend(["--load-mode", config.runtime.load_mode])
        if config.runtime.cache_type_k:
            argv.extend(["--cache-type-k", config.runtime.cache_type_k])
        if config.runtime.cache_type_v:
            argv.extend(["--cache-type-v", config.runtime.cache_type_v])
    if config.provider == "strata":
        if config.runtime.ple:
            argv.extend(["--ple", config.runtime.ple])
        if config.runtime.mtp:
            argv.extend(["--mtp", config.runtime.mtp])


def launch_argv(config: LLMConfig, *, plan: bool = False, restart: bool = False) -> List[str]:
    if config.provider == "strata":
        return strata_argv(config, plan=plan, restart=restart)
    if config.provider == "unsloth":
        if plan:
            return unsloth_argv(config)
        return unsloth_argv(config)
    if config.provider == "llamacpp":
        return llamacpp_argv(config)
    if config.provider == "ollama":
        return [
            "ollama",
            "ps",
            "#",
            f"num_ctx={desired_context_token(config)}",
            f"model={config.model.name}",
        ]
    return []


def _run(argv: List[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _format_completed(proc: subprocess.CompletedProcess) -> str:
    text = (proc.stdout or "") + (proc.stderr or "")
    text = text.strip()
    if proc.returncode != 0:
        return f"exit {proc.returncode}\n{text}"
    return text or "ok"


def apply_launch(config: LLMConfig, restart: bool) -> RuntimeResult:
    """Run the runtime CLI. Strata is planned first. Restart is never implied."""
    if config.provider == "ollama":
        shown = (
            f"num_ctx={desired_context_token(config)} (next /api/chat request; ollama ps to verify)"
        )
        return RuntimeResult(message=shown, argv=["ollama", "ps"], restarted=False, ok=True)

    if config.provider == "strata":
        plan_argv = strata_argv(config, plan=True, restart=False)
        if not restart:
            return RuntimeResult(
                message="Saved. Restart was not requested, so the running server is unchanged.\n"
                + " ".join(plan_argv),
                argv=plan_argv,
                restarted=False,
                ok=True,
            )
        plan = _run(plan_argv, timeout=120)
        plan_text = _format_completed(plan)
        if plan.returncode != 0:
            return RuntimeResult(
                message=f"strata launch --plan failed.\n{plan_text}",
                argv=plan_argv,
                restarted=False,
                ok=False,
            )
        argv = strata_argv(config, plan=False, restart=True)
        proc = _run(argv, timeout=180)
        text = _format_completed(proc)
        return RuntimeResult(
            message=f"$ {' '.join(argv)}\n{plan_text}\n{text}",
            argv=argv,
            restarted=proc.returncode == 0,
            ok=proc.returncode == 0,
        )

    if config.provider in ("unsloth", "llamacpp"):
        argv = unsloth_argv(config) if config.provider == "unsloth" else llamacpp_argv(config)
        shown = " ".join(argv)
        label = "Unsloth Studio" if config.provider == "unsloth" else "llama-server"
        if not restart:
            return RuntimeResult(
                message=f"Saved. Restart was not requested, so {label} is unchanged.\n" + shown,
                argv=argv,
                restarted=False,
                ok=True,
            )
        from clis.agent.runtime_manager import start_runtime, stop_runtime

        stopped = stop_runtime(config.provider)
        still_running = any(
            item.provider == config.provider and item.running for item in detect_local_runtimes()
        )
        if still_running:
            reason = stopped.message if not stopped.ok else f"{label} is still listening"
            return RuntimeResult(
                message=(
                    f"{label} was not relaunched because the old server is still running.\n"
                    f"{reason}"
                ),
                argv=argv,
                restarted=False,
                ok=False,
            )
        started = start_runtime(config)
        return RuntimeResult(
            message=started.message,
            argv=started.argv or argv,
            restarted=started.ok,
            ok=started.ok,
        )

    return RuntimeResult(message=f"{config.provider} is not a local runtime", argv=[], ok=False)


def probe_running_window(config: LLMConfig) -> Optional[int]:
    """Read the live context window. Ollama uses /api/ps, others use HTTP."""
    if config.provider == "ollama":
        base = (config.api.base_url or DEFAULT_BASE_URLS["ollama"]).rstrip("/")
        try:
            response = requests.get(f"{base}/api/ps", timeout=3)
            response.raise_for_status()
            return read_model_context(response.json())
        except requests.RequestException as exc:
            logger.debug("ollama ps probe failed: %s", exc)
            return None
    origin = server_origin(config.api.base_url or "")
    headers = {}
    if config.api.key:
        headers["Authorization"] = f"Bearer {config.api.key}"
    urls = [f"{origin}/health", f"{(config.api.base_url or '').rstrip('/')}/models"]
    for url in urls:
        try:
            response = requests.get(url, headers=headers, timeout=3)
        except requests.RequestException:
            continue
        if response.status_code != 200:
            continue
        try:
            found = read_model_context(response.json())
        except ValueError:
            continue
        if found:
            return found
    return None


PROBE_TIMEOUT_SECONDS = 1.0


@dataclass
class RuntimePresence:
    """What init can see for one local runtime without launching it."""

    provider: str
    installed: bool
    running: bool
    base_url: str
    models: List[str] = field(default_factory=list)


def model_names_from_payload(payload: Any) -> List[str]:
    """Collect model ids from an Ollama, Strata, or OpenAI model list."""
    if not isinstance(payload, dict):
        return []
    names: List[str] = []

    def add(value: Any) -> None:
        if isinstance(value, str) and value and value not in names:
            names.append(value)

    add(payload.get("model"))
    for key in ("models", "data"):
        items = payload.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, str):
                add(item)
            elif isinstance(item, dict):
                add(item.get("name") or item.get("model") or item.get("id"))
    return names


def _candidate_urls(provider: str) -> List[str]:
    urls = [DEFAULT_BASE_URLS[provider]]
    if provider == "unsloth":
        urls.append("http://127.0.0.1:8888/v1")
    return urls


def _probe_server(provider: str, base_url: str) -> tuple:
    """Return (running, model names). A refused key still counts as running."""
    if provider == "ollama":
        url = base_url.rstrip("/") + "/api/tags"
    elif provider in ("strata", "llamacpp"):
        url = server_origin(base_url) + "/health"
    else:
        url = base_url.rstrip("/") + "/models"
    try:
        response = requests.get(url, timeout=PROBE_TIMEOUT_SECONDS)
    except requests.RequestException:
        if provider == "llamacpp":
            return _probe_openai_models(base_url)
        return False, []
    if response.status_code == 401:
        return True, []
    if response.status_code != 200:
        if provider == "llamacpp":
            return _probe_openai_models(base_url)
        return False, []
    try:
        payload = response.json()
    except ValueError:
        names = []
        if provider == "llamacpp":
            _running, names = _probe_openai_models(base_url)
        return True, names
    names = model_names_from_payload(payload)
    if provider == "llamacpp" and not names:
        _running, names = _probe_openai_models(base_url)
    return True, names


def _probe_openai_models(base_url: str) -> tuple:
    """Read ``/v1/models`` when llama.cpp health has no model list."""
    url = base_url.rstrip("/") + "/models"
    try:
        response = requests.get(url, timeout=PROBE_TIMEOUT_SECONDS)
    except requests.RequestException:
        return False, []
    if response.status_code == 401:
        return True, []
    if response.status_code != 200:
        return False, []
    try:
        payload = response.json()
    except ValueError:
        return True, []
    return True, model_names_from_payload(payload)


def detect_local_runtimes() -> List[RuntimePresence]:
    """Look for each runtime command and its default server. Does not launch anything."""
    found: List[RuntimePresence] = []
    for provider in LOCAL_PROVIDERS:
        installed = shutil.which(runtime_binary(provider)) is not None
        seen = RuntimePresence(
            provider=provider,
            installed=installed,
            running=False,
            base_url=DEFAULT_BASE_URLS[provider],
        )
        for url in _candidate_urls(provider):
            running, models = _probe_server(provider, url)
            if running:
                seen.running = True
                seen.base_url = url
                seen.models = models
                break
        found.append(seen)
    return found


def preferred_runtime_index(presences: List[RuntimePresence]) -> int:
    """Prefer a server that already has a model, then any installed command."""
    for index, item in enumerate(presences):
        if item.running and item.models:
            return index
    for index, item in enumerate(presences):
        if item.running or item.installed:
            return index
    return 0


def format_runtime_scan(presences: List[RuntimePresence]) -> str:
    """One block of text for ``clis init``."""
    lines = ["Local runtimes on this machine:"]
    for index, item in enumerate(presences, start=1):
        command = "command found" if item.installed else "command not found"
        if item.running:
            server = f"server {item.base_url}"
        else:
            server = "server not running"
        if item.models:
            shown = ", ".join(item.models[:8])
            models = f"models: {shown}"
        else:
            models = "no model reported"
        lines.append(f"  {index}. {item.provider:<9} {command}; {server}; {models}")
    return "\n".join(lines)


def ollama_model_names(base_url: str) -> List[str]:
    base = (base_url or DEFAULT_BASE_URLS["ollama"]).rstrip("/")
    try:
        response = requests.get(f"{base}/api/tags", timeout=3)
        response.raise_for_status()
    except requests.RequestException as exc:
        logger.debug("ollama list failed: %s", exc)
        return []
    names = []
    for item in response.json().get("models") or []:
        name = item.get("name")
        if name:
            names.append(name)
    return names


def _save_context(config: LLMConfig, tokens: int) -> None:
    if tokens > QWEN4_WINDOW_CEILING:
        raise ValueError(f"{tokens} is above the laptop ceiling of {QWEN4_WINDOW_CEILING} (512k)")
    config.model.context.desired_window = tokens
    config.runtime.context = format_context_size(tokens)
    config.runtime.ctx_size = tokens


def handle_runtime_command(
    config_manager: ConfigManager,
    name: str,
    arg: str,
) -> RuntimeResult:
    """Apply a TUI or CLI runtime command and persist llm.yaml."""
    value, restart = _split_restart(arg)
    try:
        config = config_manager.load_llm_config()
    except ValueError:
        if name == "runtime" and is_local_provider(value):
            config = LLMConfig()
            apply_local_profile(config, value)
            config_manager.save_llm_config(config)
            return RuntimeResult(
                message=(
                    f"Provider set to {value}. The previous provider was not a local runtime.\n"
                    f"Base URL: {config.api.base_url}\n"
                    f"Desired window: {config.model.context.desired_window}"
                ),
                argv=[],
            )
        raise

    if name == "runtime":
        if not value:
            window = (
                desired_context_token(config)
                if is_local_provider(config.provider)
                else config.model.context.window_size
            )
            return RuntimeResult(
                message=f"Provider: {config.provider}\nModel: {config.model.name}\nBase URL: {config.api.base_url}\nDesired window: {window}",
                argv=launch_argv(config) if is_local_provider(config.provider) else [],
            )
        if not is_local_provider(value):
            return RuntimeResult(
                message="Unknown runtime {0}. Use ollama, strata, unsloth, or llamacpp.".format(
                    value
                ),
                argv=[],
                ok=False,
            )
        apply_local_profile(config, value)
        if value == "strata":
            align_strata_launch(config)
        config_manager.save_llm_config(config)
        return RuntimeResult(
            message=(
                f"Provider set to {value}. The other runtime was not started.\n"
                f"Base URL: {config.api.base_url}\n"
                f"Desired window: {config.model.context.desired_window}"
            ),
            argv=[],
        )

    if not is_local_provider(config.provider):
        return RuntimeResult(
            message=(
                f"Provider is {config.provider}. "
                "Switch with /runtime ollama|strata|unsloth|llamacpp first."
            ),
            argv=[],
            ok=False,
        )

    if name == "model":
        if not value:
            lines = [
                f"Model: {config.runtime.model or config.model.name}",
                f"Provider: {config.provider}",
            ]
            from clis.agent.runtime_manager import format_models, list_models

            records = list_models(config)
            if records:
                lines.append(format_models(records))
            return RuntimeResult(message="\n".join(lines), argv=launch_argv(config))
        config.model.name = value
        config.runtime.model = value
        if config.provider == "strata":
            align_strata_launch(config)
        config_manager.save_llm_config(config)
        if config.provider == "ollama":
            return RuntimeResult(
                message=f"Model set to {value}. The next request uses this name.",
                argv=["ollama", "ps"],
            )
        result = apply_launch(config, restart)
        result.message = f"Model set to {value}.\n" + result.message
        return result

    if name == "context":
        if not value:
            return RuntimeResult(
                message=f"Desired context: {format_context_size(desired_context_token(config))}",
                argv=launch_argv(config),
            )
        tokens = parse_context_size(value)
        _save_context(config, tokens)
        config_manager.save_llm_config(config)
        if config.provider == "ollama":
            return RuntimeResult(
                message=f"num_ctx={tokens} ({format_context_size(tokens)}). Applied on the next /api/chat request. Check with ollama ps.",
                argv=["ollama", "ps"],
            )
        result = apply_launch(config, restart)
        result.message = f"Context set to {format_context_size(tokens)}.\n" + result.message
        return result

    if name == "kv":
        if config.provider != "strata":
            return RuntimeResult(
                message="--kv is a strata launch flag. Ollama's KV type is an environment variable on ollama serve and is not changed here.",
                argv=[],
                ok=config.provider == "ollama",
            )
        if not value:
            return RuntimeResult(
                message=f"kv: {config.runtime.kv or '(unset)'}", argv=strata_argv(config, plan=True)
            )
        config.runtime.kv = value
        config_manager.save_llm_config(config)
        result = apply_launch(config, restart)
        result.message = f"kv set to {value}.\n" + result.message
        return result

    if name == "port":
        if not value:
            return RuntimeResult(
                message=f"port: {config.runtime.port or '(default)'}\n{config.api.base_url}",
                argv=launch_argv(config),
            )
        port = int(value)
        config.runtime.port = port
        if config.provider == "strata":
            config.api.base_url = f"http://127.0.0.1:{port}/v1"
        elif config.provider in ("unsloth", "llamacpp"):
            config.api.base_url = f"http://127.0.0.1:{port}/v1"
        elif config.provider == "ollama":
            config.api.base_url = f"http://127.0.0.1:{port}"
        config_manager.save_llm_config(config)
        if config.provider == "ollama":
            return RuntimeResult(
                message=f"Ollama base URL set to {config.api.base_url}. This does not move a running ollama serve.",
                argv=[],
            )
        result = apply_launch(config, restart)
        result.message = f"Port set to {port}.\n" + result.message
        return result

    if name in _RESOURCE_FIELDS:
        return _handle_resource_setting(config_manager, config, name, value, restart)

    if name == "apply":
        if not restart:
            argv = launch_argv(config, plan=True)
            return RuntimeResult(
                message="Not restarted. Re-run with --restart to launch.\n" + " ".join(argv),
                argv=argv,
            )
        result = apply_launch(config, True)
        if result.ok:
            probed = probe_running_window(config)
            if probed:
                config.model.context.actual_window = probed
                config_manager.save_llm_config(config)
                result.message += f"\nServer reported context {probed}."
        return result

    return RuntimeResult(message=f"Unknown runtime command /{name}", argv=[], ok=False)


def _handle_resource_setting(
    config_manager: ConfigManager,
    config: LLMConfig,
    name: str,
    value: str,
    restart: bool,
) -> RuntimeResult:
    """Save an optional resource flag. Launch-scoped changes still need --restart."""
    field = _RESOURCE_FIELDS[name]
    allowed = {
        "load-mode": _LOAD_MODES,
        "cache-k": _CACHE_TYPES,
        "cache-v": _CACHE_TYPES,
        "ple": _PLE_VALUES,
        "mtp": _MTP_VALUES,
    }[name]
    llama_like = name in ("load-mode", "cache-k", "cache-v")
    if llama_like and config.provider not in ("llamacpp", "unsloth", "ollama"):
        return RuntimeResult(
            message=f"/{name} is for llama.cpp, Unsloth, or Ollama.",
            argv=[],
            ok=False,
        )
    if name in ("ple", "mtp") and config.provider != "strata":
        return RuntimeResult(message=f"/{name} is a strata launch flag.", argv=[], ok=False)
    if llama_like and config.provider == "ollama" and name != "cache-k":
        return RuntimeResult(
            message=f"/{name} is a llama.cpp/Unsloth launch flag. Ollama does not use it.",
            argv=[],
            ok=False,
        )
    current = getattr(config.runtime, field) or "(unset)"
    if not value:
        return RuntimeResult(message=f"{name}: {current}", argv=launch_argv(config), ok=True)
    if value not in allowed:
        return RuntimeResult(
            message=f"Unknown {name} {value}. Use {', '.join(allowed)}.",
            argv=[],
            ok=False,
        )
    setattr(config.runtime, field, value)
    config_manager.save_llm_config(config)
    if config.provider == "ollama":
        return RuntimeResult(
            message=(
                f"{name} set to {value}. "
                "Ollama picks this up only when CLIS starts ollama serve. "
                "A running Ollama.app is unchanged."
            ),
            argv=["ollama", "serve"],
            ok=True,
        )
    result = apply_launch(config, restart)
    result.message = f"{name} set to {value}.\n" + result.message
    return result
