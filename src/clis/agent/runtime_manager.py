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
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Generator, List, Optional

import requests

from clis.agent.providers.local_openai import server_origin
from clis.agent.runtime_ctl import (
    RuntimeResult,
    _candidate_urls,
    detect_local_runtimes,
    llamacpp_argv,
    runtime_binary,
    unsloth_argv,
)
from clis.config.models import LLMConfig
from clis.config.profiles import DEFAULT_BASE_URLS, LOCAL_PROVIDERS, is_local_provider
from clis.utils.platform import get_clis_dir

_OLLAMA_APP = Path("/Applications/Ollama.app")
_ACTIONS = ("install", "upgrade", "start", "stop", "models", "pull", "rm")
LOAD_TIMEOUT_SECONDS = 600
LOAD_POLL_SECONDS = 0.5
_LOAD_LOCK = threading.Lock()
_LOAD_PROBE_TIMEOUT = 1.0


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
        return RuntimeResult(
            message=f"{config.provider} is not a local runtime.", argv=[], ok=False
        )
    if _server_running(config):
        return RuntimeResult(
            message=f"{config.provider} is already running at {config.api.base_url}.",
            argv=[],
            ok=True,
        )
    env = None
    if config.provider == "ollama":
        if shutil.which("ollama") is None:
            return RuntimeResult(message="ollama is not on PATH.", argv=[], ok=False)
        argv = ["ollama", "serve"]
        if config.runtime.cache_type_k:
            env = os.environ.copy()
            env["OLLAMA_KV_CACHE_TYPE"] = config.runtime.cache_type_k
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
        return RuntimeResult(
            message=f"{config.provider} is not a local runtime.", argv=[], ok=False
        )

    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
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


@dataclass
class LoadState:
    """Whether the configured runtime can answer, and a short load phrase."""

    reachable: bool
    ready: bool
    detail: str = ""


def format_load_status(provider: str, elapsed_s: float = 0.0, detail: str = "") -> str:
    """One status phrase for a runtime that is still loading."""
    parts = [f"loading {provider}"]
    if detail:
        parts.append(detail)
    if elapsed_s >= 1:
        parts.append(f"{int(elapsed_s)}s")
    return " · ".join(parts)


def _load_headers(config: LLMConfig) -> dict:
    if config.api.key:
        return {"Authorization": f"Bearer {config.api.key}"}
    return {}


def _http_get(url: str, headers: Optional[dict] = None):
    try:
        return requests.get(url, headers=headers or {}, timeout=_LOAD_PROBE_TIMEOUT)
    except requests.RequestException:
        return None


def _load_urls(config: LLMConfig) -> List[str]:
    urls: List[str] = []
    if config.api.base_url:
        urls.append(config.api.base_url)
    for url in _candidate_urls(config.provider):
        if url not in urls:
            urls.append(url)
    if not urls:
        urls.append(DEFAULT_BASE_URLS.get(config.provider, ""))
    return [url for url in urls if url]


def short_load_detail(line: str) -> str:
    """Turn a runtime log line into a short status-bar phrase."""
    text = (line or "").strip()
    lowered = text.lower()
    if "almost ready" in lowered:
        return "almost ready"
    if "expert cache" in lowered or "filling the gpu" in lowered:
        return "filling expert cache"
    if "mapping the experts" in lowered or "experts loaded" in lowered:
        return "mapping experts"
    if "reading the model's weights" in lowered or "reading the model" in lowered:
        return "reading weights"
    if "loading the vision" in lowered:
        return "loading vision"
    if "loading the model" in lowered or "loading model" in lowered:
        return "loading model"
    if "still starting" in lowered:
        return "starting"
    if "starting the engine" in lowered:
        return "starting"
    return ""


