"""Tests for session persistence and slash commands."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clis.agent.session_agent import AgentEvent, SessionAgent
from clis.session.manager import SessionManager
from clis.session.models import Session
from clis.session.store import SessionStore
from clis.tui.commands import list_help, parse_slash, resolve
from clis.tui.terminal import detect_terminal, is_tty, warp_hint_message


def test_session_store_roundtrip(tmp_path: Path):
    store = SessionStore(base_dir=tmp_path)
    session = Session(cwd="/tmp/project", id="abc123def456")
    session.add_message("user", "hello")
    session.add_message("assistant", "hi there")
    store.save(session)

    loaded = store.load("abc123def456")
    assert loaded is not None
    assert loaded.id == "abc123def456"
    assert loaded.cwd == "/tmp/project"
    assert len(loaded.messages) == 2
    assert loaded.messages[0].content == "hello"
    assert loaded.title == "hello"
    assert loaded.leaf_id == loaded.messages[-1].id
    assert [message.content for message in loaded.entries] == ["hello", "hi there"]
    assert loaded.task_state.goal == ""
    rows = store.list_index()
    assert rows[0]["id"] == "abc123def456"
    assert rows[0]["cwd"] == "/tmp/project"
    assert (tmp_path / "index.json").is_file()
    assert store.list_sessions()[0].id == "abc123def456"


def test_flat_session_migrates_to_a_chain(tmp_path: Path):
    path = tmp_path / "flatone.json"
    path.write_text(
        json.dumps(
            {
                "id": "flatone",
                "cwd": "/tmp",
                "messages": [
                    {"role": "user", "content": "hello"},
                    {"role": "assistant", "content": "hi"},
                ],
            }
        ),
        encoding="utf-8",
    )
    loaded = SessionStore(base_dir=tmp_path).load("flatone")
    assert loaded is not None
    assert [message.content for message in loaded.messages] == ["hello", "hi"]
    assert loaded.messages[1].parent_id == loaded.messages[0].id
    assert loaded.leaf_id == loaded.messages[1].id


def test_session_manager_continue_latest(tmp_path: Path):
    store = SessionStore(base_dir=tmp_path)
    manager = SessionManager(store=store)
    first = manager.create(cwd="/a")
    first.add_message("user", "first")
    manager.save(first)

    second = manager.create(cwd="/b")
    second.add_message("user", "second")
    manager.save(second)

    latest = manager.continue_latest()
    assert latest.id == second.id


def test_session_recent_context():
    session = Session()
    session.add_message("user", "list files")
    session.add_message("assistant", "done listing")
    ctx = session.recent_context()
    assert "USER: list files" in ctx
    assert "ASSISTANT: done listing" in ctx


def test_parse_slash_commands():
    assert parse_slash("hello") == ("hello", "")
    assert resolve("hello") is None
    assert parse_slash("/help") == ("help", "")
    assert parse_slash("/resume abc123") == ("resume", "abc123")
    assert parse_slash("/") == ("help", "")
    assert resolve("exit") is not None
    assert resolve("nope") is None
    help_text = list_help()
    assert "/help" in help_text
    assert "/exit" in help_text


def test_session_agent_cancel_flag():
    agent = SessionAgent.__new__(SessionAgent)
    import threading

    agent._cancel = threading.Event()
    assert agent.cancelled is False
    agent.cancel()
    assert agent.cancelled is True
    agent.reset_cancel()
    assert agent.cancelled is False


def test_agent_event_defaults():
    event = AgentEvent(type="done", content="ok")
    assert event.type == "done"
    assert event.meta == {}


def test_terminal_helpers():
    info = detect_terminal()
    assert info.name
    assert isinstance(info.is_warp, bool)
    assert isinstance(is_tty(), bool)
    assert "Warp" in warp_hint_message() or "Mouse" in warp_hint_message()


def test_turn_saves_session_when_caller_stops_at_done(tmp_path: Path, monkeypatch):
    from clis.config.manager import ConfigManager

    config_dir = tmp_path / "cfg"
    config_dir.mkdir()
    (config_dir / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    (config_dir / "base.yaml").write_text("{}\n", encoding="utf-8")
    (config_dir / "safety.yaml").write_text("{}\n", encoding="utf-8")
    store = SessionStore(base_dir=tmp_path / "sessions")
    manager = SessionManager(store)
    session = manager.create(cwd=str(tmp_path))
    agent = SessionAgent(
        session=session,
        config_manager=ConfigManager(config_dir),
        session_manager=manager,
        tools=[],
    )

    def fake_run(self, session, query, cancelled, sessions_dir):
        session.add_message("assistant", "finished")
        yield AgentEvent(type="done", content="finished")

    monkeypatch.setattr("clis.agent.local_loop.LocalToolLoop.run", fake_run)
    turn = agent.run_turn("do it")
    for event in turn:
        if event.type == "done":
            break
    turn.close()
    loaded = manager.load(session.id)
    assert loaded is not None
    assert any(
        message.role == "assistant" and message.content == "finished" for message in loaded.messages
    )


def test_run_migration_stub():
    from click.testing import CliRunner
    from clis.cli_commands.run_cli import run

    runner = CliRunner()
    result = runner.invoke(run, ["show files"])
    assert result.exit_code == 2
    assert (
        "removed" in result.output.lower()
        or "removed" in (result.stderr or "").lower()
        or "clis -p" in result.output
        or "clis -p" in (result.stderr or "")
    )
