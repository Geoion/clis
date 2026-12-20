"""Local runtime install, start, stop, and model catalog."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from clis.agent.providers.factory import build_local_provider
from clis.agent.providers.local_openai import LocalOpenAIProvider
from clis.agent.runtime_ctl import handle_runtime_command, llamacpp_argv
from clis.agent.runtime_manager import (
    ModelRecord,
    format_models,
    format_status,
    install_plan,
    install_runtime,
    list_models,
    pid_path,
    stop_runtime,
)
from clis.config.manager import ConfigManager
from clis.config.models import LLMConfig
from clis.config.profiles import apply_local_profile
from clis.tui.commands import SlashContext, search_slash


def test_llamacpp_writes_config_and_launch_argv(tmp_path: Path):
    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    switched = handle_runtime_command(manager, "runtime", "llamacpp")
    assert switched.ok
    config = manager.load_llm_config()
    assert config.provider == "llamacpp"
    assert config.api.base_url == "http://127.0.0.1:9931/v1"

    config.runtime.model = "user/repo:Q4_K_M"
    config.model.name = "user/repo:Q4_K_M"
    config.runtime.port = 9931
    argv = llamacpp_argv(config)
    assert argv[0] == "llama-server"
    assert argv[argv.index("--hf-repo") + 1] == "user/repo:Q4_K_M"
    assert argv[argv.index("--port") + 1] == "9931"
    assert "--ctx-size" in argv
    assert "--jinja" in argv
    assert argv[argv.index("-ngl") + 1] == "99"
    assert "--reasoning" in argv

    local = tmp_path / "model.gguf"
    local.write_text("gguf", encoding="utf-8")
    config.runtime.model = str(local)
    local_argv = llamacpp_argv(config)
    assert local_argv[local_argv.index("--model") + 1] == str(local)

    provider = build_local_provider(config)
    assert isinstance(provider, LocalOpenAIProvider)
    assert provider.kind == "llamacpp"


def test_ollama_app_upgrade_does_not_brew_install(monkeypatch):
    calls = []

    def fake_which(name):
        if name == "brew":
            return "/opt/homebrew/bin/brew"
        if name == "ollama":
            return "/usr/local/bin/ollama"
        return None

    monkeypatch.setattr("clis.agent.runtime_manager.shutil.which", fake_which)
    monkeypatch.setattr("clis.agent.runtime_manager.ollama_app_present", lambda: True)
    monkeypatch.setattr(
        "clis.agent.runtime_manager.brew_formula_installed",
        lambda formula: False,
    )
    monkeypatch.setattr(
        "clis.agent.runtime_manager.subprocess.run",
        lambda *args, **kwargs: calls.append(args) or subprocess.CompletedProcess(args, 0),
    )

    plan = install_plan("ollama", upgrade=True)
    assert plan.ok is False
    assert plan.argv == []
    assert "Ollama.app" in plan.message
    result = install_runtime("ollama", upgrade=True)
    assert result.ok is False
    assert calls == []

    install = install_plan("ollama", upgrade=False)
    assert install.ok is False
    assert "brew install ollama" not in install.message


def test_stop_ignores_missing_or_mismatched_pid(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("clis.agent.runtime_manager.get_clis_dir", lambda: tmp_path)
    missing = stop_runtime("llamacpp")
    assert missing.ok is False
    assert "No CLIS-owned" in missing.message

    sleeper = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        pid_path("llamacpp").write_text(
            json.dumps(
                {
                    "pid": sleeper.pid,
                    "started": time.time(),
                    "command": "llama-server --port 9931",
                    "binary": "llama-server",
                }
            ),
            encoding="utf-8",
        )
        mismatched = stop_runtime("llamacpp")
        assert mismatched.ok is False
        assert "does not match" in mismatched.message
        assert sleeper.poll() is None
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)


def test_status_and_models_when_commands_are_missing(monkeypatch):
    monkeypatch.setattr("clis.agent.runtime_ctl.shutil.which", lambda name: None)
    monkeypatch.setattr("clis.agent.runtime_manager.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "clis.agent.runtime_ctl.requests.get",
        lambda *args, **kwargs: (_ for _ in ()).throw(__import__("requests").RequestException("down")),
    )
    text = format_status(LLMConfig())
    assert "command not found" in text
    assert "ollama" in text
    assert "llamacpp" in text
    assert "strata" in text
    assert "unsloth" in text

    config = LLMConfig()
    apply_local_profile(config, "ollama")
    records = list_models(config, "ollama")
    assert records == []
    assert format_models(records) == "No models reported."


def test_catalog_keeps_each_runtime_original_ref(monkeypatch):
    monkeypatch.setattr(
        "clis.agent.runtime_manager._ollama_names",
        lambda config: ["qwen4:latest", "hf.co/org/model:Q4"],
    )
    monkeypatch.setattr(
        "clis.agent.runtime_manager._strata_names",
        lambda: ["qwen4-35b-a3b-ultra"],
    )
    monkeypatch.setattr(
        "clis.agent.runtime_manager._llamacpp_cache_names",
        lambda: ["unsloth/bge-small-en-v1.5-GGUF:F16"],
    )
    monkeypatch.setattr(
        "clis.agent.runtime_manager.detect_local_runtimes",
        lambda: [],
    )

    config = LLMConfig()
    apply_local_profile(config, "llamacpp")
    config.runtime.model = "unsloth/bge-small-en-v1.5-GGUF:F16"
    config.model.name = "unsloth/bge-small-en-v1.5-GGUF:F16"
    ollama = list_models(config, "ollama")
    strata = list_models(config, "strata")
    llama = list_models(config, "llamacpp")
    assert [item.ref for item in ollama] == ["qwen4:latest", "hf.co/org/model:Q4"]
    assert [item.ref for item in strata] == ["qwen4-35b-a3b-ultra"]
    assert [item.ref for item in llama] == ["unsloth/bge-small-en-v1.5-GGUF:F16"]
    assert all(isinstance(item, ModelRecord) for item in ollama + strata + llama)
    assert {item.runtime for item in ollama} == {"ollama"}
    assert llama[0].runtime == "llamacpp"


def test_model_list_does_not_scan_huggingface_hub():
    source = Path("src/clis/agent/runtime_manager.py").read_text(encoding="utf-8")
    assert "huggingface/hub" not in source
    assert ".cache/huggingface" not in source
    ctl = Path("src/clis/agent/runtime_ctl.py").read_text(encoding="utf-8")
    assert "huggingface/hub" not in ctl


def test_slash_runtime_lists_llamacpp_and_actions():
    menu = search_slash("/runtime ", SlashContext(provider="ollama"))
    names = [item.name for item in menu.rows]
    assert "llamacpp" in names
    assert "install" in names
    assert "upgrade" in names
    assert "start" in names
    assert "stop" in names
    assert "models" in names
    settings = search_slash("/settings provider ", SlashContext(provider="ollama"))
    assert "install" not in [item.name for item in settings.rows]
    assert "llamacpp" in [item.name for item in settings.rows]


def test_llamacpp_remove_clears_config_reference():
    from clis.agent.runtime_manager import remove_model

    config = LLMConfig()
    apply_local_profile(config, "llamacpp")
    config.runtime.model = "user/repo:Q4_K_M"
    config.model.name = "user/repo:Q4_K_M"
    result = remove_model(config, "user/repo:Q4_K_M")
    assert result.ok
    assert config.runtime.model is None
    assert "cache file" in result.message
