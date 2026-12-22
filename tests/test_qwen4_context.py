"""Qwen4 laptop context: windows, payloads, compaction, and runtime CLI flags."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clis.agent.context_pack import (
    ArtifactStore,
    ensure_user_section,
    keep_latest_reasoning,
    microcompact_messages,
    prepare_conversation,
    zero_call_compact,
)
from clis.agent.episodic_memory import EpisodicMemory
from clis.agent.local_loop import (
    MAX_ITERATIONS,
    TurnCallCache,
    TurnSteer,
    _attach_skill_note,
    _cutoff_steer,
    _memory_note,
    _system_prompt,
    _with_notes,
    select_tools,
    tool_schema,
)
from clis.agent.providers.chat_types import ChatMessage, ChatResult, ToolCall
from clis.agent.providers.local_openai import _sse_data
from clis.agent.providers.payloads import (
    StreamAssembler,
    decode_utf8_line,
    format_token_rate,
    ollama_chat_payload,
    apply_strata_prefix,
    openai_chat_payload,
    parse_ollama_chat,
    parse_openai_chat,
)
from clis.agent.runtime_ctl import (
    RuntimePresence,
    detect_local_runtimes,
    format_runtime_scan,
    handle_runtime_command,
    model_names_from_payload,
    preferred_runtime_index,
    align_strata_launch,
    strata_argv,
    strata_names,
    unsloth_argv,
)
from clis.agent.working_memory import WorkingMemory
from clis.config.context_budget import compact_threshold
from clis.config.context_size import format_context_size, parse_context_size
from clis.config.manager import ConfigManager
from clis.config.models import LLMConfig
from clis.config.profiles import (
    apply_local_profile,
    apply_thinking_level,
    effective_sampling,
    ollama_think_value,
    save_thinking_level,
    step_max_tokens,
    step_reasoning_effort,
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

    leveled = ollama_chat_payload(
        "qwen4",
        [ChatMessage(role="user", content="hi")],
        think="low",
        presence_penalty=1.5,
    )
    assert leveled["think"] == "low"
    assert leveled["options"]["presence_penalty"] == 1.5
    quiet = ollama_chat_payload(
        "qwen4",
        [ChatMessage(role="user", content="hi")],
        think=False,
        presence_penalty=0.0,
    )
    assert quiet["think"] is False
    assert quiet["options"]["presence_penalty"] == 0.0
    assert quiet["options"]["min_p"] == 0.0
    assert "repeat_penalty" not in quiet["options"]
    assert openai_chat_payload("qwen4", [ChatMessage(role="user", content="hi")])["min_p"] == 0.0
    assert ollama_think_value("none") is False
    assert ollama_think_value("high") == "high"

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


def test_stream_chunks_join_text_and_tool_calls():
    ollama = StreamAssembler()
    ollama.add_ollama({"message": {"thinking": "look "}, "done": False})
    ollama.add_ollama({"message": {"thinking": "here"}, "done": False})
    ollama.add_ollama({"message": {"content": "ok"}, "done": False})
    ollama.add_ollama(
        {
            "message": {
                "tool_calls": [
                    {"function": {"name": "read_file", "arguments": {"path": "a.py"}}}
                ]
            },
            "done": True,
            "prompt_eval_count": 10,
            "eval_count": 4,
            "eval_duration": 2_000_000_000,
        }
    )
    ollama_result = ollama.finish_ollama()
    assert ollama_result.reasoning == "look here"
    assert ollama_result.content == "ok"
    assert ollama_result.tool_calls[0].name == "read_file"
    assert ollama_result.tool_calls[0].arguments["path"] == "a.py"
    assert ollama_result.prompt_tokens == 10
    assert ollama_result.decode_per_second == 2.0

    openai = StreamAssembler()
    openai.add_openai({"choices": [{"delta": {"reasoning_content": "why"}}]})
    openai.add_openai({"choices": [{"delta": {"content": "hi"}}]})
    openai.add_openai(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "1",
                                "function": {"name": "grep", "arguments": ""},
                            }
                        ]
                    }
                }
            ]
        }
    )
    openai.add_openai(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '{"pattern":'}}
                        ]
                    }
                }
            ]
        }
    )
    openai.add_openai(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {"index": 0, "function": {"arguments": '"x"}'}}
                        ]
                    }
                }
            ]
        }
    )
    openai.add_openai({"usage": {"prompt_tokens": 3, "completion_tokens": 2}})
    openai_result = openai.finish_openai()
    assert openai_result.reasoning == "why"
    assert openai_result.content == "hi"
    assert openai_result.tool_calls[0].arguments["pattern"] == "x"
    assert openai_result.prompt_tokens == 3
    assert _sse_data('data: {"a": 1}') == '{"a": 1}'
    assert _sse_data("data: [DONE]") == "[DONE]"
    assert _sse_data(": keep-alive") is None


def test_stream_lines_keep_chinese_utf8():
    """Streaming must decode UTF-8 bytes, not ISO-8859-1."""
    chinese = "我可以在这个工作区里帮你"
    raw = json.dumps({"message": {"content": chinese}}, ensure_ascii=False).encode("utf-8")
    decoded = decode_utf8_line(raw)
    assert json.loads(decoded)["message"]["content"] == chinese
    # The bug: UTF-8 read as Latin-1 looks like mojibake, not Chinese.
    assert raw.decode("latin-1") != decoded
    assert "我" not in raw.decode("latin-1")
    sse = _sse_data(b'data: {"a": "\xe4\xbd\xa0"}')
    assert sse == '{"a": "你"}'


def test_qwen4_prefix_budget_and_cutoff():
    prompt = _system_prompt()
    assert "Files read" not in prompt
    assert "inspect and edit" in prompt.lower() or "Inspect" in prompt
    memory = WorkingMemory()
    assert _memory_note(memory) == ""
    memory.add_file_read("a.py")
    note = _memory_note(memory)
    messages = [ChatMessage(role="user", content="fix a.py")]
    _attach_skill_note(messages, "fix a.py", note)
    _attach_skill_note(messages, "fix a.py", note)
    assert messages[0].content.count("Files read: a.py") == 1
    assert "Files read" not in prompt

    assert step_max_tokens("high", 0) == 16384
    assert step_max_tokens("medium", 0) == 16384
    assert step_max_tokens("high", 1) == 8192
    assert step_max_tokens("none", 0) == 8192

    length = parse_ollama_chat(
        {
            "done_reason": "length",
            "message": {
                "tool_calls": [{"function": {"name": "edit_file", "arguments": {"path": "a.py"}}}]
            },
        }
    )
    assert length.truncated
    assert _cutoff_steer(length) is not None
    raw = ChatResult(
        tool_calls=[ToolCall(id="1", name="edit_file", arguments={"_raw": "{\"path\":"})]
    )
    assert _cutoff_steer(raw) is not None
    assert _cutoff_steer(ChatResult(content="done")) is None

    streamed = StreamAssembler()
    streamed.add_openai({"choices": [{"delta": {"content": "x"}, "finish_reason": "length"}]})
    assert streamed.finish_openai().truncated


def test_turn_steer_reminds_after_failure_and_blocks_repeats():
    steer = TurnSteer()
    call = [("read_file", {"path": "a.py"})]
    assert steer.before_batch(call) is None
    steer.after_batch(call, failed=False)
    assert steer.before_batch(call) is None
    steer.after_batch(call, failed=False)
    blocked = steer.before_batch(call)
    assert blocked is not None
    assert "repeated" in blocked[0].lower()
    assert steer.stop_steer() is None
    assert steer.settle(0) is None
    assert steer.settle(MAX_ITERATIONS - 2) is not None
    assert MAX_ITERATIONS > 12

    failed = TurnSteer()
    failed.after_batch([("edit_file", {"path": "a.py"})], failed=True)
    first = failed.stop_steer()
    second = failed.stop_steer()
    assert first is not None and "failed" in first[0].lower()
    assert second is None
    failed.after_batch([("edit_file", {"path": "a.py"})], failed=True)
    assert failed.stop_steer() is not None
    assert failed.stop_steer() is None


def test_thinking_streams_through_snapshots_tags_and_tool_calls():
    snapshots = StreamAssembler()
    first = snapshots.add_ollama({"message": {"thinking": "look "}, "done": False})
    second = snapshots.add_ollama({"message": {"thinking": "look here"}, "done": False})
    assert first.reasoning == "look "
    assert second.reasoning == "here"
    assert snapshots.finish_ollama().reasoning == "look here"

    repeated = StreamAssembler()
    assert repeated.add_ollama({"message": {"thinking": "a"}, "done": False}).reasoning == "a"
    assert repeated.add_ollama({"message": {"thinking": "a"}, "done": False}).reasoning == "a"
    assert repeated.finish_ollama().reasoning == "aa"

    tags = StreamAssembler()
    assert tags.add_openai({"choices": [{"delta": {"content": "<thi"}}]}).reasoning == ""
    opened = tags.add_openai({"choices": [{"delta": {"content": "nk>\nplan</thi"}}]})
    closed = tags.add_openai({"choices": [{"delta": {"content": "nk>\nGo"}}]})
    assert opened.reasoning == "\nplan"
    assert closed.content == "\nGo"
    assert tags.finish_openai().reasoning == "\nplan"
    assert tags.finish_openai().content == "\nGo"

    called = StreamAssembler()
    piece = called.add_openai(
        {
            "choices": [
                {
                    "delta": {
                        "content": "<think>use grep</think>",
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "1",
                                "function": {"name": "grep", "arguments": '{"pattern":"x"}'},
                            }
                        ],
                    }
                }
            ]
        }
    )
    assert piece.seal
    assert piece.reasoning == "use grep"
    assert piece.content == ""
    assert "pattern" not in piece.reasoning
    result = called.finish_openai()
    assert result.content == ""
    assert result.reasoning == "use grep"
    assert result.tool_calls[0].arguments["pattern"] == "x"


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


def test_strata_launch_uses_family_and_size_not_the_served_id(tmp_path: Path):
    assert strata_names("qwen4-35b-a3b-ultra") == (
        "qwen4-35b-a3b",
        "ultra",
        "qwen4-35b-a3b-ultra",
    )
    assert strata_names("ultra") == ("qwen4-35b-a3b", "ultra", "qwen4-35b-a3b-ultra")
    assert strata_names("SQ-96") == (None, "SQ-96", "SQ-96")

    config = LLMConfig()
    apply_local_profile(config, "strata")
    config.model.name = "qwen4-35b-a3b-ultra"
    config.runtime.model = "qwen4-35b-a3b-ultra"
    config.runtime.family = None
    config.runtime.context = "256k"
    config.runtime.ctx_size = 524288
    plan = strata_argv(config, plan=True)
    assert plan[plan.index("--family") + 1] == "qwen4-35b-a3b"
    assert plan[plan.index("--model") + 1] == "ultra"
    assert plan[plan.index("--context") + 1] == "256k"
    align_strata_launch(config)
    assert config.model.name == "qwen4-35b-a3b-ultra"
    assert config.runtime.model == "ultra"
    assert config.runtime.family == "qwen4-35b-a3b"

    manager = ConfigManager(config_dir=tmp_path)
    handle_runtime_command(manager, "runtime", "strata")
    picked = handle_runtime_command(manager, "model", "qwen4-35b-a3b-ultra")
    assert picked.ok
    saved = manager.load_llm_config()
    assert saved.runtime.model == "ultra"
    assert saved.runtime.family == "qwen4-35b-a3b"
    assert saved.model.name == "qwen4-35b-a3b-ultra"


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


def test_head_tail_keeps_errors_inside_the_cap():
    from clis.session.transcript import head_tail

    lines = [f"line {index}" for index in range(80)]
    lines[50] = "Error: boom"
    text = "\n".join(lines) + "\n" + ("z" * 3000)
    out = head_tail(text, max_chars=800)
    assert "Error: boom" in out
    assert "line 0" in out
    assert len(out) <= 802


def test_recent_context_keeps_early_user_text():
    session = Session()
    session.add_message("user", "do not forget the auth constraint")
    session.add_message("assistant", "A" * 50000)
    session.add_message("user", "continue")
    text = session.recent_context()
    assert "do not forget the auth constraint" in text
    assert "continue" in text
    assert "USER: do not forget the auth constraint" in text


def test_native_pack_accepts_dict_payloads():
    from clis.native import local_stage, native_available, plan_microcompact

    if not native_available():
        pytest.skip("native module required")
    payload = [
        {
            "role": "tool",
            "content": "row\n" * 800,
            "name": "grep",
            "stub": False,
            "path": "a.py",
            "success": True,
        }
    ]
    planned = plan_microcompact(payload, 100, 3, 50)
    assert planned is not None
    assert planned[0]["tool_name"] == "grep"
    stage = local_stage(payload, "keep the task", 6, 100, 3, 50)
    assert stage is not None
    assert stage["actions"]
    assert stage["sequence"]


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
        "execute_command",
        "todo_write",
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
    tools = [Fake(name) for name in names]
    core = [
        "read_file",
        "grep",
        "edit_file",
        "write_file",
        "list_files",
        "execute_command",
        "todo_write",
    ]
    for query in ("show git status and the branch", "fix the bug in foo.py", "grep the repo"):
        chosen = select_tools(tools, query)
        assert [tool.name for tool in chosen] == core


def test_core_tool_schemas_omit_duplicate_fields():
    from clis.tools.builtin import ExecuteCommandTool, ListFilesTool, ReadFileTool
    from clis.tools.filesystem.edit_file import EditFileTool
    from clis.tools.filesystem.grep import GrepTool
    from clis.tools.filesystem.write_file import WriteFileTool

    tools = [
        ReadFileTool(),
        GrepTool(),
        EditFileTool(),
        WriteFileTool(),
        ListFilesTool(),
        ExecuteCommandTool(),
    ]
    schemas = [tool_schema(tool) for tool in tools]
    blob = json.dumps(schemas)
    for schema in schemas:
        params = json.dumps(schema["function"]["parameters"])
        assert "description" not in params
    assert "dry_run" not in blob
    assert "context_lines" not in blob
    assert len(blob) < 2600


def test_git_and_docker_skills_attach_without_tools():
    from clis.skills import builtin_skills_dir, note_for_query
    from clis.skills.parser import SkillParser
    from clis.skills.validator import SkillValidator
    from clis.tools.registry import get_all_tools

    git = note_for_query("show git status and the branch")
    assert "execute_command" in git
    assert "git status --short" in git
    assert "git_*" in git
    docker = note_for_query("list docker containers")
    assert "docker ps -a" in docker
    assert note_for_query("fix the parser") == ""

    both = note_for_query("commit the image build in the dockerfile")
    assert "git status --short" in both
    assert "docker ps -a" in both

    parser = SkillParser()
    validator = SkillValidator()
    for stem in ("git", "docker"):
        skill = parser.parse_file(builtin_skills_dir() / f"{stem}.md")
        ok, errors = validator.validate(skill)
        assert ok, errors

    names = {tool.name for tool in get_all_tools()}
    assert "git_status" not in names
    assert "git_commit" not in names
    assert "docker_ps" not in names
    assert "docker_logs" not in names

    messages = [ChatMessage(role="user", content="show git status")]
    once = _attach_skill_note(messages, "show git status", git)
    twice = _attach_skill_note(once, "show git status", git)
    assert twice[0].content.count("Built-in skill") == 1


def test_step_reasoning_effort_stays_for_the_whole_turn():
    assert step_reasoning_effort("high", 0) == "high"
    assert step_reasoning_effort("high", 1) == "high"
    assert step_reasoning_effort("medium", 3) == "medium"
    assert step_reasoning_effort("low", 2) == "low"
    assert step_reasoning_effort("none", 0) == "none"
    assert step_reasoning_effort("none", 4) == "none"
    assert step_max_tokens("high", 0) == 16384
    assert step_max_tokens("high", 1) == 8192


def test_strata_prefix_pins_the_first_user_message():
    original = [
        ChatMessage(role="system", content="stay"),
        ChatMessage(role="user", content="现在有多少 app"),
    ]
    outbound, prefix = apply_strata_prefix(original)
    assert original[1].content == "现在有多少 app"
    assert outbound[1].content == "\n现在有多少 app"
    assert prefix == {"message": 1, "chars": 1}
    again, again_prefix = apply_strata_prefix(outbound)
    assert again[1].content == "\n现在有多少 app"
    assert again_prefix == {"message": 1, "chars": 1}
    assert apply_strata_prefix([ChatMessage(role="system", content="only")])[1] is None


def test_memory_note_does_not_rewrite_a_cached_user_message():
    memory = WorkingMemory()
    memory.add_file_read("a.py")
    fresh = [ChatMessage(role="user", content="fix a.py")]
    first = _with_notes(fresh, "fix a.py", memory)
    assert "Files read: a.py" in first[0].content
    continued = [
        ChatMessage(role="user", content="fix a.py"),
        ChatMessage(role="assistant", content="reading"),
        ChatMessage(role="tool", content="text", name="read_file"),
    ]
    later = _with_notes(continued, "fix a.py", memory)
    assert later[0].content == "fix a.py"


def test_keep_latest_reasoning_only():
    older = ChatMessage(role="assistant", content="a", reasoning="old plan")
    newer = ChatMessage(role="assistant", content="b", reasoning="current step")
    messages = [
        ChatMessage(role="user", content="q"),
        older,
        ChatMessage(role="tool", content="file text"),
        newer,
    ]
    keep_latest_reasoning(messages)
    assert older.reasoning == ""
    assert newer.reasoning == "current step"
    assert messages[2].content == "file text"


def test_repeat_readonly_call_runs_again_after_edit():
    memory = WorkingMemory()
    cache = TurnCallCache()
    args = {"path": "a.py"}
    assert cache.repeat_hint("read_file", args, memory) is None
    cache.note("read_file", args, memory, changed=True)
    hint = cache.repeat_hint("read_file", args, memory)
    assert hint is not None
    assert "earlier tool result" in hint
    cache.note("edit_file", {"path": "a.py", "old_content": "x", "new_content": "y"}, memory, changed=True)
    assert cache.repeat_hint("read_file", args, memory) is None


def test_task_memory_matches_native_tool_stop(tmp_path: Path):
    memory = EpisodicMemory("s1", memory_dir=str(tmp_path))
    memory.load_or_create("fix the parser")
    text = memory.inject_to_prompt(include_log=False)
    assert '"type": "done"' not in text
    assert "do not call a tool" in text
    assert "╭" not in text
    assert "Session state:" in text
    assert "Goal: fix the parser" in text
    assert "Steps will be automatically identified" not in text


def test_estimate_messages_falls_back_to_characters():
    from clis.agent.context_pack import estimate_messages
    from clis.config.runtime_tokenizer import reset_runtime_tokenizer

    reset_runtime_tokenizer()
    messages = [
        ChatMessage(role="user", content="abcd" * 4),
        ChatMessage(role="assistant", content="", reasoning="abcdefgh"),
    ]
    # Empty content still counts as one token, matching the old character floor.
    assert estimate_messages(messages) == 4 + 1 + 2


def test_runtime_tokenizer_counts_with_loaded_file(tmp_path: Path):
    from clis.agent.context_pack import estimate_messages
    from clis.config.models import LLMConfig
    from clis.config.runtime_tokenizer import bind_runtime, reset_runtime_tokenizer, runtime_count
    from clis.native import load_tokenizer, native_available

    if not native_available():
        pytest.skip("native module required for tokenizer load")
    tokenizer = tmp_path / "tokenizer.json"
    tokenizer.write_text(
        """
{
  "version": "1.0",
  "truncation": null,
  "padding": null,
  "added_tokens": [],
  "normalizer": null,
  "pre_tokenizer": {"type": "Whitespace"},
  "post_processor": null,
  "decoder": null,
  "model": {
    "type": "WordLevel",
    "vocab": {"[UNK]": 0, "hello": 1, "world": 2, "你好": 3},
    "unk_token": "[UNK]"
  }
}
""".strip()
        + "\n",
        encoding="utf-8",
    )
    reset_runtime_tokenizer()
    assert load_tokenizer(str(tokenizer))
    from clis.config import runtime_tokenizer as rt

    rt._bound = True
    assert runtime_count("hello world") == 2
    assert runtime_count("你好") == 1
    messages = [ChatMessage(role="user", content="hello world 你好")]
    assert estimate_messages(messages) == 3
    reset_runtime_tokenizer()

    config = LLMConfig()
    config.provider = "strata"
    config.api.base_url = "http://127.0.0.1:9/v1"
    bind_runtime(config)
    fallback = [ChatMessage(role="user", content="abcd" * 4)]
    assert estimate_messages(fallback) == 4
    reset_runtime_tokenizer()