def strata_load_detail() -> str:
    """Read the newest Strata server log for the current load step."""
    folder = Path.home() / ".local" / "state" / "strata" / "runtime"
    if not folder.is_dir():
        return ""
    logs = sorted(folder.glob("*.server.log"), key=lambda path: path.stat().st_mtime, reverse=True)
    if not logs:
        return ""
    try:
        lines = logs[0].read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(lines[-80:]):
        lowered = line.lower()
        if (
            lowered.startswith("ready:")
            or "reading the prompt" in lowered
            or "answering:" in lowered
        ):
            return ""
        if "done:" in lowered:
            return ""
        detail = short_load_detail(line)
        if detail:
            return detail
    return ""


def probe_runtime_load(config: LLMConfig) -> LoadState:
    """See whether the configured runtime is reachable and ready to answer."""
    headers = _load_headers(config)
    provider = config.provider
    if provider == "strata":
        for base in _load_urls(config):
            response = _http_get(server_origin(base) + "/health", headers)
            if response is None:
                continue
            if response.status_code == 401:
                return LoadState(reachable=True, ready=True)
            if response.status_code != 200:
                continue
            try:
                payload = response.json()
            except ValueError:
                return LoadState(reachable=True, ready=True)
            loaded = payload.get("loaded") if isinstance(payload, dict) else True
            if loaded is False:
                return LoadState(
                    reachable=True,
                    ready=False,
                    detail=strata_load_detail() or "loading model",
                )
            return LoadState(reachable=True, ready=True)
        return LoadState(reachable=False, ready=False, detail="starting")
    if provider == "llamacpp":
        saw_loading = False
        for base in _load_urls(config):
            response = _http_get(server_origin(base) + "/health", headers)
            if response is None:
                models = _http_get(base.rstrip("/") + "/models", headers)
                if models is not None and models.status_code in (200, 401):
                    return LoadState(reachable=True, ready=True)
                continue
            if response.status_code in (200, 401):
                return LoadState(reachable=True, ready=True)
            if response.status_code == 503:
                saw_loading = True
        if saw_loading:
            return LoadState(reachable=True, ready=False, detail="loading model")
        return LoadState(reachable=False, ready=False)
    if provider == "ollama":
        for base in _load_urls(config):
            response = _http_get(base.rstrip("/") + "/api/tags", headers)
            if response is None or response.status_code not in (200, 401):
                continue
            if ollama_model_loaded(config, base):
                return LoadState(reachable=True, ready=True)
            return LoadState(reachable=True, ready=False, detail="loading model")
        return LoadState(reachable=False, ready=False)
    for base in _load_urls(config):
        response = _http_get(base.rstrip("/") + "/models", headers)
        if response is not None and response.status_code in (200, 401):
            return LoadState(reachable=True, ready=True)
    return LoadState(reachable=False, ready=False)


def ollama_names_match(wanted: str, reported: str) -> bool:
    """Match an Ollama model name, treating a missing tag as ``:latest``."""
    left = (wanted or "").strip().lower()
    right = (reported or "").strip().lower()
    if not left or not right:
        return False
    if left == right:
        return True
    return left + ":latest" == right or right + ":latest" == left


def ollama_model_loaded(config: LLMConfig, base_url: str = "") -> bool:
    """True when ``/api/ps`` already lists the configured Ollama model."""
    base = (base_url or config.api.base_url or DEFAULT_BASE_URLS["ollama"]).rstrip("/")
    response = _http_get(base + "/api/ps", _load_headers(config))
    if response is None or response.status_code != 200:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    wanted = config.model.name or config.runtime.model or ""
    rows = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return False
    for item in rows:
        if not isinstance(item, dict):
            continue
        reported = str(item.get("name") or item.get("model") or "")
        if ollama_names_match(wanted, reported):
            return True
    return False


_OLLAMA_WARMUP_LOCK = threading.Lock()
_OLLAMA_WARMUP_THREAD: Optional[threading.Thread] = None
_OLLAMA_WARMUP_ERROR = ""


