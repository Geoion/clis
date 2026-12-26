"""Headless ``clis -p`` permission tiers and TUI confirmation."""

from __future__ import annotations

from pathlib import Path

from clis.agent.headless_policy import headless_denial, path_inside_workspace
from clis.agent.permissions import PermissionGate, needs_confirmation
from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.session.models import Session
from clis.tools.builtin import ExecuteCommandTool, ListFilesTool, ReadFileTool
from clis.tools.filesystem.edit_file import EditFileTool
from clis.tools.filesystem.grep import GrepTool
from clis.tools.filesystem.write_file import WriteFileTool
from clis.tools.todo_write import TodoWriteTool


class _ScriptedProvider:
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
        yield ChatPiece(result=item)


def _loop_tools():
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
    tmp_path: Path,
    monkeypatch,
    provider,
    session,
    *,
    auto_approve=True,
    gate=None,
    headless_permission="full",
):
    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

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
    loop = LocalToolLoop(
        ConfigManager(config_dir=tmp_path),
        _loop_tools(),
        auto_approve=auto_approve,
        permission_gate=gate or PermissionGate(),
        headless_permission=headless_permission,
    )
    return list(
        loop.run(
            session,
            session.messages[-1].content if session.messages else "",
            lambda: False,
            tmp_path / "sessions",
        )
    )


def test_path_inside_workspace_follows_symlinks(tmp_path: Path):
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    target = outside / "secret.txt"
    target.write_text("nope\n", encoding="utf-8")
    link = workspace / "escape.txt"
    link.symlink_to(target)
    assert path_inside_workspace("note.txt", str(workspace))
    assert not path_inside_workspace(str(target), str(workspace))
    assert not path_inside_workspace(str(link), str(workspace))
    assert not path_inside_workspace("../outside/secret.txt", str(workspace))


def test_readonly_policy_refuses_writes_and_mutating_commands(tmp_path: Path):
    assert "readonly" in headless_denial(
        "readonly",
        "write_file",
        {"path": "note.txt", "content": "x"},
        str(tmp_path),
    )
    assert headless_denial("readonly", "read_file", {"path": "note.txt"}, str(tmp_path)) == ""
    assert "readonly" in headless_denial(
        "readonly",
        "execute_command",
        {"command": "echo hi > note.txt"},
        str(tmp_path),
    )
    assert (
        headless_denial(
            "readonly",
            "execute_command",
            {"command": "ls"},
            str(tmp_path),
        )
        == ""
    )


def test_workspace_policy_refuses_outside_writes_and_dangerous_commands(tmp_path: Path):
    outside = tmp_path.parent / "outside-write.txt"
    assert (
        headless_denial(
            "workspace",
            "write_file",
            {"path": "inside.txt", "content": "ok"},
            str(tmp_path),
        )
        == ""
    )
    reason = headless_denial(
        "workspace",
        "write_file",
        {"path": str(outside), "content": "nope"},
        str(tmp_path),
    )
    assert "outside the workspace" in reason
    assert "sudo" in headless_denial(
        "workspace",
        "execute_command",
        {"command": "sudo ls"},
        str(tmp_path),
    )
    assert "network" in headless_denial(
        "workspace",
        "execute_command",
        {"command": "curl https://example.com"},
        str(tmp_path),
    )
    redirect = headless_denial(
        "workspace",
        "execute_command",
        {"command": f"echo hi > {outside}"},
        str(tmp_path),
    )
    assert "outside the workspace" in redirect


def test_full_policy_keeps_current_unrestricted_writes(tmp_path: Path):
    outside = tmp_path.parent / "full-outside.txt"
    assert (
        headless_denial(
            "full",
            "write_file",
            {"path": str(outside), "content": "ok"},
            str(tmp_path),
        )
        == ""
    )
    assert (
        headless_denial(
            "full",
            "execute_command",
            {"command": "curl https://example.com"},
            str(tmp_path),
        )
        == ""
    )


def test_readonly_loop_refuses_write_and_returns_reason(tmp_path: Path, monkeypatch):
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="ro1", cwd=str(tmp_path))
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
    events = _run_scripted(
        tmp_path,
        monkeypatch,
        provider,
        session,
        headless_permission="readonly",
    )
    assert target.read_text(encoding="utf-8") == "before\n"
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    assert "readonly" in blocked[0].content
    tool_messages = [message for message in provider.seen[1] if message.role == "tool"]
    assert tool_messages and "readonly" in tool_messages[0].content
    system = next(message for message in provider.seen[0] if message.role == "system")
    later_system = next(message for message in provider.seen[1] if message.role == "system")
    assert system.content == later_system.content
    assert "readonly" not in system.content


