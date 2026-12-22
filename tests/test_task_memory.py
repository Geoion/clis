"""Session task state, live notes, injection, and memory CLI."""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from clis.agent.context_pack import zero_call_compact
from clis.agent.episodic_memory import EpisodicMemory
from clis.agent.local_loop import _with_notes, load_project_instructions
from clis.agent.providers.chat_types import ChatMessage, ChatResult, ToolCall
from clis.agent.task_memory import (
    complete_session,
    note_todos,
    note_tool,
    note_user_turn,
    persist_session_memory,
    related_session_note,
    render_task_state,
    search_index,
)
from clis.agent.working_memory import WorkingMemory
from clis.session.models import Session, WorkingMemorySnapshot
from clis.session.store import SessionStore


def _isolate(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    monkeypatch.setattr("clis.utils.platform.get_clis_dir", lambda: tmp_path)


class _ScriptedProvider:
    def __init__(self, results):
        self.results = list(results)
        self.seen = []

    def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
        from clis.agent.providers.payloads import ChatPiece

        self.seen.append(list(messages))
        if not self.results:
            yield ChatPiece(result=ChatResult(content="done"))
            return
        item = self.results.pop(0)
        yield ChatPiece(result=item)


def _loop_tools():
    from clis.tools.builtin import ExecuteCommandTool, ListFilesTool, ReadFileTool
    from clis.tools.filesystem.edit_file import EditFileTool
    from clis.tools.filesystem.grep import GrepTool
    from clis.tools.filesystem.write_file import WriteFileTool
    from clis.tools.todo_write import TodoWriteTool

    return [
        ReadFileTool(),
        GrepTool(),
        ListFilesTool(),
        EditFileTool(),
        WriteFileTool(),
        ExecuteCommandTool(),
        TodoWriteTool(),
    ]


def _run_loop(tmp_path: Path, monkeypatch, provider, session, query: str, memory=None):
    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nmodel:\n  context:\n    window_size: 4000\n    desired_window: 4000\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    _isolate(monkeypatch, tmp_path)
    loop = LocalToolLoop(
        ConfigManager(config_dir=tmp_path),
        _loop_tools(),
        memory=memory,
        auto_approve=True,
    )
    return list(loop.run(session, query, lambda: False, tmp_path / "sessions"))


def test_legacy_note_migrates_to_short_state(tmp_path: Path):
    memory = EpisodicMemory("old1", memory_dir=str(tmp_path))
    memory.task_file.write_text(
        "# Task: fix the parser\n\n"
        "## ✅ Task Breakdown\n\n"
        "Steps will be automatically identified and tracked as work progresses.\n",
        encoding="utf-8",
    )
    text = memory.load_or_create("fallback goal")
    assert "Steps will be automatically identified" not in text
    assert "## Goal" in text
    assert "fix the parser" in text
    prompt = memory.inject_to_prompt()
    assert "Session state:" in prompt
    assert "Goal: fix the parser" in prompt


def test_todo_write_keeps_note_and_session_in_sync(tmp_path: Path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    session = Session(id="todo1", cwd=str(tmp_path))
    note_user_turn(session, "ship the parser")
    note_todos(
        session,
        [
            {"content": "read parser", "status": "pending"},
            {"content": "edit parser", "status": "in_progress"},
        ],
    )
    note_todos(
        session,
        [
            {"content": "read parser", "status": "done"},
            {"content": "edit parser", "status": "done"},
        ],
    )
    note = (tmp_path / "task_memory" / "tasks" / "active" / "task_todo1.md").read_text(
        encoding="utf-8"
    )
    assert "- [x] read parser (done)" in note
    assert "- [x] edit parser (done)" in note
    rendered = render_task_state(session)
    assert "Goal: ship the parser" in rendered
    assert "[x] read parser (done)" in rendered
    assert session.todos[0]["status"] == "done"


def test_user_turns_files_and_facts_update_state(tmp_path: Path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    session = Session(id="sync1", cwd=str(tmp_path))
    note_user_turn(session, "fix auth")
    note_user_turn(session, "keep the old cookie name")
    note_user_turn(session, "what file did we write?")
    assert session.task_state.constraints == ["keep the old cookie name"]
    note_tool(session, "read_file", {"path": "auth.py"}, success=True)
    note_tool(session, "edit_file", {"path": "auth.py"}, success=True)
    note_tool(
        session,
        "execute_command",
        {"command": "pytest tests/test_auth.py"},
        success=True,
        output="passed",
    )
    note_tool(
        session,
        "execute_command",
        {"command": "pytest tests/test_auth.py"},
        success=False,
        output="failed",
    )
    assert session.task_state.goal == "fix auth"
    assert session.task_state.constraints == ["keep the old cookie name"]
    assert "auth.py" in session.task_state.files_read
    assert "auth.py" in session.task_state.files_written
    facts = [item["text"] for item in session.task_state.facts]
    assert "File auth.py modified" in facts
    assert any("Command succeeded" in text for text in facts)
    assert not any("failed" in text.lower() and "Command" in text for text in facts)
    assert any(mark["kind"] == "failed_check_not_stored" for mark in session.task_state.marks)


def test_compact_summary_keeps_short_state_and_user_text():
    messages = []
    for index in range(8):
        messages.append(ChatMessage(role="user", content=f"constraint {index}"))
        messages.append(ChatMessage(role="assistant", content="ok"))
    state = (
        "Session state:\n"
        "Goal: ship the fix\n"
        "Constraints:\n"
        "- keep cookies\n"
        "Todos:\n"
        "- [ ] write tests (pending)\n"
    )
    compacted = zero_call_compact(messages, state)
    summary = next(
        message.content for message in compacted if "All user messages" in message.content
    )
    assert "Goal: ship the fix" in summary
    assert "keep cookies" in summary
    assert "write tests" in summary
    assert "constraint 0" in summary
    assert "Steps will be automatically identified" not in summary


def test_python_compact_keeps_short_state(monkeypatch):
    monkeypatch.setattr("clis.native.zero_call_compact", lambda *args, **kwargs: None)
    messages = []
    for index in range(8):
        messages.append(ChatMessage(role="user", content=f"user {index}"))
        messages.append(ChatMessage(role="assistant", content="ok"))
    compacted = zero_call_compact(messages, "Session state:\nGoal: native fallback")
    summary = next(
        message.content for message in compacted if "All user messages" in message.content
    )
    assert "Goal: native fallback" in summary
    assert "user 0" in summary


def test_second_step_does_not_rewrite_first_user_message():
    memory = WorkingMemory()
    memory.add_file_read("a.py")
    session = Session(id="step1")
    session.task_state.goal = "fix a.py"
    session.task_state.inject_state = True
    first = _with_notes(
        [ChatMessage(role="user", content="fix a.py")],
        "fix a.py",
        memory,
        session,
    )
    assert "Session state:" in first[0].content
    continued = [
        ChatMessage(role="user", content=first[0].content),
        ChatMessage(role="assistant", content="reading"),
        ChatMessage(role="tool", content="text", name="read_file"),
    ]
    session.task_state.inject_state = True
    later = _with_notes(continued, "fix a.py", memory, session)
    assert later[0].content == first[0].content


def test_resume_first_step_sees_restored_files_and_todos(tmp_path: Path, monkeypatch):
    session = Session(id="resume1", cwd=str(tmp_path))
    session.add_message("user", "edit parser")
    session.add_message("assistant", "working")
    session.todos = [{"content": "edit parser.py", "status": "pending"}]
    session.task_state.goal = "edit parser"
    session.task_state.files_written = ["parser.py"]
    session.working_memory = WorkingMemorySnapshot(
        files_read=["parser.py"],
        files_written=["parser.py"],
        known_facts=["File parser.py modified"],
    )
    session.add_message("user", "keep going")
    memory = WorkingMemory()
    memory.restore(session.working_memory.model_dump())
    session.task_state.inject_state = True
    provider = _ScriptedProvider([ChatResult(content="continued")])
    _run_loop(tmp_path, monkeypatch, provider, session, "keep going", memory=memory)
    prompt = "\n".join(message.content for message in provider.seen[0] if message.role == "user")
    assert "keep going" in prompt
    assert "parser.py" in prompt
    assert "edit parser.py" in prompt
    assert "Session state:" in prompt


def test_new_session_does_not_inject_other_sessions_by_default(tmp_path: Path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    prior = Session(id="oldwork", cwd=str(tmp_path))
    note_user_turn(prior, "rewrite the billing importer")
    note_tool(prior, "write_file", {"path": "billing.py"}, success=True)
    complete_session(prior)

    fresh = Session(id="newwork", cwd=str(tmp_path))
    fresh.add_message("user", "add a unit test for dates")
    assert related_session_note(fresh, "add a unit test for dates") == ""

    continued = Session(id="cont1", cwd=str(tmp_path))
    continued.add_message("user", "continue the billing importer")
    note = related_session_note(continued, "continue the billing importer")
    assert "oldwork" in note
    assert "billing" in note
    assert len(note) <= 600


def test_project_memory_loads_with_a_hard_cap(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("Always run tests.", encoding="utf-8")
    memory_dir = tmp_path / ".clis"
    memory_dir.mkdir()
    (memory_dir / "MEMORY.md").write_text("M" * 2000, encoding="utf-8")
    text = load_project_instructions(str(tmp_path))
    assert "Always run tests." in text
    assert ".clis/MEMORY.md:" in text
    loaded = text.split(".clis/MEMORY.md:\n", 1)[1]
    assert len(loaded) <= 1200


def test_memory_cli_lists_and_searches_live_notes(tmp_path: Path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    session = Session(id="cli1", cwd=str(tmp_path), title="live parser task")
    note_user_turn(session, "live parser task")
    persist_session_memory(session)

    from clis.cli_commands.memory_cli import memory_cli

    runner = CliRunner()
    listed = runner.invoke(memory_cli, ["list"])
    assert listed.exit_code == 0
    assert "cli1" in listed.output
    searched = runner.invoke(memory_cli, ["search", "parser"])
    assert searched.exit_code == 0
    assert "cli1" in searched.output
    similar = runner.invoke(memory_cli, ["similar", "parser"])
    assert similar.exit_code == 0
    assert "cli1" in similar.output
    hits = search_index("parser", cwd=str(tmp_path))
    assert hits and hits[0]["id"] == "cli1"


def test_cleanup_archives_completed_notes_and_keeps_failed(tmp_path: Path, monkeypatch):
    _isolate(monkeypatch, tmp_path)
    from clis.agent.memory_manager import MemoryManager

    done = Session(id="done1", cwd=str(tmp_path))
    note_user_turn(done, "finished work")
    complete_session(done)
    failed = Session(id="fail1", cwd=str(tmp_path))
    note_user_turn(failed, "broken work")
    persist_session_memory(failed)

    manager = MemoryManager(str(tmp_path / "task_memory"))
    manager.complete_task("fail1", success=False, extract_knowledge=False, failure_reason="boom")
    manager._cleanup_failed_tasks()
    assert manager.get_task_file("fail1") is not None

    completed = tmp_path / "task_memory" / "tasks" / "completed" / "task_done1.md"
    assert completed.is_file()
    manager._scan_live_notes()
    manager.metadata["tasks"]["done1"]["completed_at"] = "2020-01-01T00:00:00"
    manager._save_metadata()
    manager.archive_old_tasks(days=7)
    archived = list((tmp_path / "task_memory" / "tasks" / "archived").glob("*/task_done1.md"))
    assert archived


def test_session_roundtrip_keeps_task_state(tmp_path: Path):
    store = SessionStore(base_dir=tmp_path)
    session = Session(id="persist1", cwd="/repo")
    session.task_state.goal = "keep going"
    session.task_state.files_written = ["a.py"]
    session.working_memory.files_written = ["a.py"]
    session.add_message("user", "keep going")
    store.save(session)
    loaded = store.load("persist1")
    assert loaded is not None
    assert loaded.task_state.goal == "keep going"
    assert loaded.task_state.files_written == ["a.py"]
    assert loaded.working_memory.files_written == ["a.py"]
    (tmp_path / "index.json").write_text("{}", encoding="utf-8")
    assert store.list_sessions()[0].id == "persist1"


def test_marks_do_not_block_a_turn(tmp_path: Path, monkeypatch):
    session = Session(id="mark1", cwd=str(tmp_path))
    session.add_message("user", "say hello")
    provider = _ScriptedProvider([ChatResult(content="hello, done")])
    events = _run_loop(tmp_path, monkeypatch, provider, session, "say hello")
    assert any(event.type == "done" for event in events)
    kinds = {mark["kind"] for mark in session.task_state.marks}
    assert "todos_empty" in kinds
    assert "model_claim_without_tool" in kinds


def test_loop_todo_and_write_update_live_note(tmp_path: Path, monkeypatch):
    target = tmp_path / "note.txt"
    session = Session(id="loop1", cwd=str(tmp_path))
    session.add_message("user", "write note.txt")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="t1",
                        name="todo_write",
                        arguments={
                            "items": [
                                {"content": "write note", "status": "in_progress"},
                            ]
                        },
                    )
                ]
            ),
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="t2",
                        name="write_file",
                        arguments={"path": "note.txt", "content": "hello\n"},
                    )
                ]
            ),
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="t3",
                        name="todo_write",
                        arguments={"items": [{"content": "write note", "status": "done"}]},
                    )
                ]
            ),
            ChatResult(content="wrote the note"),
        ]
    )
    _run_loop(tmp_path, monkeypatch, provider, session, "write note.txt")
    assert target.read_text(encoding="utf-8") == "hello\n"
    assert session.todos[0]["status"] == "done"
    assert "note.txt" in session.task_state.files_written
    note = (tmp_path / "task_memory" / "tasks" / "completed" / "task_loop1.md").read_text(
        encoding="utf-8"
    )
    assert "- [x] write note (done)" in note
    first = provider.seen[0][1].content
    second = provider.seen[1][1].content
    assert first.startswith("write note.txt")
    assert "Session state:" not in first
    assert second.split("\n\n", 1)[0] == "write note.txt" or second.startswith("write note.txt")
    assert second == first or second.startswith("write note.txt")


def test_compact_then_first_step_injects_short_state(tmp_path: Path, monkeypatch):
    session = Session(id="compact1", cwd=str(tmp_path))
    session.add_message("user", "keep the auth constraint")
    session.task_state.goal = "keep the auth constraint"
    session.task_state.constraints = ["do not rename cookies"]
    session.todos = [{"content": "edit auth.py", "status": "pending"}]
    for _ in range(6):
        session.add_message("tool", "x" * 4000, meta={"tool": "grep"})
        session.add_message("assistant", "noise")
    session.add_message("user", "continue the auth fix")
    session.task_state.compacted = True
    provider = _ScriptedProvider([ChatResult(content="continuing")])
    _run_loop(tmp_path, monkeypatch, provider, session, "continue the auth fix")
    prompt = "\n".join(message.content for message in provider.seen[0])
    assert "keep the auth constraint" in prompt
    assert "Session state:" in prompt
    assert "do not rename cookies" in prompt
    assert "edit auth.py" in prompt
    assert "Steps will be automatically identified" not in prompt
    kinds = {mark["kind"] for mark in session.task_state.marks}
    assert "zero_call_compact" in kinds or "full_compact" in kinds