def _warmup_ollama(config: LLMConfig) -> None:
    """Ask Ollama to load the configured model before the first chat."""
    global _OLLAMA_WARMUP_ERROR
    from clis.agent.runtime_ctl import desired_context_token

    base = (config.api.base_url or DEFAULT_BASE_URLS["ollama"]).rstrip("/")
    payload = {
        "model": config.model.name or config.runtime.model,
        "prompt": "",
        "stream": False,
        "keep_alive": config.runtime.keep_alive or "30m",
        "options": {"num_ctx": desired_context_token(config)},
    }
    try:
        response = requests.post(
            base + "/api/generate",
            json=payload,
            headers=_load_headers(config),
            timeout=LOAD_TIMEOUT_SECONDS,
        )
        if response.status_code >= 400:
            _OLLAMA_WARMUP_ERROR = (response.text or f"HTTP {response.status_code}").strip()
    except requests.RequestException as exc:
        _OLLAMA_WARMUP_ERROR = str(exc)


def start_ollama_warmup(config: LLMConfig) -> None:
    """Load the Ollama model in the background if it is not already resident."""
    global _OLLAMA_WARMUP_THREAD, _OLLAMA_WARMUP_ERROR
    with _OLLAMA_WARMUP_LOCK:
        if _OLLAMA_WARMUP_THREAD is not None and _OLLAMA_WARMUP_THREAD.is_alive():
            return
        _OLLAMA_WARMUP_ERROR = ""
        _OLLAMA_WARMUP_THREAD = threading.Thread(
            target=_warmup_ollama,
            args=(config,),
            name="clis-ollama-warmup",
            daemon=True,
        )
        _OLLAMA_WARMUP_THREAD.start()


def ollama_warmup_error() -> str:
    thread = _OLLAMA_WARMUP_THREAD
    if thread is not None and thread.is_alive():
        return ""
    return _OLLAMA_WARMUP_ERROR


def strata_is_starting() -> bool:
    """True when ``strata launch --status`` reports a start already in progress."""
    if shutil.which("strata") is None:
        return False
    proc = _run(["strata", "launch", "--status", "--output", "json"], timeout=8)
    text = (proc.stdout or "").strip()
    if not text:
        return False
    first = text.splitlines()[0]
    try:
        payload = json.loads(first)
    except ValueError:
        return "starting" in text.lower()
    rows = payload.get("running") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return False
    return any(isinstance(row, dict) and row.get("state") == "starting" for row in rows)


