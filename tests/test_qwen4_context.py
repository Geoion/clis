"""Qwen4 laptop context: windows, payloads, compaction, and runtime CLI flags."""

from __future__ import annotations

from pathlib import Path

import pytest

from clis.agent.context_pack import (
    ArtifactStore,
    ensure_user_section,
    microcompact_messages,
    prepare_conversation,
    zero_call_compact,
)
from clis.agent.local_loop import select_tools
from clis.agent.providers.chat_types import ChatMessage
from clis.agent.providers.payloads import (
    ollama_chat_payload,
    openai_chat_payload,
    format_token_rate,
    parse_openai_chat,
)
from clis.agent.runtime_ctl import (
    RuntimePresence,
    detect_local_runtimes,
    format_runtime_scan,
    handle_runtime_command,
    model_names_from_payload,
    preferred_runtime_index,
    strata_argv,
    unsloth_argv,
)
from clis.config.context_budget import compact_threshold
from clis.config.context_size import format_context_size, parse_context_size
from clis.config.manager import ConfigManager
from clis.config.models import LLMConfig
from clis.config.profiles import (
    apply_local_profile,
    apply_thinking_level,
    effective_sampling,
    save_thinking_level,
)
from clis.session.models import Session
from clis.tools.filesystem.file_chunker import FileChunker


def test_context_size_uses_binary_k():
    assert parse_context_size("256k") == 262144
    assert parse_context_size("512K") == 524288
    assert format_context_size(262144) == "256k"
    assert format_context_size(131072) == "128k"
    assert compact_threshold(262144) == 232448


def test_file_block_does_not_scale_with_window():
    assert FileChunker(window_size=262144, reserved_tokens=4000).effective_threshold == 8192
    small = FileChunker(window_size=4000, reserved_tokens=1000)
    assert small.effective_threshold == 3000


def test_sampling_profile_and_payloads():
    config = LLMConfig()
    apply_local_profile(config, "strata")
    sampling = effective_sampling(config)
    assert sampling["temperature"] == 1.0
    assert sampling["top_p"] == 0.95
    assert sampling["top_k"] == 20
    assert sampling["reasoning_effort"] == "high"
    apply_thinking_level(config, "off")
    assert config.model.reasoning_effort == "none"
    assert config.model.temperature == 0.7
    apply_thinking_level(config, "low")
    assert config.model.reasoning_effort == "low"
    assert effective_sampling(config)["reasoning_effort"] == "low"
    assert config.model.temperature == 1.0
    assert config.model.context.desired_window == 262144
    assert config.api.timeout >= 600

    ollama = ollama_chat_payload(
        "qwen4",
        [ChatMessage(role="user", content="hi")],
        num_ctx=262144,
        think=True,
    )
    assert ollama["options"]["num_ctx"] == 262144
    assert ollama["think"] is True
    assert "num_ctx" not in ollama

    openai = openai_chat_payload(
        "qwen4",
        [ChatMessage(role="assistant", content="done", reasoning="checked the file")],
        reasoning_effort="high",
    )
    assert "num_ctx" not in openai
    assert openai["messages"][0]["reasoning_content"] == "checked the file"
    parsed = parse_openai_chat(
        {
            "choices": [
                {
                    "message": {
                        "content": "ok",
                        "reasoning_content": "why",
                        "tool_calls": [
                            {
                                "id": "1",
                                "function": {"name": "read_file", "arguments": '{"path": "a.py"}'},
                            }
                        ],
                    }
                }
            ],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        }
    )
    assert parsed.reasoning == "why"
    assert parsed.prompt_tokens == 12
    timed = parse_openai_chat(
        {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            "timings": {"prompt_per_second": 800.0, "predicted_per_second": 18.4, "predicted_ms": 1087},
        }
    )
    assert timed.decode_per_second == 18.4
    assert timed.prefill_per_second == 800.0
    assert format_token_rate(timed) == "18.4 tok/s · 120 tok"
    assert "prefill" not in format_token_rate(timed)
    assert "+" not in format_token_rate(timed)
    assert parsed.tool_calls[0].name == "read_file"
    assert parsed.tool_calls[0].arguments["path"] == "a.py"


