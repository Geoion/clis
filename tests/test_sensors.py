"""Post-edit sensor checks feed new diagnostics back on the same tool result."""

from __future__ import annotations

from pathlib import Path

from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.session.models import Session
from clis.tools.workspace import bind_workspace, clear_workspace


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


def _run_scripted(tmp_path: Path, monkeypatch, provider, session):
    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

    (tmp_path / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: false\n  max_attempts: 1\n  delay: 0\n",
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
        auto_approve=True,
    )
    return list(
        loop.run(
            session,
            session.messages[-1].content if session.messages else "",
            lambda: False,
            tmp_path / "sessions",
        )
    )


def _message_sig(messages):
    signed = []
    for message in messages:
        calls = tuple((call.id, call.name) for call in (message.tool_calls or []))
        signed.append(
            (
                message.role,
                message.content,
                message.name,
                message.tool_call_id,
                message.reasoning,
                calls,
            )
        )
    return signed


def _tool_results(events):
    return [event for event in events if event.type == "tool_result"]


def test_edit_syntax_error_is_appended_to_the_same_tool_result(tmp_path: Path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("def value():\n    return 5\n", encoding="utf-8")
    session = Session(id="sensor-syntax", cwd=str(tmp_path))
    session.add_message("user", "break app.py")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "def value():",
                            "new_content": "def value()",
                        },
                    )
                ]
            ),
            ChatResult(content="saw the syntax error"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    text = results[0].content
    assert "File edited successfully" in text
    assert "[sensor]" in text
    assert "SyntaxError" in text
    assert "line 1" in text
    assert "def value()" in text
    follow = provider.seen[1]
    tool_messages = [message.content for message in follow if message.role == "tool"]
    assert tool_messages
    assert "SyntaxError" in tool_messages[-1]
    assert "line 1" in tool_messages[-1]


def test_valid_edit_does_not_attach_a_sensor_section(tmp_path: Path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("def value():\n    return 5\n", encoding="utf-8")
    session = Session(id="sensor-clean", cwd=str(tmp_path))
    session.add_message("user", "change the return value")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "return 5",
                            "new_content": "return 6",
                        },
                    )
                ]
            ),
            ChatResult(content="updated"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    assert "[sensor]" not in results[0].content
    assert target.read_text(encoding="utf-8") == "def value():\n    return 6\n"


def test_later_step_messages_extend_the_previous_prefix(tmp_path: Path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    session = Session(id="sensor-prefix", cwd=str(tmp_path))
    session.add_message("user", "edit app.py twice")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "value = 1",
                            "new_content": "value =",
                        },
                    )
                ]
            ),
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c2",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "value =",
                            "new_content": "value = 2",
                        },
                    )
                ]
            ),
            ChatResult(content="fixed"),
        ]
    )
    _run_scripted(tmp_path, monkeypatch, provider, session)
    assert len(provider.seen) >= 3
    first = _message_sig(provider.seen[0])
    second = _message_sig(provider.seen[1])
    third = _message_sig(provider.seen[2])
    assert second[: len(first)] == first
    assert third[: len(second)] == second
    assert provider.seen[0][0].content == provider.seen[1][0].content
    assert provider.seen[1][0].content == provider.seen[2][0].content
    tool_after_first = [message.content for message in provider.seen[1] if message.role == "tool"]
    assert any("SyntaxError" in text and "[sensor]" in text for text in tool_after_first)
    tool_after_second = [message.content for message in provider.seen[2] if message.role == "tool"]
    assert "[sensor]" not in tool_after_second[-1]


