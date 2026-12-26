"""Combined harness behavior: budgets, headless permissions, and JSONL logs."""

from __future__ import annotations

import time
from pathlib import Path

from clis.agent.local_loop import LocalToolLoop
from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.agent.providers.payloads import ChatPiece
from clis.agent.run_log import log_path, read_events, summarize_turn
from clis.config.manager import ConfigManager
from clis.session.models import Session
from tests.test_local_experience import _loop_tools, _ScriptedProvider


def _enable_log(monkeypatch, tmp_path: Path) -> Path:
    log_dir = tmp_path / "run-logs"
    monkeypatch.setenv("CLIS_RUN_LOG", "1")
    monkeypatch.setenv("CLIS_RUN_LOG_DIR", str(log_dir))
    return log_dir


def _prepare(tmp_path: Path, monkeypatch, provider) -> None:
    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: false\n  max_attempts: 1\n  delay: 0\n",
        encoding="utf-8",
    )
    (tmp_path / "safety.yaml").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    monkeypatch.setattr("clis.agent.local_loop._task_text", lambda session, query: "task")
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)


def _run(tmp_path: Path, session: Session, **loop_kwargs):
    loop = LocalToolLoop(
        ConfigManager(config_dir=tmp_path),
        _loop_tools(),
        auto_approve=True,
        **loop_kwargs,
    )
    return list(
        loop.run(
            session,
            session.messages[-1].content if session.messages else "",
            lambda: False,
            tmp_path / "sessions",
        )
    )


class _SlowProvider(_ScriptedProvider):
    def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
        self.seen.append(list(messages))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if stop and stop():
                return
            time.sleep(0.02)
        yield ChatPiece(result=ChatResult(content="late"))


def test_token_budget_outcome_is_recorded_in_jsonl(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="integ-tok", cwd=str(tmp_path))
    session.add_message("user", "read then continue")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                prompt_tokens=70,
                completion_tokens=40,
            ),
            ChatResult(content="should not run", prompt_tokens=10, completion_tokens=4),
        ]
    )
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session, max_total_tokens=100)
    done = [event for event in events if event.type == "done"]
    assert done[-1].meta.get("outcome") == "token_budget"
    logged = read_events(log_path(session.id))
    end = [item for item in logged if item["event"] == "turn_end"][-1]
    assert end["outcome"] == "token_budget"
    assert summarize_turn(logged)["outcome"] == "token_budget"


def test_wall_clock_outcome_is_recorded_in_jsonl(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    session = Session(id="integ-wall", cwd=str(tmp_path))
    session.add_message("user", "take your time")
    provider = _SlowProvider([ChatResult(content="late")])
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session, max_wall_seconds=0.2)
    done = [event for event in events if event.type == "done"]
    assert done[-1].meta.get("outcome") == "wall_clock"
    logged = read_events(log_path(session.id))
    end = [item for item in logged if item["event"] == "turn_end"][-1]
    assert end["outcome"] == "wall_clock"
    assert summarize_turn(logged)["outcome"] == "wall_clock"


def test_headless_permission_denial_is_logged(tmp_path: Path, monkeypatch):
    _enable_log(monkeypatch, tmp_path)
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="integ-deny", cwd=str(tmp_path))
    session.add_message("user", "rewrite note.txt")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "note.txt", "content": "after\n"},
                    )
                ],
                prompt_tokens=12,
                completion_tokens=4,
            ),
            ChatResult(content="left unchanged", prompt_tokens=14, completion_tokens=3),
        ]
    )
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session, headless_permission="readonly")
    assert target.read_text(encoding="utf-8") == "before\n"
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    logged = read_events(log_path(session.id))
    permissions = [item for item in logged if item["event"] == "permission"]
    assert any(item["decision"] == "deny" and item["tool"] == "write_file" for item in permissions)
    tools = [item for item in logged if item["event"] == "tool_call"]
    denied = next(item for item in tools if item["tool"] == "write_file")
    assert denied.get("denied") is True
    assert denied.get("deny_kind") == "deny"
    end = [item for item in logged if item["event"] == "turn_end"][-1]
    assert end["permission_denies"] >= 1
    system = next(message for message in provider.seen[0] if message.role == "system")
    later_system = next(message for message in provider.seen[1] if message.role == "system")
    assert system.content == later_system.content


def test_print_runner_combines_permission_and_budget_flags(tmp_path: Path, monkeypatch):
    from clis.agent.session_agent import AgentEvent
    from clis.tui.print_runner import run_print

    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    (tmp_path / "base.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "safety.yaml").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    seen = {}

    def fake_init(self, *args, **kwargs):
        seen["headless_permission"] = kwargs.get("headless_permission")
        seen["max_wall_seconds"] = kwargs.get("max_wall_seconds")
        seen["max_total_tokens"] = kwargs.get("max_total_tokens")
        seen["mode"] = kwargs.get("mode")
        self.session = kwargs.get("session")
        self.session_manager = kwargs.get("session_manager")

    def fake_run_turn(self, query):
        yield AgentEvent(type="done", content="ok", meta={"outcome": "completed"})

    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.__init__", fake_init)
    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.run_turn", fake_run_turn)
    monkeypatch.setattr(
        "clis.tui.print_runner.click.echo",
        lambda message="", nl=True, err=False: None,
    )
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)

    class _FakeSessions:
        def __init__(self, root: Path):
            self.root = root
            self.saved = []

        def create(self):
            return Session(id="print-integ", cwd=str(self.root))

        def save(self, session):
            self.saved.append(session)

    monkeypatch.setattr("clis.tui.print_runner.SessionManager", lambda: _FakeSessions(tmp_path))
    code = run_print(
        "hello",
        config_manager=manager,
        verbose=False,
        permission="readonly",
        max_wall_seconds=12,
        max_total_tokens=34,
    )
    assert code == 0
    assert seen["headless_permission"] == "readonly"
    assert seen["max_wall_seconds"] == 12
    assert seen["max_total_tokens"] == 34
    assert seen["mode"] == "print"


def test_cli_print_accepts_permission_with_budget_flags(monkeypatch):
    from click.testing import CliRunner

    from clis.cli import main

    seen = {}

    def fake_run_print(
        query,
        verbose=False,
        max_wall_seconds=None,
        max_total_tokens=None,
        permission="full",
    ):
        seen["query"] = query
        seen["max_wall_seconds"] = max_wall_seconds
        seen["max_total_tokens"] = max_total_tokens
        seen["permission"] = permission
        return 0

    monkeypatch.setattr("clis.tui.print_runner.run_print", fake_run_print)
    result = CliRunner().invoke(
        main,
        [
            "-p",
            "hello",
            "--permission",
            "workspace",
            "--max-seconds",
            "9",
            "--max-tokens",
            "80",
        ],
    )
    assert result.exit_code == 0
    assert seen["query"] == "hello"
    assert seen["permission"] == "workspace"
    assert seen["max_wall_seconds"] == 9.0
    assert seen["max_total_tokens"] == 80