def test_runtime_commands_do_not_restart_without_flag(tmp_path: Path):
    manager = ConfigManager(config_dir=tmp_path)
    switched = handle_runtime_command(manager, "runtime", "strata")
    assert switched.ok
    assert "was not started" in switched.message

    saved = handle_runtime_command(manager, "context", "256k")
    assert saved.ok
    assert "--plan" in saved.message
    assert "--restart" not in saved.message
    assert "256k" in saved.message

    config = manager.load_llm_config()
    assert config.provider == "strata"
    assert config.model.context.desired_window == 262144
    plan = strata_argv(config, plan=True)
    assert plan[:2] == ["strata", "launch"]
    assert "--context" in plan and plan[plan.index("--context") + 1] == "256k"
    assert "--plan" in plan
    assert "--restart" not in plan
    restart = strata_argv(config, restart=True)
    assert restart[-2:] == ["--restart", "--no-tui"]

    config.provider = "unsloth"
    config.runtime.model = "/models/qwen4.gguf"
    config.runtime.extra = ["--cache-type-k", "q8_0", "--spec-type", "draft"]
    argv = unsloth_argv(config)
    assert argv[:4] == ["unsloth", "studio", "run", "--model"]
    assert "--ctx-size" in argv
    assert argv[argv.index("--ctx-size") + 1] == "262144"
    assert argv[argv.index("--cache-type-k") + 1] == "q8_0"
    assert "--restart" not in argv

    with pytest.raises(ValueError):
        handle_runtime_command(manager, "context", "1048576")


def test_thinking_switch_round_trip(tmp_path: Path):
    manager = ConfigManager(config_dir=tmp_path)
    assert save_thinking_level(manager, "off") == "off"
    manager._llm_config = None
    loaded = manager.load_llm_config()
    assert loaded.model.reasoning_effort == "none"
    assert loaded.model.temperature == 0.7
    assert manager.get_config_value("llm.model.reasoning_effort") == "none"
    assert manager.get_config_value("model.hide_thinking") is False
    manager.set_config_value("model.hide_thinking", "true")
    manager._llm_config = None
    assert manager.load_llm_config().model.hide_thinking is True
    assert save_thinking_level(manager, "high") == "high"
    manager._llm_config = None
    assert manager.load_llm_config().model.temperature == 1.0


def test_config_set_writes_typed_values(tmp_path: Path):
    manager = ConfigManager(config_dir=tmp_path)
    manager.set_config_value("llm.model.temperature", "0.7")
    manager.set_config_value("llm.model.top_p", "0.8")
    loaded = manager.load_llm_config()
    assert loaded.model.temperature == 0.7
    assert loaded.model.top_p == 0.8


def test_recent_context_keeps_early_user_text():
    session = Session()
    session.add_message("user", "do not forget the auth constraint")
    session.add_message("assistant", "A" * 50000)
    session.add_message("user", "continue")
    text = session.recent_context()
    assert "do not forget the auth constraint" in text
    assert "continue" in text
    assert "USER: do not forget the auth constraint" in text


def test_microcompact_stubs_old_tools_and_keeps_users(tmp_path: Path):
    session = Session(id="sess1")
    session.add_message("user", "keep this intent")
    for index in range(4):
        session.add_message(
            "tool",
            f"line {index}\n" + ("log row\n" * 400),
            meta={"tool": "grep", "success": True, "path": f"f{index}.py"},
        )
    store = ArtifactStore(tmp_path, session.id)
    compacted = microcompact_messages(session.messages, store)
    assert compacted >= 1
    assert session.messages[0].content == "keep this intent"
    stub = session.messages[1]
    assert stub.meta.get("stub") is True
    assert "artifact=" in stub.content
    assert "[tool grep]" in stub.content
    full = store.read(stub.meta["artifact_id"])
    assert "line 0" in full
    assert len(full) > 1500
    assert session.messages[-1].meta.get("stub") is not True


def test_zero_call_and_summary_keep_user_text(tmp_path: Path):
    session = Session(id="sess2")
    session.add_message("user", "keep the auth constraint")
    for index in range(4):
        session.add_message("tool", "x" * 8000, meta={"tool": "grep"})
    session.add_message("assistant", "noise")
    session.add_message("user", "do the next thing")

    seen = {}

    def summarize(prompt: str) -> str:
        seen["prompt"] = prompt
        return "1. Primary Request and Intent\nsummary only"

    store = ArtifactStore(tmp_path, session.id)
    prepare_conversation(session.messages, 8000, "task: fix auth", store, summarize=summarize)
    joined = "\n".join(message.content for message in session.messages)
    assert "keep the auth constraint" in joined
    assert "keep the auth constraint" in seen["prompt"]
    assert any(
        message.role == "user" and message.content == "do the next thing"
        for message in session.messages
    )
    assert any(store.directory.glob("*.txt"))

    forced = ensure_user_section("no user text here", ["keep the lock"])
    assert "6. All user messages:" in forced
    assert "keep the lock" in forced