def test_write_file_reports_new_json_error(tmp_path: Path, monkeypatch):
    session = Session(id="sensor-json", cwd=str(tmp_path))
    session.add_message("user", "write data.json")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "data.json", "content": "{n: 3}\n"},
                    )
                ]
            ),
            ChatResult(content="wrote json"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    text = results[0].content
    assert "Wrote to file" in text
    assert "[sensor]" in text
    assert "JSONDecodeError" in text
    assert "line 1" in text


def test_preexisting_syntax_error_is_not_repeated(tmp_path: Path, monkeypatch):
    target = tmp_path / "broken.py"
    target.write_text("def value()\n    return 5\n", encoding="utf-8")
    session = Session(id="sensor-old", cwd=str(tmp_path))
    session.add_message("user", "change the return value")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "broken.py",
                            "old_content": "return 5",
                            "new_content": "return 6",
                        },
                    )
                ]
            ),
            ChatResult(content="still broken"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    assert "[sensor]" not in results[0].content
    assert "return 6" in target.read_text(encoding="utf-8")


def test_sensor_can_be_disabled(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("CLIS_SENSOR", "0")
    target = tmp_path / "app.py"
    target.write_text("def value():\n    return 5\n", encoding="utf-8")
    session = Session(id="sensor-off", cwd=str(tmp_path))
    session.add_message("user", "break app.py")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "def value():",
                            "new_content": "def value()",
                        },
                    )
                ]
            ),
            ChatResult(content="no sensor"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    assert "[sensor]" not in results[0].content


def test_unchanged_write_does_not_run_sensor(tmp_path: Path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    session = Session(id="sensor-same", cwd=str(tmp_path))
    session.add_message("user", "rewrite the same file")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={"path": "app.py", "content": "value = 1\n"},
                    )
                ]
            ),
            ChatResult(content="same"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    assert "[sensor]" not in results[0].content


def test_new_undefined_name_is_reported_when_linter_is_available(tmp_path: Path, monkeypatch):
    from clis.tools.filesystem.read_lints import is_linter_available

    if not is_linter_available("ruff"):
        return
    target = tmp_path / "app.py"
    target.write_text("value = 1\nprint(value)\n", encoding="utf-8")
    session = Session(id="sensor-ruff", cwd=str(tmp_path))
    session.add_message("user", "print a missing name")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "app.py",
                            "old_content": "print(value)",
                            "new_content": "print(missing)",
                        },
                    )
                ]
            ),
            ChatResult(content="linted"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    text = results[0].content
    assert "[sensor]" in text
    assert "F821" in text or "undefined name" in text
    assert "missing" in text


def test_style_warnings_stay_out_of_the_default_sensor(tmp_path: Path, monkeypatch):
    target = tmp_path / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")
    session = Session(id="sensor-style", cwd=str(tmp_path))
    session.add_message("user", "add an unused import")
    provider = _ScriptedProvider(
        [
            ChatResult(
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="write_file",
                        arguments={
                            "path": "app.py",
                            "content": "import os\nvalue = 1\n",
                        },
                    )
                ]
            ),
            ChatResult(content="wrote"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    text = results[0].content
    # F401 is a pyflakes error, not a style warning. A long line is style-only.
    assert "E501" not in text
    bind_workspace(str(tmp_path))
    try:
        from clis.agent.sensors import SensorConfig, _collect_diagnostics, _keep_linter_item

        assert not _keep_linter_item("ruff", {"code": "E501", "severity": "error"})
        assert _keep_linter_item("ruff", {"code": "F821", "severity": "error"})
        findings = _collect_diagnostics(
            target,
            "value = 1\n" + ("x" * 120) + " = 2\n",
            SensorConfig(linter=True),
        )
        assert all("E501" not in item.text for item in findings)
    finally:
        clear_workspace()


def test_configured_test_command_runs_only_when_set(tmp_path: Path, monkeypatch):
    import json

    marker = tmp_path / "ran.txt"
    command = "python3 -c " + json.dumps(
        "from pathlib import Path; import sys; "
        f"Path(r'{marker}').write_text('ran'); "
        "text = Path('note.txt').read_text(); "
        "sys.exit(0 if text.strip() == 'before' else 2)"
    )
    (tmp_path / ".clis").mkdir()
    (tmp_path / ".clis" / "sensor.yaml").write_text(
        "linter: false\ntest_command: " + json.dumps(command) + "\n",
        encoding="utf-8",
    )
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="sensor-test", cwd=str(tmp_path))
    session.add_message("user", "edit note")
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
            ChatResult(content="tested"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert marker.is_file()
    assert results and "[sensor]" in results[0].content
    assert "exit 2" in results[0].content


def test_default_sensor_does_not_run_tests(tmp_path: Path, monkeypatch):
    marker = tmp_path / "ran.txt"
    target = tmp_path / "note.txt"
    target.write_text("before\n", encoding="utf-8")
    session = Session(id="sensor-notest", cwd=str(tmp_path))
    session.add_message("user", "edit note")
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
            ChatResult(content="edited"),
        ]
    )
    events = _run_scripted(tmp_path, monkeypatch, provider, session)
    results = _tool_results(events)
    assert results and results[0].meta.get("success")
    assert not marker.exists()
    assert "[sensor]" not in results[0].content
