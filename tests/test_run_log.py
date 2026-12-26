"""JSONL run logs: parseable events, cost totals, retries, and the off switch."""

from __future__ import annotations

import json
from pathlib import Path

from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.agent.run_log import log_path, read_events, summarize_arguments, summarize_turn
from clis.session.models import Session
from tests.test_local_experience import _run_scripted, _ScriptedProvider


def _enable_log(monkeypatch, tmp_path: Path) -> Path:
    log_dir = tmp_path / "run-logs"
    monkeypatch.setenv("CLIS_RUN_LOG", "1")
    monkeypatch.setenv("CLIS_RUN_LOG_DIR", str(log_dir))
    return log_dir


def _events(session_id: str) -> list:
    return read_events(log_path(session_id))


def test_scripted_turn_writes_parseable_start_and_end(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    session = Session(id="runlog1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider(
        [ChatResult(content="ok", prompt_tokens=11, completion_tokens=4)]
    )
    _run_scripted(tmp_path, monkeypatch, provider, session)
    path = log_path(session.id)
    assert path.is_file()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines
    parsed = [json.loads(line) for line in lines]
    events = [item["event"] for item in parsed]
    assert events[0] == "turn_start"
    assert events[-1] == "turn_end"
    assert parsed[0]["query_chars"] == 5
    assert "hello" not in path.read_text(encoding="utf-8")
    end = parsed[-1]
    calls = [item for item in parsed if item["event"] == "model_call"]
    assert calls
    assert end["prompt_tokens"] == sum(item["prompt_tokens"] for item in calls)
    assert end["completion_tokens"] == sum(item["completion_tokens"] for item in calls)
    assert end["outcome"] == "completed"
    stats = summarize_turn(parsed)
    assert stats["prompt_tokens"] == 11
    assert stats["completion_tokens"] == 4
    assert stats["model_retry_rate"] == 0.0


def test_model_retry_is_logged(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: true\n  max_attempts: 3\n  delay: 0\n",
        encoding="utf-8",
    )
    session = Session(id="runlog2", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider(
        [
            RuntimeError("Cannot connect to ollama"),
            ChatResult(content="recovered", prompt_tokens=8, completion_tokens=2),
        ]
    )
    _run_scripted(tmp_path, monkeypatch, provider, session)
    events = _events(session.id)
    retries = [item for item in events if item["event"] == "model_retry"]
    calls = [item for item in events if item["event"] == "model_call"]
    assert retries and retries[0]["attempt"] == 1
    assert "connect" in retries[0]["error"].lower()
    assert calls and calls[0]["attempt"] == 2
    end = [item for item in events if item["event"] == "turn_end"][-1]
    assert end["model_retries"] == 1
    stats = summarize_turn(events)
    assert stats["model_retries"] == 1
    assert stats["model_retry_rate"] == 1.0


def test_tool_command_is_summarized_and_file_body_omitted(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    secret = "super-secret-token-value"
    session = Session(id="runlog3", cwd=str(tmp_path))
    session.add_message("user", "write and run")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "note.txt", "content": secret},
                    )
                ],
                prompt_tokens=20,
                completion_tokens=6,
            ),
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="execute_command",
                        arguments={"command": f"echo {secret}"},
                    )
                ],
                prompt_tokens=22,
                completion_tokens=5,
            ),
            ChatResult(content="done", prompt_tokens=24, completion_tokens=1),
        ]
    )
    _run_scripted(tmp_path, monkeypatch, provider, session)
    blob = log_path(session.id).read_text(encoding="utf-8")
    assert secret not in blob
    events = _events(session.id)
    tools = [item for item in events if item["event"] == "tool_call"]
    write = next(item for item in tools if item["tool"] == "write_file")
    command = next(item for item in tools if item["tool"] == "execute_command")
    assert write["content_chars"] == len(secret)
    assert write["path"] == "note.txt"
    assert "content" not in write
    assert command["command_head"] == "echo"
    assert command["command_chars"] == len(f"echo {secret}")
    assert "command" not in command
    permissions = [item for item in events if item["event"] == "permission"]
    assert any(item["decision"] == "auto" and item["tool"] == "write_file" for item in permissions)


def test_repeat_steer_and_step_cap_outcome(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="runlog4", cwd=str(tmp_path))
    session.add_message("user", "keep going")
    monkeypatch.setattr("clis.agent.local_loop.MAX_ITERATIONS", 4)
    same = ChatResult(
        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
        prompt_tokens=3,
        completion_tokens=1,
    )
    provider = _ScriptedProvider([same, same, same, same])
    _run_scripted(tmp_path, monkeypatch, provider, session)
    events = _events(session.id)
    kinds = [item["kind"] for item in events if item["event"] == "steer"]
    assert "repeat" in kinds
    end = [item for item in events if item["event"] == "turn_end"][-1]
    assert end["outcome"] == "step_cap"
    blocked = [
        item
        for item in events
        if item["event"] == "tool_call" and item.get("blocked")
    ]
    assert blocked


def test_log_switch_off_writes_nothing(tmp_path: Path, monkeypatch):
    log_dir = tmp_path / "run-logs"
    monkeypatch.setenv("CLIS_RUN_LOG", "0")
    monkeypatch.setenv("CLIS_RUN_LOG_DIR", str(log_dir))
    session = Session(id="runlog5", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider([ChatResult(content="ok")])
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    assert any(event.type == "done" for event in events)
    assert not log_dir.exists() or not any(log_dir.glob("*.jsonl"))


def test_write_failure_does_not_stop_the_turn(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    session = Session(id="runlog6", cwd=str(tmp_path))
    session.add_message("user", "hello")

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("clis.agent.run_log._append", boom)
    provider = _ScriptedProvider([ChatResult(content="still works")])
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    done = [event for event in events if event.type == "done"]
    assert done and "still works" in done[-1].content


def test_summarize_arguments_hides_edit_bodies():
    summary = summarize_arguments(
        "edit_file",
        {"path": "app.py", "old_content": "secret-old", "new_content": "secret-new"},
    )
    assert summary["path"] == "app.py"
    assert summary["old_chars"] == len("secret-old")
    assert summary["new_chars"] == len("secret-new")
    assert "old_content" not in summary
    assert "secret-old" not in json.dumps(summary)
