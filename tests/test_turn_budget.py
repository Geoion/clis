"""Turn wall-clock, token budget, incomplete reports, and print exit codes."""

from __future__ import annotations

import time
from pathlib import Path

from clis.agent.budget import (
    EXIT_INCOMPLETE,
    incomplete_report,
    resolve_turn_budget,
)
from clis.agent.local_loop import LocalToolLoop
from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.agent.providers.payloads import ChatPiece
from clis.config.manager import ConfigManager
from clis.config.models import LLMConfig
from clis.session.models import Session
from tests.test_local_experience import _loop_tools, _ScriptedProvider


def _prepare(tmp_path: Path, monkeypatch, provider, llm_yaml: str = "provider: ollama\n"):
    (tmp_path / "llm.yaml").write_text(llm_yaml, encoding="utf-8")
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


def test_exit_code_three_is_unused_elsewhere():
    from clis.cli_commands.run_cli import run
    from clis.tui.print_runner import run_print

    assert EXIT_INCOMPLETE == 3
    assert EXIT_INCOMPLETE not in (0, 1, 2, 130)
    assert run.name == "run"
    assert run_print.__doc__ is not None
    assert "3" in run_print.__doc__


def test_budget_defaults_stay_off(monkeypatch):
    monkeypatch.delenv("CLIS_MAX_SECONDS", raising=False)
    monkeypatch.delenv("CLIS_MAX_TOKENS", raising=False)
    budget = resolve_turn_budget(LLMConfig())
    assert budget.max_wall_seconds == 0
    assert budget.max_total_tokens == 0
    assert budget.limit_hit() is None


def test_cli_overrides_beat_env_and_config(monkeypatch):
    monkeypatch.setenv("CLIS_MAX_SECONDS", "9")
    monkeypatch.setenv("CLIS_MAX_TOKENS", "90")
    config = LLMConfig()
    config.budget.max_wall_seconds = 3
    config.budget.max_total_tokens = 30
    budget = resolve_turn_budget(config, max_wall_seconds=1.5, max_total_tokens=12)
    assert budget.max_wall_seconds == 1.5
    assert budget.max_total_tokens == 12


def test_normal_completion_keeps_outcome_completed(tmp_path: Path, monkeypatch):
    session = Session(id="ok1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider(
        [ChatResult(content="all done", prompt_tokens=8, completion_tokens=2)]
    )
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session)
    done = [event for event in events if event.type == "done"]
    assert done[-1].meta.get("outcome") == "completed"
    assert done[-1].content == "all done"
    assert session.task_state.status == "active"


def test_open_todos_are_noted_without_changing_outcome(tmp_path: Path, monkeypatch):
    session = Session(id="todo1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    session.todos = [{"id": "1", "content": "write tests", "status": "pending"}]
    provider = _ScriptedProvider([ChatResult(content="stopping here")])
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session)
    done = [event for event in events if event.type == "done"]
    assert done[-1].meta.get("outcome") == "completed"
    assert "Open todos remain: write tests" in done[-1].content


def test_step_cap_reports_incomplete(tmp_path: Path, monkeypatch):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="cap2", cwd=str(tmp_path))
    session.add_message("user", "keep going")
    session.todos = [{"id": "1", "content": "finish edit", "status": "pending"}]
    session.task_state.files_written = ["a.txt"]
    monkeypatch.setattr("clis.agent.local_loop.MAX_ITERATIONS", 2)
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                prompt_tokens=10,
                completion_tokens=4,
            ),
            ChatResult(
                tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "a.txt"})],
                prompt_tokens=12,
                completion_tokens=4,
            ),
        ]
    )
    _prepare(tmp_path, monkeypatch, provider)
    events = _run(tmp_path, session)
    done = [event for event in events if event.type == "done"]
    assert done[-1].meta.get("outcome") == "step_cap"
    report = done[-1].content
    assert "Turn incomplete: step_cap" in report
    assert "Steps: 2" in report
    assert "Files written: a.txt" in report
    assert "Unfinished todos: finish edit" in report
    assert session.task_state.status != "completed"


def test_token_budget_stops_before_the_next_model_call(tmp_path: Path, monkeypatch):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="tok1", cwd=str(tmp_path))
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
    assert "Turn incomplete: token_budget" in done[-1].content
    assert "Tokens: 110" in done[-1].content
    assert len(provider.seen) == 1
    assert provider.results  # second reply was never consumed


class _SlowProvider(_ScriptedProvider):
    def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
        self.seen.append(list(messages))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if stop and stop():
                return
            time.sleep(0.02)
        yield ChatPiece(result=ChatResult(content="late"))


