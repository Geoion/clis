"""Install, start, stop, and model actions for local runtimes.

Each runtime keeps its own model names. CLIS only wraps the commands that
runtime already provides.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from clis.agent.runtime_ctl import (
    RuntimeResult,
    detect_local_runtimes,
    llamacpp_argv,
    runtime_binary,
    unsloth_argv,
)
from clis.config.models import LLMConfig
from clis.config.profiles import LOCAL_PROVIDERS, is_local_provider
from clis.utils.platform import get_clis_dir

_OLLAMA_APP = Path("/Applications/Ollama.app")
_ACTIONS = ("install", "upgrade", "start", "stop", "models", "pull", "rm")


@dataclass
class ModelRecord:
    """One model name as the runtime itself reports it."""

    runtime: str
    ref: str
    label: str
    present: bool = True
    served: bool = False


def runtime_dir() -> Path:
    path = get_clis_dir() / "runtime"
    path.mkdir(parents=True, exist_ok=True)
    return path


def pid_path(provider: str) -> Path:
    return runtime_dir() / f"{provider}.pid"


def _run(argv: List[str], timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode() if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return subprocess.CompletedProcess(argv, 1, stdout, stderr or "timed out")


def _text(proc: subprocess.CompletedProcess) -> str:
    return ((proc.stdout or "") + (proc.stderr or "")).strip()


def brew_formula_installed(formula: str) -> bool:
    if shutil.which("brew") is None:
        return False
    proc = _run(["brew", "list", "--formula", formula], timeout=30)
    return proc.returncode == 0


def ollama_app_present() -> bool:
    if _OLLAMA_APP.exists():
        return True
    found = shutil.which("ollama")
    if not found:
        return False
    try:
        resolved = str(Path(found).resolve())
    except OSError:
        resolved = found
    return "Ollama.app" in resolved


def install_source(provider: str) -> str:
    """Where this runtime's command came from."""
    if provider == "ollama":
        if brew_formula_installed("ollama"):
            return "Homebrew"
        if ollama_app_present():
            return "Ollama.app"
        if shutil.which("ollama"):
            return "PATH"
        return "not installed"
    if provider == "llamacpp":
        if brew_formula_installed("llama.cpp"):
            return "Homebrew"
        if shutil.which("llama-server"):
            return "PATH"
        return "not installed"
    binary = runtime_binary(provider)
    if shutil.which(binary):
        return "PATH"
    return "not installed"


def install_plan(provider: str, *, upgrade: bool = False) -> RuntimeResult:
    """Return the command CLIS would run, without executing it."""
    if provider not in LOCAL_PROVIDERS:
        return RuntimeResult(message=f"Unknown runtime {provider}.", argv=[], ok=False)
    if provider == "unsloth":
        return RuntimeResult(
            message="Unsloth is installed with its own installer. CLIS does not install it.",
            argv=[],
            ok=False,
        )
    if provider == "strata":
        if shutil.which("strata") is None:
            return RuntimeResult(
                message=(
                    "strata is not on PATH. Install the Strata CLI with Strata's own "
                    "installer, then run clis runtime install strata."
                ),
                argv=[],
                ok=False,
            )
        argv = ["strata", "update", "--yes"] if upgrade else ["strata", "install", "--yes"]
        return RuntimeResult(message=" ".join(argv), argv=argv, ok=True)
    if provider in ("ollama", "llamacpp"):
        if shutil.which("brew") is None:
            return RuntimeResult(
                message="Homebrew is not on PATH. Install it from https://brew.sh first.",
                argv=[],
                ok=False,
            )
        formula = "ollama" if provider == "ollama" else "llama.cpp"
        if provider == "ollama" and ollama_app_present() and not brew_formula_installed("ollama"):
            action = "update" if upgrade else "install"
            return RuntimeResult(
                message=(
                    "Ollama.app is already installed. CLIS will not replace it with "
                    f"Homebrew. Use the app's own {action}."
                ),
                argv=[],
                ok=False,
            )
        installed = brew_formula_installed(formula)
        if upgrade and not installed:
            return RuntimeResult(
                message=f"{formula} is not installed with Homebrew.",
                argv=[],
                ok=False,
            )
        verb = "upgrade" if upgrade or installed else "install"
        argv = ["brew", verb, formula]
        return RuntimeResult(message=" ".join(argv), argv=argv, ok=True)
    return RuntimeResult(message=f"Unknown runtime {provider}.", argv=[], ok=False)