def _spawn_strata(config: LLMConfig) -> tuple:
    """Launch Strata without waiting, so load progress can be polled."""
    from clis.agent.runtime_ctl import strata_argv

    if shutil.which("strata") is None:
        return None, [], RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
    argv = strata_argv(config, plan=False, restart=False)
    try:
        proc = subprocess.Popen(  # noqa: S603
            argv,
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError as exc:
        return (
            None,
            argv,
            RuntimeResult(
                message=f"Failed to start strata: {exc}",
                argv=argv,
                ok=False,
            ),
        )
    return proc, argv, RuntimeResult(message="starting strata", argv=argv, ok=True)


def iter_runtime_ready(
    config: LLMConfig,
    *,
    start: bool = True,
    timeout: int = LOAD_TIMEOUT_SECONDS,
    cancelled: Optional[Callable[[], bool]] = None,
) -> Generator[str, None, RuntimeResult]:
    """Yield load phrases until the runtime is ready, then return the result."""
    if not is_local_provider(config.provider):
        return RuntimeResult(
            message=f"{config.provider} is not a local runtime.", argv=[], ok=False
        )
    with _LOAD_LOCK:
        started = time.monotonic()
        launched = False
        launcher = None
        argv: List[str] = []
        last_phrase = ""
        while True:
            if cancelled is not None and cancelled():
                return RuntimeResult(
                    message="Cancelled while loading the runtime.", argv=argv, ok=False
                )
            state = probe_runtime_load(config)
            elapsed = time.monotonic() - started
            if state.ready:
                if launched and config.provider == "strata" and argv:
                    _write_owned_marker("strata", argv)
                return RuntimeResult(
                    message=f"{config.provider} is ready.",
                    argv=argv,
                    ok=True,
                )
            if (
                start
                and not launched
                and not state.reachable
                and not (config.provider == "strata" and strata_is_starting())
            ):
                if config.provider == "strata":
                    launcher, argv, spawned = _spawn_strata(config)
                else:
                    spawned = start_runtime(config)
                    argv = list(spawned.argv)
                if not spawned.ok:
                    return spawned
                launched = True
            if start and config.provider == "ollama" and state.reachable and not state.ready:
                start_ollama_warmup(config)
                warmup_error = ollama_warmup_error()
                if warmup_error:
                    return RuntimeResult(
                        message=f"Ollama could not load {config.model.name}: {warmup_error}",
                        argv=argv,
                        ok=False,
                    )
            if (
                launcher is not None
                and launcher.poll() is not None
                and launcher.returncode not in (0, None)
                and not state.reachable
            ):
                return RuntimeResult(
                    message=f"strata launch exited with {launcher.returncode}.",
                    argv=argv,
                    ok=False,
                )
            if elapsed >= timeout:
                return RuntimeResult(
                    message=f"{config.provider} did not become ready within {timeout}s.",
                    argv=argv,
                    ok=False,
                )
            phrase = format_load_status(
                config.provider,
                elapsed,
                state.detail or ("starting" if not state.reachable else "loading model"),
            )
            if phrase != last_phrase:
                yield phrase
                last_phrase = phrase
            time.sleep(LOAD_POLL_SECONDS)


def ensure_runtime_ready(
    config: LLMConfig,
    on_progress: Optional[Callable[[str], None]] = None,
    *,
    start: bool = True,
    timeout: int = LOAD_TIMEOUT_SECONDS,
    cancelled: Optional[Callable[[], bool]] = None,
) -> RuntimeResult:
    """Start the configured runtime if needed and wait until it can answer."""
    walker = iter_runtime_ready(
        config,
        start=start,
        timeout=timeout,
        cancelled=cancelled,
    )
    try:
        while True:
            phrase = next(walker)
            if on_progress is not None:
                on_progress(phrase)
    except StopIteration as stop:
        result = stop.value
        if isinstance(result, RuntimeResult):
            return result
        return RuntimeResult(message="Runtime load finished.", argv=[], ok=True)


_PRELOAD_LOCK = threading.Lock()
_PRELOAD_THREAD: Optional[threading.Thread] = None
_PRELOAD_KEY: Optional[tuple] = None
_PRELOAD_PHRASE = ""
_PRELOAD_RESULT: Optional[RuntimeResult] = None
_PRELOAD_DONE = threading.Event()
_PRELOAD_LISTENERS: List[Callable[[str], None]] = []


def _preload_key(config: LLMConfig) -> tuple:
    return (
        config.provider,
        config.api.base_url or "",
        config.model.name or "",
        config.runtime.model or "",
    )


def reset_runtime_preload() -> None:
    """Drop preload state. Tests call this between cases."""
    global _PRELOAD_THREAD, _PRELOAD_KEY, _PRELOAD_PHRASE, _PRELOAD_RESULT
    with _PRELOAD_LOCK:
        _PRELOAD_THREAD = None
        _PRELOAD_KEY = None
        _PRELOAD_PHRASE = ""
        _PRELOAD_RESULT = None
        _PRELOAD_DONE.clear()
        _PRELOAD_LISTENERS.clear()


def begin_runtime_preload(config: LLMConfig) -> None:
    """Start loading the configured runtime without waiting for the TUI."""
    global _PRELOAD_THREAD, _PRELOAD_KEY, _PRELOAD_PHRASE, _PRELOAD_RESULT
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return
    if not is_local_provider(config.provider):
        return
    key = _preload_key(config)
    with _PRELOAD_LOCK:
        if _PRELOAD_THREAD is not None and _PRELOAD_THREAD.is_alive() and _PRELOAD_KEY == key:
            return
        if (
            _PRELOAD_RESULT is not None
            and _PRELOAD_RESULT.ok
            and _PRELOAD_KEY == key
            and probe_runtime_load(config).ready
        ):
            return
        _PRELOAD_KEY = key
        _PRELOAD_PHRASE = format_load_status(config.provider, 0, "starting")
        _PRELOAD_RESULT = None
        _PRELOAD_DONE.clear()

        def run() -> None:
            global _PRELOAD_PHRASE, _PRELOAD_RESULT

            def progress(text: str) -> None:
                global _PRELOAD_PHRASE
                _PRELOAD_PHRASE = text
                for listener in list(_PRELOAD_LISTENERS):
                    try:
                        listener(text)
                    except Exception:
                        continue

            result = ensure_runtime_ready(config, on_progress=progress)
            if result.ok:
                try:
                    from clis.config.runtime_tokenizer import bind_runtime

                    bind_runtime(config)
                except Exception:
                    pass
                _PRELOAD_PHRASE = ""
            _PRELOAD_RESULT = result
            _PRELOAD_DONE.set()

        _PRELOAD_THREAD = threading.Thread(
            target=run,
            name="clis-runtime-preload",
            daemon=True,
        )
        _PRELOAD_THREAD.start()


def subscribe_runtime_preload(listener: Callable[[str], None]) -> None:
    """Receive later load phrases from the background preload."""
    with _PRELOAD_LOCK:
        if listener not in _PRELOAD_LISTENERS:
            _PRELOAD_LISTENERS.append(listener)
        phrase = _PRELOAD_PHRASE
    if phrase:
        listener(phrase)


def iter_runtime_preload(
    config: LLMConfig,
    cancelled: Optional[Callable[[], bool]] = None,
) -> Generator[str, None, RuntimeResult]:
    """Join the early preload, starting it first when nothing is in flight."""
    begin_runtime_preload(config)
    if os.environ.get("PYTEST_CURRENT_TEST") and _PRELOAD_THREAD is None:
        return RuntimeResult(message="preload skipped", argv=[], ok=True)
    last = ""
    while not _PRELOAD_DONE.wait(0.2):
        if cancelled is not None and cancelled():
            return RuntimeResult(message="Cancelled while loading the runtime.", argv=[], ok=False)
        phrase = _PRELOAD_PHRASE
        if phrase and phrase != last:
            yield phrase
            last = phrase
    result = _PRELOAD_RESULT
    if isinstance(result, RuntimeResult):
        return result
    return RuntimeResult(message="Runtime load finished.", argv=[], ok=True)


def wait_runtime_preload(
    config: LLMConfig,
    on_progress: Optional[Callable[[str], None]] = None,
    cancelled: Optional[Callable[[], bool]] = None,
) -> RuntimeResult:
    """Block until the early preload finishes."""
    if on_progress is not None:
        subscribe_runtime_preload(on_progress)
    walker = iter_runtime_preload(config, cancelled=cancelled)
    try:
        while True:
            phrase = next(walker)
            if on_progress is not None:
                on_progress(phrase)
    except StopIteration as stop:
        result = stop.value
        if isinstance(result, RuntimeResult):
            return result
        return RuntimeResult(message="Runtime load finished.", argv=[], ok=True)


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
            message=(
                f"Finished: {' '.join(argv)}"
                if proc.returncode == 0
                else f"{' '.join(argv)} failed."
            ),
            argv=argv,
            ok=proc.returncode == 0,
        )
    if config.provider == "strata":
        if shutil.which("strata") is None:
            return RuntimeResult(message="strata is not on PATH.", argv=[], ok=False)
        argv = ["strata", "install", "--model", name, "--yes"]
        proc = subprocess.run(argv, check=False) if echo else _run(argv, timeout=3600)
        return RuntimeResult(
            message=(
                f"Finished: {' '.join(argv)}"
                if proc.returncode == 0
                else f"{' '.join(argv)} failed."
            ),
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
        return RuntimeResult(
            message=f"llama.cpp did not finish downloading {name}.", argv=argv, ok=False
        )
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
        lines.append(f"  {item.provider}{mark}: {installed}; {source}; {running}; {version}{model}")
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