def test_wall_clock_stops_without_calling_again(tmp_path: Path, monkeypatch):
    session = Session(id="wall1", cwd=str(tmp_path))
    session.add_message("user", "take your time")
    provider = _SlowProvider([ChatResult(content="late")])
    _prepare(tmp_path, monkeypatch, provider)
    started = time.monotonic()
    events = _run(tmp_path, session, max_wall_seconds=0.2)
    elapsed = time.monotonic() - started
    done = [event for event in events if event.type == "done"]
    cancelled = [event for event in events if event.type == "cancelled"]
    assert not cancelled
    assert done[-1].meta.get("outcome") == "wall_clock"
    assert "Turn incomplete: wall_clock" in done[-1].content
    assert elapsed < 1.5
    assert session.task_state.status != "completed"


def test_budget_reminder_is_appended_at_the_tail(tmp_path: Path, monkeypatch):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="near1", cwd=str(tmp_path))
    session.add_message("user", "read the file")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                prompt_tokens=90,
                completion_tokens=5,
            ),
            ChatResult(content="read it", prompt_tokens=20, completion_tokens=4),
        ]
    )
    _prepare(tmp_path, monkeypatch, provider)
    _run(tmp_path, session, max_total_tokens=100)
    assert len(provider.seen) == 2
    first = provider.seen[0]
    second = provider.seen[1]
    assert [message.role for message in second[: len(first)]] == [message.role for message in first]
    assert second[0].content == first[0].content
    assert second[1].content == first[1].content
    tail = second[-1]
    assert tail.role == "user"
    assert "Turn budget is nearly used" in tail.content
    system = first[0].content
    assert "Turn budget is nearly used" not in system


def test_print_runner_incomplete_exit_and_active_note(tmp_path: Path, monkeypatch):
    from clis.agent.session_agent import AgentEvent
    from clis.tui.print_runner import run_print

    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    (tmp_path / "base.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "safety.yaml").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    seen = []
    completed = {"called": False}

    monkeypatch.setattr(
        "clis.tui.print_runner.click.echo",
        lambda message="", nl=True, err=False: seen.append((message, err)),
    )
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    monkeypatch.setattr("clis.tui.print_runner.SessionManager", lambda: _FakeSessions(tmp_path))

    def fake_complete(session):
        completed["called"] = True
        session.task_state.status = "completed"

    monkeypatch.setattr("clis.agent.task_memory.complete_session", fake_complete)

    def fake_run_turn(self, query):
        yield AgentEvent(
            type="done",
            content="Turn incomplete: step_cap\nSteps: 32",
            meta={"outcome": "step_cap"},
        )

    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.run_turn", fake_run_turn)
    code = run_print("hello", config_manager=manager, verbose=False)
    assert code == 3
    assert completed["called"] is False
    assert ("Turn incomplete: step_cap\nSteps: 32", True) in seen
    assert ("Turn incomplete: step_cap\nSteps: 32", False) in seen


def test_print_runner_completed_still_exits_zero(tmp_path: Path, monkeypatch):
    from clis.agent.session_agent import AgentEvent
    from clis.tui.print_runner import run_print

    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    (tmp_path / "base.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "safety.yaml").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    completed = {"called": False}

    monkeypatch.setattr("clis.tui.print_runner.click.echo", lambda *args, **kwargs: None)
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    monkeypatch.setattr("clis.tui.print_runner.SessionManager", lambda: _FakeSessions(tmp_path))

    def fake_complete(session):
        completed["called"] = True

    monkeypatch.setattr("clis.agent.task_memory.complete_session", fake_complete)

    def fake_run_turn(self, query):
        yield AgentEvent(type="done", content="ok", meta={"outcome": "completed"})

    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.run_turn", fake_run_turn)
    code = run_print("hello", config_manager=manager, verbose=False)
    assert code == 0
    assert completed["called"] is True


class _FakeSessions:
    def __init__(self, root: Path):
        self.root = root
        self.saved = []

    def create(self):
        session = Session(id="print1", cwd=str(self.root))
        return session

    def save(self, session):
        self.saved.append(session)


def test_incomplete_report_lists_harness_fields():
    session = Session(id="rep1")
    session.task_state.files_written = ["src/app.py"]
    session.todos = [{"content": "add tests", "status": "pending"}]
    session.add_message(
        "tool",
        "boom",
        meta={"tool": "execute_command", "success": False},
    )
    from clis.agent.budget import TurnBudget

    budget = TurnBudget()
    budget.steps = 4
    budget.prompt_tokens = 11
    budget.completion_tokens = 3
    text = incomplete_report("wall_clock", session, budget)
    assert "Turn incomplete: wall_clock" in text
    assert "Files written: src/app.py" in text
    assert "Unfinished todos: add tests" in text
    assert "Last failed tool: execute_command" in text