def test_zero_call_compact_copies_users_before_the_tail():
    messages = []
    for index in range(8):
        messages.append(ChatMessage(role="user", content=f"constraint {index}"))
        messages.append(ChatMessage(role="assistant", content="ok"))
    compacted = zero_call_compact(messages, "goal: ship the fix")
    summary = next(message.content for message in compacted if "All user messages" in message.content)
    assert "constraint 0" in summary
    assert "goal: ship the fix" in summary
    assert compacted[-2].role == "user"
    assert compacted[-2].content == "constraint 7"


def test_cloud_provider_does_not_enter_the_tool_loop(tmp_path: Path, monkeypatch):
    from clis.agent.session_agent import SessionAgent
    from clis.session.manager import SessionManager
    from clis.session.store import SessionStore

    config_path = tmp_path / "llm.yaml"
    config_path.write_text("provider: deepseek\nmodel:\n  name: deepseek-v4-flash\n", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    calls = {"n": 0}

    def refuse_loop(*_args, **_kwargs):
        calls["n"] += 1
        raise AssertionError("local tool loop must not run")

    monkeypatch.setattr("clis.agent.local_loop.LocalToolLoop.run", refuse_loop)
    agent = SessionAgent(
        config_manager=manager,
        session_manager=SessionManager(store=SessionStore(base_dir=tmp_path / "sessions")),
        tools=[],
    )
    events = list(agent.run_turn("hello"))
    assert calls["n"] == 0
    assert any(event.type == "error" and "ollama" in event.content for event in events)
    assert "deepseek" in config_path.read_text(encoding="utf-8")


def test_runtime_switch_replaces_a_cloud_provider(tmp_path: Path):
    (tmp_path / "llm.yaml").write_text("provider: deepseek\n", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    result = handle_runtime_command(manager, "runtime", "ollama")
    assert result.ok
    assert manager.load_llm_config().provider == "ollama"


def test_runtime_scan_prefers_a_loaded_model():
    names = model_names_from_payload(
        {"model": "strata-qwen", "models": [{"name": "qwen4:latest"}], "data": [{"id": "other"}]}
    )
    assert names[0] == "strata-qwen"
    assert "qwen4:latest" in names
    assert "other" in names

    presences = [
        RuntimePresence("ollama", True, False, "http://127.0.0.1:11434"),
        RuntimePresence("strata", True, True, "http://127.0.0.1:8080/v1", ["qwen4"]),
        RuntimePresence("unsloth", False, False, "http://127.0.0.1:8000/v1"),
    ]
    assert preferred_runtime_index(presences) == 1
    text = format_runtime_scan(presences)
    assert "command found" in text
    assert "command not found" in text
    assert "models: qwen4" in text


def test_detect_local_runtimes_reads_ollama_tags(monkeypatch):
    import requests

    class Response:
        status_code = 200

        def json(self):
            return {"models": [{"name": "qwen4:latest"}]}

    def fake_get(url, timeout=1):
        if url.endswith("/api/tags"):
            return Response()
        raise requests.RequestException("down")

    monkeypatch.setattr("clis.agent.runtime_ctl.requests.get", fake_get)
    monkeypatch.setattr(
        "clis.agent.runtime_ctl.shutil.which",
        lambda name: "/usr/local/bin/ollama" if name == "ollama" else None,
    )
    found = {item.provider: item for item in detect_local_runtimes()}
    assert found["ollama"].installed
    assert found["ollama"].running
    assert found["ollama"].models == ["qwen4:latest"]
    assert found["strata"].installed is False
    assert found["strata"].running is False
    assert found["unsloth"].running is False


def test_select_tools_stays_small():
    class Fake:
        def __init__(self, name: str):
            self.name = name

    names = [
        "read_file",
        "grep",
        "edit_file",
        "write_file",
        "list_files",
        "git_status",
        "git_diff",
        "git_log",
        "git_add",
        "git_commit",
        "search_files",
        "file_tree",
        "get_symbols",
        "docker_ps",
    ]
    chosen = select_tools([Fake(name) for name in names], "show git status and the branch")
    assert len(chosen) <= 8
    assert chosen[0].name == "read_file"
    assert any(tool.name == "git_status" for tool in chosen)