def test_workspace_loop_refuses_write_outside_workspace(tmp_path: Path, monkeypatch):
    outside = tmp_path.parent / f"{tmp_path.name}-escape.txt"
    if outside.exists():
        outside.unlink()
    session = Session(id="ws1", cwd=str(tmp_path))
    session.add_message("user", "write outside")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": str(outside), "content": "escaped\n"},
                    )
                ]
            ),
            ChatResult(content="blocked"),
        ]
    )
    events = _run_scripted(
        tmp_path,
        monkeypatch,
        provider,
        session,
        headless_permission="workspace",
    )
    assert not outside.exists()
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    assert "outside the workspace" in blocked[0].content


def test_workspace_loop_allows_write_inside_workspace(tmp_path: Path, monkeypatch):
    target = tmp_path / "inside.txt"
    session = Session(id="ws2", cwd=str(tmp_path))
    session.add_message("user", "write inside")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "inside.txt", "content": "ok\n"},
                    )
                ]
            ),
            ChatResult(content="wrote"),
        ]
    )
    events = _run_scripted(
        tmp_path,
        monkeypatch,
        provider,
        session,
        headless_permission="workspace",
    )
    assert target.read_text(encoding="utf-8") == "ok\n"
    results = [event for event in events if event.type == "tool_result"]
    assert results and results[0].meta.get("success")


def test_default_full_loop_still_writes_without_asking(tmp_path: Path, monkeypatch):
    outside = tmp_path.parent / f"{tmp_path.name}-full.txt"
    session = Session(id="full1", cwd=str(tmp_path))
    session.add_message("user", "write outside")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": str(outside), "content": "kept\n"},
                    )
                ]
            ),
            ChatResult(content="wrote"),
        ]
    )
    try:
        events = _run_scripted(tmp_path, monkeypatch, provider, session)
        assert outside.read_text(encoding="utf-8") == "kept\n"
        assert not any(event.type == "permission" for event in events)
        results = [event for event in events if event.type == "tool_result"]
        assert results and results[0].meta.get("success")
    finally:
        if outside.exists():
            outside.unlink()


def test_tui_confirmation_still_required_without_auto_approve(tmp_path: Path, monkeypatch):
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="tui1", cwd=str(tmp_path))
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
    assert loop.headless_permission == "full"
    assert needs_confirmation(
        "write_file",
        "default",
        auto_approve=False,
        session_allowed=set(),
    )
    for event in loop.run(session, "rewrite note.txt", lambda: False, tmp_path / "sessions"):
        events.append(event)
        if event.type == "permission":
            gate.decide("deny")
    assert target.read_text(encoding="utf-8") == "before\n"
    assert any(event.type == "permission" for event in events)
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    assert "refused" in blocked[0].content.lower()


def test_blacklist_check_failure_denies_the_command(tmp_path: Path, monkeypatch):
    session = Session(id="bl1", cwd=str(tmp_path))
    session.add_message("user", "run a command")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(id="c1", name="execute_command", arguments={"command": "echo hi"})
                ]
            ),
            ChatResult(content="blocked"),
        ]
    )

    def boom(*_args, **_kwargs):
        raise RuntimeError("safety config unreadable")

    monkeypatch.setattr("clis.safety.blacklist.BlacklistChecker.check", boom)
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    blocked = [event for event in events if event.type == "tool_result"]
    assert blocked and not blocked[0].meta.get("success")
    assert "safety check failed" in blocked[0].content


def test_print_runner_defaults_to_full_permission(monkeypatch, tmp_path):
    from clis.agent.session_agent import AgentEvent
    from clis.config.manager import ConfigManager
    from clis.tui.print_runner import run_print

    (tmp_path / "llm.yaml").write_text("provider: ollama\n", encoding="utf-8")
    (tmp_path / "base.yaml").write_text("{}", encoding="utf-8")
    (tmp_path / "safety.yaml").write_text("{}", encoding="utf-8")
    manager = ConfigManager(config_dir=tmp_path)
    seen = {}

    def fake_init(self, *args, **kwargs):
        seen["auto_approve"] = kwargs.get("auto_approve")
        seen["headless_permission"] = kwargs.get("headless_permission", "full")
        self.session = kwargs.get("session")
        self.session_manager = kwargs.get("session_manager")

    def fake_run_turn(self, query):
        yield AgentEvent(type="done", content="ok")

    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.__init__", fake_init)
    monkeypatch.setattr("clis.tui.print_runner.SessionAgent.run_turn", fake_run_turn)
    monkeypatch.setattr(
        "clis.tui.print_runner.click.echo",
        lambda message="", nl=True, err=False: None,
    )
    code = run_print("hello", config_manager=manager, verbose=False)
    assert code == 0
    assert seen["auto_approve"] is True
    assert seen["headless_permission"] == "full"

    code = run_print(
        "hello",
        config_manager=manager,
        verbose=False,
        permission="readonly",
    )
    assert code == 0
    assert seen["headless_permission"] == "readonly"


def test_cli_permission_requires_print_mode():
    from click.testing import CliRunner

    from clis.cli import main

    result = CliRunner().invoke(main, ["--permission", "readonly"])
    assert result.exit_code == 1
    assert "--permission applies only" in (result.output + (result.stderr or ""))
