"""Local-model wait visibility, cancel, permissions, and tool reliability."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from clis.agent.context_pack import ArtifactStore, PackReport, prepare_conversation
from clis.agent.local_loop import (
    _preview_change,
    extract_mentions,
    load_project_instructions,
    tool_schema,
)
from clis.agent.permissions import needs_confirmation, plan_blocks
from clis.agent.prefill_progress import (
    format_occupancy,
    format_wait_status,
    live_wait_phase,
    parse_strata_progress,
)
from clis.agent.providers.chat_types import ChatResult
from clis.agent.providers.payloads import format_token_rate
from clis.session.models import Session
from clis.tools.builtin import ExecuteCommandTool, ReadFileTool
from clis.tools.filesystem.edit_file import EditFileTool
from clis.tools.workspace import bind_workspace, clear_workspace
from clis.tui.widgets.prompt_tags import PromptTags


def test_occupancy_and_wait_status_text():
    assert format_occupancy(12698, 262144) == "12.4k / 256k"
    reading = format_wait_status(
        phase="reading",
        packed_tokens=12698,
        window=262144,
        prompt_read=1200,
        prompt_total=8400,
    )
    assert reading.startswith("reading ")
    assert "256k" in reading
    estimated = format_wait_status(
        phase="reading",
        packed_tokens=12698,
        window=262144,
        elapsed_s=8,
    )
    assert "8s" in estimated
    tags = PromptTags()
    tags.update_status(state=reading)
    assert tags._state == reading


def test_turn_announces_wait_phases(tmp_path: Path, monkeypatch):
    session = Session(id="phase1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider([ChatResult(content="ok")])
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    phases = [event.content for event in events if event.type == "status"]
    assert phases[0] == "starting"
    assert "preparing runtime" in phases
    assert "packing" in phases
    assert any(phase == "reading" or str(phase).startswith("reading") for phase in phases)
    assert phases.index("starting") < phases.index("preparing runtime") < phases.index("packing")


def test_strata_progress_parse_and_fallback():
    parsed = parse_strata_progress(
        {"live": {"phase": "reading the prompt", "prompt_read": 12, "prompt_total": 40}}
    )
    assert parsed["prompt_read"] == 12
    assert parsed["prompt_total"] == 40
    assert parse_strata_progress("nope") == {}
    assert parse_strata_progress({"phase": "reading the prompt"})["phase"] == "reading the prompt"
    writing = parse_strata_progress(
        {
            "live": {
                "phase": "writing a tool call: write_file",
                "generated": 1509,
                "tool": "write_file",
            }
        }
    )
    assert writing["generated"] == 1509
    assert writing["tool"] == "write_file"
    assert live_wait_phase(writing) == "tool"
    assert live_wait_phase({"phase": "reading the prompt", "prompt_read": 12}) is None
    assert live_wait_phase({"phase": "answering", "generated": 20}) == "writing"
    assert format_wait_status(phase="tool", tool="write_file") == "tool write_file"
    assert format_wait_status(phase="tool") == "writing"
    assert format_wait_status(phase="starting") == "starting"
    assert format_wait_status(phase="preparing") == "preparing runtime"
    assert format_wait_status(phase="packing") == "packing"
    assert format_wait_status(phase="thinking") == "thinking"
    assert format_wait_status(phase="writing") == "writing"


def test_token_rate_format_is_unchanged():
    timed = ChatResult(
        prompt_tokens=100,
        completion_tokens=20,
        decode_per_second=18.4,
        prefill_per_second=800.0,
    )
    assert format_token_rate(timed) == "18.4 tok/s · 120 tok"
    assert "prefill" not in format_token_rate(timed)


def test_pack_report_notices(tmp_path: Path):
    session = Session(id="pack1")
    session.add_message("user", "keep this")
    for index in range(4):
        session.add_message(
            "tool",
            f"line {index}\n" + ("log row\n" * 400),
            meta={"tool": "grep", "success": True},
        )
    store = ArtifactStore(tmp_path, session.id)
    report = PackReport()
    prepare_conversation(session.messages, 8000, "task", store, summarize=None, report=report)
    notes = report.notices()
    assert notes
    assert any("Shortened" in note or "Compacted" in note or "Rewrote" in note for note in notes)


def test_execute_command_timeout_is_published_and_cancel_kills():
    schema = tool_schema(ExecuteCommandTool())
    published = schema["function"]["parameters"]["properties"]
    assert "timeout" in published
    flag = {"stop": False}

    def cancelled() -> bool:
        return flag["stop"]

    bind_workspace(os.getcwd(), cancelled=cancelled)
    try:
        tool = ExecuteCommandTool()

        def stopper() -> None:
            time.sleep(0.3)
            flag["stop"] = True

        thread = threading.Thread(target=stopper)
        thread.start()
        started = time.monotonic()
        result = tool.execute("sleep 8", timeout=10)
        thread.join()
        elapsed = time.monotonic() - started
        assert not result.success
        assert "cancelled" in (result.error or "").lower()
        assert elapsed < 4
    finally:
        clear_workspace()


def test_edit_file_reports_duplicate_lines_and_aligns_whitespace(tmp_path: Path):
    target = tmp_path / "note.txt"
    target.write_text("alpha\nbeta\nalpha\n", encoding="utf-8")
    tool = EditFileTool()
    duplicate = tool.execute(path=str(target), old_content="alpha", new_content="gamma")
    assert not duplicate.success
    assert "1" in (duplicate.error or "")
    spaced = tmp_path / "space.txt"
    spaced.write_text("hello  \nworld\n", encoding="utf-8")
    aligned = tool.execute(path=str(spaced), old_content="hello\nworld", new_content="hi\nworld")
    assert aligned.success
    assert "Whitespace was aligned" in aligned.output
    assert spaced.read_text(encoding="utf-8").startswith("hi")


def test_read_file_artifact_and_session_cwd(tmp_path: Path):
    session_dir = tmp_path / "session"
    artifacts = session_dir / "artifacts"
    artifacts.mkdir(parents=True)
    artifact_id = "abcd1234ef00"
    (artifacts / f"{artifact_id}.txt").write_text("full tool body", encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "rel.txt").write_text("from session cwd", encoding="utf-8")
    bind_workspace(str(work), artifact_dir=artifacts)
    try:
        reader = ReadFileTool()
        artifact = reader.execute(path=f"artifact:{artifact_id}")
        assert artifact.success
        assert artifact.output == "full tool body"
        relative = reader.execute(path="rel.txt")
        assert relative.success
        assert "from session cwd" in relative.output
        denied = reader.execute(path="artifact:../secret")
        assert not denied.success
    finally:
        clear_workspace()


def test_mentions_instructions_and_plan_gate(tmp_path: Path):
    (tmp_path / "AGENTS.md").write_text("Always run the unit tests.", encoding="utf-8")
    text = load_project_instructions(str(tmp_path))
    assert "Always run the unit tests." in text
    assert extract_mentions("look at @src/app.py please") == ["src/app.py"]
    assert plan_blocks("write_file", "plan")
    assert not plan_blocks("read_file", "plan")
    assert needs_confirmation(
        "edit_file",
        "default",
        auto_approve=False,
        session_allowed=set(),
    )
    assert not needs_confirmation(
        "edit_file",
        "default",
        auto_approve=True,
        session_allowed=set(),
    )


def test_core_schema_includes_timeout_and_todo():
    from clis.tools.todo_write import TodoWriteTool

    command = tool_schema(ExecuteCommandTool())
    todo = tool_schema(TodoWriteTool())
    assert "timeout" in command["function"]["parameters"]["properties"]
    assert "items" in todo["function"]["parameters"]["properties"]


def test_strata_poll_falls_back_when_metrics_fail(monkeypatch):
    from clis.agent.prefill_progress import poll_strata_progress

    def boom(*_args, **_kwargs):
        raise OSError("offline")

    monkeypatch.setattr("clis.agent.prefill_progress.requests.get", boom)
    assert poll_strata_progress("http://127.0.0.1:8080/v1") == {}


def test_compact_command_is_registered():
    from clis.tui.commands import resolve

    assert resolve("compact") is not None
    assert resolve("plan") is not None


def test_prefill_wait_stops_when_cancelled():
    from clis.agent.interrupt import iter_cancellable_lines

    class SlowResponse:
        def __init__(self) -> None:
            self.closed = False

        def iter_lines(self):
            while not self.closed:
                time.sleep(0.05)
            return
            yield b""  # pragma: no cover

        def close(self) -> None:
            self.closed = True

    flag = {"stop": False}

    def stopper() -> None:
        time.sleep(0.3)
        flag["stop"] = True

    thread = threading.Thread(target=stopper)
    thread.start()
    started = time.monotonic()
    lines = list(iter_cancellable_lines(SlowResponse(), stop=lambda: flag["stop"]))
    thread.join()
    assert lines == []
    assert time.monotonic() - started < 2


def test_cancel_kills_the_command_process_group(tmp_path: Path):
    pidfile = tmp_path / "child.pid"
    flag = {"stop": False}

    def cancelled() -> bool:
        return flag["stop"]

    bind_workspace(str(tmp_path), cancelled=cancelled)
    try:
        tool = ExecuteCommandTool()

        def stopper() -> None:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not pidfile.exists():
                time.sleep(0.05)
            flag["stop"] = True

        thread = threading.Thread(target=stopper)
        thread.start()
        result = tool.execute(f"sleep 20 & echo $! > '{pidfile}'; wait", timeout=10)
        thread.join()
        assert not result.success
        child = int(pidfile.read_text(encoding="utf-8").strip())
        gone = False
        for _ in range(20):
            try:
                os.kill(child, 0)
            except OSError:
                gone = True
                break
            time.sleep(0.05)
        assert gone
    finally:
        clear_workspace()


def test_whitespace_align_requires_a_unique_span(tmp_path: Path):
    target = tmp_path / "dup.txt"
    target.write_text("hello  \nworld\nhello  \nworld\n", encoding="utf-8")
    result = EditFileTool().execute(
        path=str(target),
        old_content="hello\nworld",
        new_content="hi\nworld",
    )
    assert not result.success
    assert "whitespace" in (result.error or "").lower()
    assert target.read_text(encoding="utf-8").startswith("hello")


def test_large_file_read_is_capped(tmp_path: Path):
    target = tmp_path / "big.txt"
    target.write_text("\n".join(f"line {index}" for index in range(9000)), encoding="utf-8")
    bind_workspace(str(tmp_path))
    try:
        result = ReadFileTool().execute(path="big.txt")
        assert result.success
        assert "truncated" in result.output
        assert "line 0" in result.output
        assert "line 8999" not in result.output
    finally:
        clear_workspace()


def test_plan_confirmation_phrases():
    from clis.agent.permissions import is_plan_confirmation

    assert is_plan_confirmation("yes")
    assert is_plan_confirmation("确认")
    assert is_plan_confirmation("go ahead and implement")
    assert not is_plan_confirmation("look at the parser")
    assert not is_plan_confirmation("可以看看这个文件")


class _ScriptedProvider:
    """Yield one prepared chat result per model call."""

    def __init__(self, results):
        self.results = list(results)
        self.seen = []

    def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
        from clis.agent.providers.payloads import ChatPiece

        self.seen.append(list(messages))
        if stop and stop():
            return
        if not self.results:
            yield ChatPiece(result=ChatResult(content="done"))
            return
        item = self.results.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            yield from item(messages, stop)
            return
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


def _run_scripted(
    tmp_path: Path, monkeypatch, provider, session, *, auto_approve=True, gate=None, followups=None
):
    from clis.agent.local_loop import LocalToolLoop
    from clis.agent.permissions import PermissionGate
    from clis.config.manager import ConfigManager

    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: true\n  max_attempts: 3\n  delay: 1\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    monkeypatch.setattr("clis.agent.local_loop._task_text", lambda session, query: "task")
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    loop = LocalToolLoop(
        ConfigManager(config_dir=tmp_path),
        _loop_tools(),
        auto_approve=auto_approve,
        permission_gate=gate or PermissionGate(),
        followups=followups,
    )
    return list(
        loop.run(
            session,
            session.messages[-1].content if session.messages else "",
            lambda: False,
            tmp_path / "sessions",
        )
    )


def test_deny_leaves_the_file_unchanged(tmp_path: Path, monkeypatch):
    from clis.agent.permissions import PermissionGate
    from clis.agent.providers.chat_types import ToolCall

    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="deny1", cwd=str(tmp_path))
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
                ]
            ),
            ChatResult(content="left unchanged"),
        ]
    )
    gate = PermissionGate()
    events = []

    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    monkeypatch.setattr("clis.agent.local_loop._task_text", lambda session, query: "task")
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    loop = LocalToolLoop(
        ConfigManager(config_dir=tmp_path),
        _loop_tools(),
        auto_approve=False,
        permission_gate=gate,
    )
    for event in loop.run(session, "rewrite note.txt", lambda: False, tmp_path / "sessions"):
        events.append(event)
        if event.type == "permission":
            gate.decide("deny")
    assert target.read_text(encoding="utf-8") == "before\n"
    assert any(event.type == "permission" for event in events)
    permission = next(event for event in events if event.type == "permission")
    preview = str(permission.meta.get("preview") or "")
    assert "DRY RUN" not in preview
    assert "dry_run=true" not in preview
    assert preview.startswith("+")
    assert any(event.type == "tool_result" and not event.meta.get("success") for event in events)


def test_edit_preview_is_a_short_diff(tmp_path: Path):
    from clis.tools.base import ToolExecutor
    from clis.tools.filesystem.edit_file import EditFileTool
    from clis.tools.workspace import bind_workspace, clear_workspace

    target = tmp_path / "note.txt"
    target.write_text("hello world\n", encoding="utf-8")
    bind_workspace(str(tmp_path))
    try:
        preview = _preview_change(
            ToolExecutor([EditFileTool()]),
            "edit_file",
            {"path": "note.txt", "old_content": "hello", "new_content": "hi"},
        )
    finally:
        clear_workspace()
    assert "DRY RUN" not in preview
    assert "dry_run=true" not in preview
    assert "Warning:" not in preview
    assert preview.splitlines()[0].startswith("+")
    assert "-hello world" in preview or "-hello" in preview
    assert "+hi world" in preview or "+hi" in preview
    assert target.read_text(encoding="utf-8") == "hello world\n"


def test_blacklist_blocks_without_asking(tmp_path: Path, monkeypatch):
    from clis.agent.providers.chat_types import ToolCall

    session = Session(id="block1", cwd=str(tmp_path))
    session.add_message("user", "wipe the disk")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(id="c1", name="execute_command", arguments={"command": "rm -rf /"})
                ]
            ),
            ChatResult(content="blocked"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session, auto_approve=False)
    assert not any(event.type == "permission" for event in events)
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    assert "safety policy" in blocked[0].content


def test_mentions_and_followups_enter_the_turn(tmp_path: Path, monkeypatch):
    import queue

    from clis.agent.providers.chat_types import ToolCall

    (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")
    session = Session(id="mention1", cwd=str(tmp_path))
    session.add_message("user", "look at @note.txt")
    followups = queue.Queue()
    followups.put("also summarize it")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "note.txt"})]
            ),
            ChatResult(content="done"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session, followups=followups)
    first_user = next(message for message in provider.seen[0] if message.role == "user")
    assert "Mentioned files:" in first_user.content
    assert "note.txt" in first_user.content
    assert any(event.type == "text" and event.meta.get("role") == "user" for event in events)
    later_users = [message.content for message in provider.seen[1] if message.role == "user"]
    assert any("also summarize it" in text for text in later_users)


def test_plan_mode_refuses_writes_and_todo_lands_on_session(tmp_path: Path, monkeypatch):
    from clis.agent.providers.chat_types import ToolCall

    target = tmp_path / "plan.txt"
    session = Session(id="plan1", cwd=str(tmp_path), permission_mode="plan")
    session.add_message("user", "draft a plan")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "plan.txt", "content": "nope"},
                    )
                ]
            ),
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="todo_write",
                        arguments={"items": [{"content": "inspect", "status": "pending"}]},
                    )
                ]
            ),
            ChatResult(content="plan ready"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    assert not target.exists()
    assert session.todos and session.todos[0]["content"] == "inspect"
    refused = [event for event in events if event.type == "tool_result"]
    assert refused and not refused[0].meta.get("success")
    system = provider.seen[0][0].content
    assert "Plan mode is on" in system


def test_project_instructions_enter_the_system_prefix(tmp_path: Path, monkeypatch):
    (tmp_path / "AGENTS.md").write_text("Always run the unit tests.", encoding="utf-8")
    session = Session(id="inst1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider([ChatResult(content="ok")])
    _run_scripted(tmp_path, monkeypatch, provider, session)
    assert "Always run the unit tests." in provider.seen[0][0].content


def test_readonly_batch_keeps_call_order(tmp_path: Path, monkeypatch):
    from clis.agent.providers.chat_types import ToolCall

    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("beta\n", encoding="utf-8")
    session = Session(id="par1", cwd=str(tmp_path))
    session.add_message("user", "read both")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"}),
                    ToolCall(id="c2", name="read_file", arguments={"path": "b.txt"}),
                ]
            ),
            ChatResult(content="both read"),
        ]
    )
    _run_scripted(tmp_path, monkeypatch, provider, session)
    tools = [message for message in session.messages if message.role == "tool"]
    assert len(tools) == 2
    assert "alpha" in tools[0].content
    assert "beta" in tools[1].content


def test_step_cap_done_is_not_empty(tmp_path: Path, monkeypatch):
    from clis.agent.providers.chat_types import ToolCall

    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    session = Session(id="cap1", cwd=str(tmp_path))
    session.add_message("user", "keep going")
    monkeypatch.setattr("clis.agent.local_loop.MAX_ITERATIONS", 2)
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})]
            ),
            ChatResult(
                tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "a.txt"})]
            ),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    done = [event for event in events if event.type == "done"]
    assert done and done[-1].content.strip()
    assert done[-1].meta.get("outcome") == "step_cap"
    assert "Turn incomplete: step_cap" in done[-1].content


def test_retry_stops_after_cancel(tmp_path: Path, monkeypatch):
    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: true\n  max_attempts: 3\n  delay: 2\n",
        encoding="utf-8",
    )
    session = Session(id="retry1", cwd=str(tmp_path))
    session.add_message("user", "hello")
    provider = _ScriptedProvider(
        [RuntimeError("Cannot connect to ollama"), ChatResult(content="should not run")]
    )
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    monkeypatch.setattr("clis.agent.local_loop._task_text", lambda session, query: "task")
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: tmp_path)
    flag = {"stop": False}

    def cancelled() -> bool:
        return flag["stop"]

    def stopper() -> None:
        time.sleep(0.2)
        flag["stop"] = True

    thread = threading.Thread(target=stopper)
    thread.start()
    started = time.monotonic()
    loop = LocalToolLoop(ConfigManager(config_dir=tmp_path), _loop_tools())
    try:
        list(loop.run(session, "hello", cancelled, tmp_path / "sessions"))
    except RuntimeError:
        pass
    thread.join()
    assert time.monotonic() - started < 1.5
    assert provider.results  # second scripted reply was never used


def test_ollama_probe_failure_keeps_desired_window():
    from clis.config.models import LLMConfig
    from clis.config.profiles import resolve_actual_window, resolve_desired_window

    config = LLMConfig()
    assert resolve_actual_window(config, None) == resolve_desired_window(config)


def test_tool_call_seal_leaves_reading_status(tmp_path: Path, monkeypatch):
    from clis.agent.providers.chat_types import ToolCall
    from clis.agent.providers.payloads import ChatPiece

    (tmp_path / "note.txt").write_text("hello\n", encoding="utf-8")
    session = Session(id="seal1", cwd=str(tmp_path))
    session.add_message("user", "read note.txt")

    class _SealProvider(_ScriptedProvider):
        def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
            self.seen.append(list(messages))
            if not self.results:
                yield ChatPiece(result=ChatResult(content="done"))
                return
            item = self.results.pop(0)
            yield ChatPiece(seal=True)
            yield ChatPiece(result=item)

    provider = _SealProvider(
        [
            ChatResult(
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "note.txt"})]
            ),
            ChatResult(content="read it"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    phases = [event.meta.get("phase") for event in events if event.type == "status"]
    assert "writing" in phases
    writing_at = next(i for i, event in enumerate(events) if event.meta.get("phase") == "writing")
    tool_at = next(i for i, event in enumerate(events) if event.type == "tool_start")
    assert writing_at < tool_at


def test_replay_restores_thinking_and_command(tmp_path: Path):
    import asyncio

    from clis.config.manager import ConfigManager
    from clis.tui.app import ClisApp
    from clis.tui.widgets.transcript import ToolCard, TranscriptRow

    async def _t():
        app = ClisApp(config_manager=ConfigManager(tmp_path))
        async with app.run_test() as pilot:
            app.session.add_message("user", "run it")
            app.session.add_message(
                "assistant",
                "",
                meta={
                    "reasoning": "need the shell",
                    "tool_calls": [
                        {
                            "id": "c1",
                            "name": "execute_command",
                            "arguments": {"command": "echo hi"},
                        }
                    ],
                },
            )
            app.session.add_message(
                "tool",
                "hi",
                meta={"tool": "execute_command", "tool_call_id": "c1", "success": True},
            )
            app._replay_session()
            await pilot.pause()
            thinking = [
                row for row in app.query(TranscriptRow) if getattr(row, "role", "") == "thinking"
            ]
            cards = list(app.query(ToolCard))
            assert thinking
            assert cards and cards[0].args.get("command") == "echo hi"

    asyncio.run(_t())
