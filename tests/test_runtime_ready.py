"""Runtime readiness: early launch exit, empty model lists, and log status."""

from __future__ import annotations

import time
from pathlib import Path

from clis.agent.runtime_manager import (
    LoadState,
    ensure_runtime_ready,
    format_runtime_failure,
    probe_runtime_load,
)
from clis.config.models import LLMConfig
from clis.config.profiles import apply_local_profile


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _Proc:
    def __init__(self, code):
        self.returncode = code
        self.pid = 4242

    def poll(self):
        return self.returncode


def _strata_config() -> LLMConfig:
    config = LLMConfig()
    apply_local_profile(config, "strata")
    config.runtime.family = "qwen4-35b-a3b"
    config.runtime.model = "ultra"
    config.runtime.context = "256k"
    config.model.name = "qwen4-35b-a3b-ultra"
    return config


def _isolate_home(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("clis.agent.runtime_manager.get_clis_dir", lambda: tmp_path / ".clis")
    monkeypatch.setattr(
        "clis.agent.runtime_manager.get_logs_dir",
        lambda: tmp_path / ".clis" / "logs",
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr("clis.agent.runtime_manager.LOAD_POLL_SECONDS", 0.01)
    monkeypatch.setattr("clis.agent.runtime_manager.LAUNCH_EXIT_GRACE_SECONDS", 0.05)
    monkeypatch.setattr("clis.agent.runtime_manager.EMPTY_MODEL_STALL_SECONDS", 0.05)
    monkeypatch.setattr("clis.agent.runtime_manager.strata_is_starting", lambda: False)


def test_probe_treats_empty_strata_model_list_as_not_ready(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    config = _strata_config()

    def fake_get(url, headers=None):
        if url.endswith("/health"):
            return _Resp(200, {"status": "ok", "loaded": False})
        if url.endswith("/models"):
            return _Resp(200, {"object": "list", "data": []})
        return None

    monkeypatch.setattr("clis.agent.runtime_manager._http_get", fake_get)
    state = probe_runtime_load(config)
    assert state.reachable is True
    assert state.ready is False
    assert state.models == []
    assert "data=[]" in state.observed
    assert state.health_loaded is False


def test_early_launcher_exit_fails_before_timeout(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    config = _strata_config()
    monkeypatch.setattr(
        "clis.agent.runtime_manager.probe_runtime_load",
        lambda config: LoadState(
            reachable=False,
            ready=False,
            detail="waiting for port",
            observed="connection refused",
        ),
    )
    monkeypatch.setattr(
        "clis.agent.runtime_manager._spawn_strata",
        lambda config: (
            _Proc(1),
            ["strata", "launch", "--no-tui"],
            type("R", (), {"ok": True, "message": "starting", "argv": []})(),
        ),
    )
    started = time.monotonic()
    result = ensure_runtime_ready(config, timeout=5, start=True)
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert elapsed < 2
    assert "exited with 1" in result.message
    assert "connection refused" in result.message
    assert "clis runtime apply --restart" in result.message


def test_empty_model_list_with_dead_engine_fails_with_logs(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    config = _strata_config()
    server_log = (
        tmp_path / ".local" / "state" / "strata" / "runtime" / "launch-ultra-256k.server.log"
    )
    server_log.parent.mkdir(parents=True)
    server_log.write_text(
        "the engine stopped unexpectedly (killed by signal 6 (SIGABRT, Abort trap: 6))\n",
        encoding="utf-8",
    )
    launch_log = tmp_path / ".clis" / "logs" / "runtime" / "strata-launch.log"
    launch_log.parent.mkdir(parents=True)
    launch_log.write_text("strata launch --model ultra --no-tui\n", encoding="utf-8")

    def fake_get(url, headers=None):
        if url.endswith("/health"):
            return _Resp(200, {"status": "ok", "loaded": False})
        if url.endswith("/models"):
            return _Resp(200, {"object": "list", "data": []})
        return None

    monkeypatch.setattr("clis.agent.runtime_manager._http_get", fake_get)
    monkeypatch.setattr("clis.agent.runtime_manager.wake_strata_engine", lambda config: False)
    phrases = []
    started = time.monotonic()
    result = ensure_runtime_ready(config, on_progress=phrases.append, timeout=5, start=True)
    elapsed = time.monotonic() - started
    assert result.ok is False
    assert elapsed < 2
    assert "/v1/models is empty" in result.message
    assert "loaded=false" in result.message
    assert "SIGABRT" in result.message
    assert str(server_log) in result.message
    assert str(launch_log) in result.message
    assert "clis runtime status" in result.message
    assert phrases
    assert any("loading strata" in item for item in phrases)
    assert any("engine stopped" in item or "waiting for model list" in item for item in phrases)


def test_progress_includes_latest_strata_log_line(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    config = _strata_config()
    server_log = (
        tmp_path / ".local" / "state" / "strata" / "runtime" / "launch-ultra-256k.server.log"
    )
    server_log.parent.mkdir(parents=True)
    server_log.write_text(
        "[strata] starting the engine: reading the model's weights ...\n",
        encoding="utf-8",
    )
    calls = {"n": 0}

    def fake_probe(config):
        calls["n"] += 1
        if calls["n"] < 3:
            return LoadState(
                reachable=True,
                ready=False,
                detail="reading weights",
                stage="waiting for model list",
                observed="http://127.0.0.1:8080/health HTTP 200 loaded=false",
                models=[],
                health_loaded=False,
            )
        return LoadState(reachable=True, ready=True)

    monkeypatch.setattr("clis.agent.runtime_manager.probe_runtime_load", fake_probe)
    phrases = []
    result = ensure_runtime_ready(config, on_progress=phrases.append, timeout=5, start=True)
    assert result.ok is True
    assert phrases
    joined = " | ".join(phrases)
    assert "loading strata" in joined
    assert "reading weights" in joined
    assert "s" in joined


def test_timeout_error_includes_log_tail_and_recovery(monkeypatch, tmp_path):
    _isolate_home(monkeypatch, tmp_path)
    config = _strata_config()
    log_path = tmp_path / ".clis" / "logs" / "runtime" / "strata-launch.log"
    log_path.parent.mkdir(parents=True)
    log_path.write_text("still starting the engine\n", encoding="utf-8")
    monkeypatch.setattr(
        "clis.agent.runtime_manager.probe_runtime_load",
        lambda config: LoadState(
            reachable=True,
            ready=False,
            detail="loading model",
            observed="http://127.0.0.1:8080/v1/models HTTP 200 data=[]",
            models=[],
            health_loaded=False,
        ),
    )
    message = format_runtime_failure(
        config,
        reason="strata did not become ready within 1s",
        state=LoadState(
            reachable=True,
            ready=False,
            observed="http://127.0.0.1:8080/v1/models HTTP 200 data=[]",
            models=[],
            health_loaded=False,
        ),
        elapsed=1,
    )
    assert "data=[]" in message
    assert "still starting the engine" in message
    assert str(log_path) in message
    assert "clis doctor" in message