def install_runtime(provider: str, *, upgrade: bool = False) -> RuntimeResult:
    """Run the planned install or upgrade command."""
    plan = install_plan(provider, upgrade=upgrade)
    if not plan.ok or not plan.argv:
        return plan
    proc = subprocess.run(plan.argv, check=False)
    if proc.returncode != 0:
        return RuntimeResult(
            message=f"{' '.join(plan.argv)} failed with exit {proc.returncode}.",
            argv=plan.argv,
            ok=False,
        )
    return RuntimeResult(message=f"Finished: {' '.join(plan.argv)}", argv=plan.argv, ok=True)


def record_started_process(provider: str, pid: int, argv: List[str]) -> None:
    """Remember a process CLIS started so stop can identify it later."""
    payload = {
        "pid": pid,
        "started": time.time(),
        "command": " ".join(argv),
        "binary": Path(argv[0]).name,
        "owned": True,
    }
    pid_path(provider).write_text(json.dumps(payload), encoding="utf-8")


def _write_owned_marker(provider: str, argv: List[str]) -> None:
    record_started_process(provider, 0, argv)


def _read_pid(provider: str) -> Optional[dict]:
    path = pid_path(provider)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("pid") in (None, "") and not data.get("owned"):
        return None
    return data


def _owned_process(record: dict):
    try:
        import psutil
    except ImportError:
        return None
    try:
        pid = int(record.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        proc = psutil.Process(pid)
    except (psutil.Error, ValueError, TypeError):
        return None
    if not proc.is_running():
        return None
    binary = str(record.get("binary") or "")
    try:
        cmdline = " ".join(proc.cmdline())
        started = float(proc.create_time())
    except (psutil.Error, OSError):
        return None
    if binary and binary not in cmdline:
        return None
    recorded = float(record.get("started") or 0)
    if recorded and abs(started - recorded) > 30:
        return None
    return proc


def _server_running(config: LLMConfig) -> bool:
    for item in detect_local_runtimes():
        if item.provider == config.provider:
            return item.running
    return False


def start_runtime(config: LLMConfig) -> RuntimeResult:
    """Start the configured runtime when its server is not already up."""
    if not is_local_provider(config.provider):
        return RuntimeResult(message=f"{config.provider} is not a local runtime.", argv=[], ok=False)
    if _server_running(config):
        return RuntimeResult(
            message=f"{config.provider} is already running at {config.api.base_url}.",
            argv=[],
            ok=True,
        )
    if config.provider == "ollama":
        if shutil.which("ollama") is None:
            return RuntimeResult(message="ollama is not on PATH.", argv=[], ok=False)
        argv = ["ollama", "serve"]
    elif config.provider == "strata":
        from clis.agent.runtime_ctl import strata_argv

        if shutil.which("strata") is None:
            return RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
        argv = strata_argv(config, plan=False, restart=False)
        proc = _run(argv, timeout=180)
        text = _text(proc)
        if proc.returncode == 0:
            _write_owned_marker("strata", argv)
        return RuntimeResult(
            message=f"$ {' '.join(argv)}\n{text or 'ok'}",
            argv=argv,
            ok=proc.returncode == 0,
        )
    elif config.provider == "unsloth":
        if shutil.which("unsloth") is None:
            return RuntimeResult(message="unsloth is not on PATH.", argv=[], ok=False)
        argv = unsloth_argv(config)
    elif config.provider == "llamacpp":
        if shutil.which("llama-server") is None:
            return RuntimeResult(message="llama-server is not on PATH.", argv=[], ok=False)
        try:
            argv = llamacpp_argv(config)
        except ValueError as exc:
            return RuntimeResult(message=str(exc), argv=[], ok=False)
    else:
        return RuntimeResult(message=f"{config.provider} is not a local runtime.", argv=[], ok=False)

    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return RuntimeResult(
            message=f"Failed to start {config.provider}: {exc}",
            argv=argv,
            ok=False,
        )
    record_started_process(config.provider, proc.pid, argv)
    return RuntimeResult(
        message=f"Started {config.provider} in the background:\n{' '.join(argv)}",
        argv=argv,
        ok=True,
    )


def stop_runtime(provider: str) -> RuntimeResult:
    """Stop only a process CLIS started and can still identify."""
    record = _read_pid(provider)
    if record is None:
        return RuntimeResult(
            message=f"No CLIS-owned {provider} process is recorded.",
            argv=[],
            ok=False,
        )
    if provider == "strata":
        if shutil.which("strata") is None:
            return RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
        argv = ["strata", "launch", "--stop"]
        proc = _run(argv, timeout=60)
        pid_path(provider).unlink(missing_ok=True)
        return RuntimeResult(
            message=_text(proc) or f"Stopped the CLIS-owned {provider} server.",
            argv=argv,
            ok=proc.returncode == 0,
        )
    proc = _owned_process(record)
    if proc is None:
        pid_path(provider).unlink(missing_ok=True)
        return RuntimeResult(
            message=f"The recorded {provider} process is gone or does not match.",
            argv=[],
            ok=False,
        )
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        proc.terminate()
    deadline = time.time() + 3
    while time.time() < deadline and proc.is_running():
        time.sleep(0.1)
    if proc.is_running():
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
    pid_path(provider).unlink(missing_ok=True)
    return RuntimeResult(message=f"Stopped the CLIS-owned {provider} process.", argv=[], ok=True)


def _ollama_names(config: LLMConfig) -> List[str]:
    from clis.agent.runtime_ctl import ollama_model_names

    names = ollama_model_names(config.api.base_url)
    if names:
        return names
    if shutil.which("ollama") is None:
        return []
    proc = _run(["ollama", "list"], timeout=8)
    if proc.returncode != 0:
        return []
    found: List[str] = []
    for line in (proc.stdout or "").splitlines()[1:]:
        parts = line.split()
        if parts:
            found.append(parts[0])
    return found


def _strata_names() -> List[str]:
    if shutil.which("strata") is None:
        return []
    proc = _run(["strata", "models", "list", "--json"], timeout=30)
    if proc.returncode != 0:
        return []
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError:
        return []
    names: List[str] = []
    for item in payload.get("models") or []:
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
            if name:
                names.append(str(name))
    return names


def _llamacpp_cache_names() -> List[str]:
    if shutil.which("llama-server") is None:
        return []
    proc = _run(["llama-server", "--cache-list"], timeout=20)
    names: List[str] = []
    for line in ((proc.stdout or "") + (proc.stderr or "")).splitlines():
        text = line.strip()
        if not text or text.lower().startswith("number of models"):
            continue
        if ". " in text[:6]:
            text = text.split(". ", 1)[1].strip()
        if text and text not in names:
            names.append(text)
    return names


def _configured_model(config: LLMConfig, provider: str) -> str:
    if config.provider != provider:
        return ""
    return config.runtime.model or config.model.name or ""


def _unsloth_names(config: LLMConfig) -> List[str]:
    names: List[str] = []
    configured = _configured_model(config, "unsloth")
    if configured:
        names.append(configured)
    for item in detect_local_runtimes():
        if item.provider == "unsloth":
            for name in item.models:
                if name not in names:
                    names.append(name)
    return names


def list_models(config: LLMConfig, provider: Optional[str] = None) -> List[ModelRecord]:
    """Catalog records from the runtime's own model manager."""
    chosen = provider or config.provider
    served = set()
    for item in detect_local_runtimes():
        if item.provider == chosen:
            served.update(item.models)
    present_names = set()
    if chosen == "ollama":
        names = _ollama_names(config)
        present_names.update(names)
    elif chosen == "strata":
        names = _strata_names()
        present_names.update(names)
    elif chosen == "llamacpp":
        cache = _llamacpp_cache_names()
        names = list(cache)
        present_names.update(cache)
        configured = _configured_model(config, "llamacpp")
        if configured and configured not in names:
            names.append(configured)
            path = Path(configured).expanduser()
            if configured.endswith(".gguf") and path.exists():
                present_names.add(configured)
    elif chosen == "unsloth":
        names = _unsloth_names(config)
        present_names.update(served)
        configured = _configured_model(config, "unsloth")
        if configured:
            path = Path(configured).expanduser()
            if path.exists():
                present_names.add(configured)
    else:
        names = []
    records = []
    for name in names:
        records.append(
            ModelRecord(
                runtime=chosen,
                ref=name,
                label=name,
                present=name in present_names,
                served=name in served,
            )
        )
    return records


def format_models(records: List[ModelRecord]) -> str:
    if not records:
        return "No models reported."
    lines = []
    for item in records:
        if item.served:
            mark = "served"
        elif item.present:
            mark = "present"
        else:
            mark = "configured"
        lines.append(f"{item.runtime}  {item.ref}  {mark}")
    return "\n".join(lines)


def _remember_model(config: LLMConfig, name: str) -> None:
    config.model.name = name
    config.runtime.model = name


def pull_model(config: LLMConfig, name: str, *, echo: bool = True) -> RuntimeResult:
    """Ask the current runtime to fetch one of its own model names."""
    if not name:
        return RuntimeResult(message="Model name is required.", argv=[], ok=False)
    if config.provider == "ollama":
        if shutil.which("ollama") is None:
            return RuntimeResult(message="ollama is not on PATH.", argv=[], ok=False)
        argv = ["ollama", "pull", name]
        proc = subprocess.run(argv, check=False) if echo else _run(argv, timeout=3600)
        return RuntimeResult(
            message=f"Finished: {' '.join(argv)}" if proc.returncode == 0 else f"{' '.join(argv)} failed.",
            argv=argv,
            ok=proc.returncode == 0,
        )
    if config.provider == "strata":
        if shutil.which("strata") is None:
            return RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
        argv = ["strata", "install", "--model", name, "--yes"]
        proc = subprocess.run(argv, check=False) if echo else _run(argv, timeout=3600)
        return RuntimeResult(
            message=f"Finished: {' '.join(argv)}" if proc.returncode == 0 else f"{' '.join(argv)} failed.",
            argv=argv,
            ok=proc.returncode == 0,
        )
    if config.provider == "llamacpp":
        path = Path(name).expanduser()
        if name.endswith(".gguf") or path.exists():
            _remember_model(config, name)
            return RuntimeResult(
                message=f"Local GGUF recorded as the llama.cpp model: {name}",
                argv=[],
                ok=True,
            )
        if shutil.which("llama-server") is None:
            return RuntimeResult(message="llama-server is not on PATH.", argv=[], ok=False)
        argv = [
            "llama-server",
            "--hf-repo",
            name,
            "--port",
            "19931",
            "-ngl",
            "0",
            "--no-webui",
        ]
        try:
            proc = subprocess.Popen(  # noqa: S603
                argv,
                start_new_session=True,
                stdout=None if echo else subprocess.DEVNULL,
                stderr=None if echo else subprocess.DEVNULL,
            )
        except OSError as exc:
            return RuntimeResult(message=f"Failed to pull {name}: {exc}", argv=argv, ok=False)
        deadline = time.time() + 3600
        found = False
        while time.time() < deadline:
            cached = _llamacpp_cache_names()
            if any(item == name or item.startswith(name + ":") for item in cached):
                found = True
                break
            if proc.poll() is not None:
                break
            time.sleep(1)
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            proc.terminate()
        if found:
            _remember_model(config, name)
            return RuntimeResult(message=f"llama.cpp cache now has {name}.", argv=argv, ok=True)
        return RuntimeResult(message=f"llama.cpp did not finish downloading {name}.", argv=argv, ok=False)
    if config.provider == "unsloth":
        return RuntimeResult(
            message="Unsloth uses the model path in llm.yaml. Set it with /model.",
            argv=[],
            ok=False,
        )
    return RuntimeResult(message=f"{config.provider} is not a local runtime.", argv=[], ok=False)


def remove_model(config: LLMConfig, name: str) -> RuntimeResult:
    """Ask the current runtime to remove one of its own model names."""
    if not name:
        return RuntimeResult(message="Model name is required.", argv=[], ok=False)
    if config.provider == "ollama":
        if shutil.which("ollama") is None:
            return RuntimeResult(message="ollama is not on PATH.", argv=[], ok=False)
        argv = ["ollama", "rm", name]
        proc = _run(argv, timeout=60)
        return RuntimeResult(message=_text(proc) or "ok", argv=argv, ok=proc.returncode == 0)
    if config.provider == "strata":
        if shutil.which("strata") is None:
            return RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
        argv = ["strata", "models", "remove", "--yes", name]
        proc = _run(argv, timeout=60)
        return RuntimeResult(message=_text(proc) or "ok", argv=argv, ok=proc.returncode == 0)
    if config.provider == "llamacpp":
        cleared = False
        if config.runtime.model == name:
            config.runtime.model = None
            cleared = True
        if config.model.name == name:
            config.model.name = "qwen4"
            cleared = True
        note = " Cleared the matching CLIS config reference." if cleared else ""
        return RuntimeResult(
            message=(
                f"llama.cpp has no remove command. CLIS left the cache file for {name} in place."
                + note
            ),
            argv=[],
            ok=True,
        )
    return RuntimeResult(
        message=f"{config.provider} does not expose a model remove command.",
        argv=[],
        ok=False,
    )


def _version_line(provider: str, binary: str) -> str:
    path = shutil.which(binary)
    if not path:
        return "command not found"
    try:
        proc = _run([binary, "--version"], timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return path
    lines = [line.strip() for line in _text(proc).splitlines() if line.strip()]
    for line in lines:
        lowered = line.lower()
        if lowered.startswith("warning:"):
            if "client version is" in lowered:
                return "ollama " + line.split("is", 1)[-1].strip()
            continue
        return line
    return lines[0] if lines else path


def format_status(config: Optional[LLMConfig] = None) -> str:
    """One block covering every local runtime."""
    lines = ["Local runtimes:"]
    current = config.provider if config is not None else ""
    current_model = ""
    if config is not None:
        current_model = config.runtime.model or config.model.name or ""
    for item in detect_local_runtimes():
        binary = runtime_binary(item.provider)
        installed = "installed" if item.installed else "not installed"
        running = f"running {item.base_url}" if item.running else "stopped"
        version = _version_line(item.provider, binary)
        source = install_source(item.provider)
        mark = " current" if item.provider == current else ""
        model = ""
        if item.provider == current and current_model:
            model = f"; model {current_model}"
        elif item.models:
            model = f"; model {item.models[0]}"
        lines.append(
            f"  {item.provider}{mark}: {installed}; {source}; {running}; {version}{model}"
        )
        if item.models:
            lines.append("    models: " + ", ".join(item.models[:8]))
    return "\n".join(lines)


def run_runtime_action(
    config: LLMConfig,
    action: str,
    arg: str = "",
    *,
    upgrade: bool = False,
    echo: bool = False,
    config_manager=None,
) -> RuntimeResult:
    """Dispatch one management action for the TUI or CLI."""
    if action == "status":
        return RuntimeResult(message=format_status(config), argv=[], ok=True)
    if action == "install":
        return install_runtime(arg or config.provider, upgrade=False)
    if action == "upgrade":
        return install_runtime(arg or config.provider, upgrade=True)
    if action == "start":
        return start_runtime(config)
    if action == "stop":
        return stop_runtime(arg or config.provider)
    if action == "models":
        records = list_models(config, arg or config.provider)
        return RuntimeResult(message=format_models(records), argv=[], ok=True)
    if action == "pull":
        result = pull_model(config, arg, echo=echo)
        if result.ok and config_manager is not None:
            config_manager.save_llm_config(config)
        return result
    if action == "rm":
        result = remove_model(config, arg)
        if result.ok and config_manager is not None and config.provider == "llamacpp":
            config_manager.save_llm_config(config)
        return result
    del upgrade
    return RuntimeResult(message=f"Unknown runtime action {action}.", argv=[], ok=False)


def is_runtime_action(name: str) -> bool:
    return name in _ACTIONS
