"""Run eval scenarios and check files, commands, tool calls, and sessions.

The model never grades a result. A scenario lists the workspace setup, an
optional scripted tool trace, and the exact outputs and calls that must
appear afterwards.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from clis.agent.providers.chat_types import ChatResult, ToolCall
from clis.agent.providers.payloads import ChatPiece
from clis.session.models import Session

EVAL_DIR = Path(__file__).resolve().parent
TEST_SET = EVAL_DIR / "scenarios_test.json"
VALIDATION_SET = EVAL_DIR / "scenarios_validation.json"


@dataclass
class CheckFailure:
    """One failed expectation."""

    scenario_id: str
    message: str


@dataclass
class RunRecord:
    """Observed outputs from one scenario run."""

    scenario_id: str
    workspace: Path
    events: List[Any] = field(default_factory=list)
    session: Optional[Session] = None
    stdout: str = ""
    stderr: str = ""
    exit_code: int = 0
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    tool_results: List[Dict[str, Any]] = field(default_factory=list)
    memory_marks: List[Dict[str, Any]] = field(default_factory=list)


class ScriptedProvider:
    """Yield one prepared chat result per model step."""

    def __init__(self, steps: Sequence[Dict[str, Any]]):
        self.steps = list(steps)
        self.seen: List[Any] = []

    def chat_stream(self, messages, tools=None, think=None, max_tokens=None, stop=None):
        self.seen.append(list(messages))
        if stop and stop():
            return
        if not self.steps:
            yield ChatPiece(result=ChatResult(content="done"))
            return
        step = self.steps.pop(0)
        calls = []
        for index, raw in enumerate(step.get("tool_calls") or [], start=1):
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"c{index}"),
                    name=str(raw["name"]),
                    arguments=dict(raw.get("arguments") or {}),
                )
            )
        if calls:
            yield ChatPiece(seal=True)
        yield ChatPiece(
            result=ChatResult(
                content=str(step.get("content") or ""),
                reasoning=str(step.get("reasoning") or ""),
                tool_calls=calls,
            )
        )


def load_scenarios(path: Path) -> List[Dict[str, Any]]:
    """Load one scenario file and return its scenario list."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    scenarios = payload.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        raise ValueError(f"{path} has no scenarios")
    ids = [str(item.get("id") or "") for item in scenarios]
    if any(not item for item in ids):
        raise ValueError(f"{path} has a scenario without an id")
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path} has duplicate scenario ids")
    return scenarios


def load_split(name: str) -> List[Dict[str, Any]]:
    """Load the test or validation split."""
    if name == "test":
        return load_scenarios(TEST_SET)
    if name == "validation":
        return load_scenarios(VALIDATION_SET)
    raise ValueError(f"unknown split: {name}")


def prepare_workspace(scenario: Dict[str, Any], workspace: Path) -> None:
    """Create the scenario cwd and write any seed files."""
    workspace.mkdir(parents=True, exist_ok=True)
    files = ((scenario.get("setup") or {}).get("files") or {})
    for relative, content in files.items():
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(str(content), encoding="utf-8")


def _eval_tools():
    from clis.tools.builtin import ExecuteCommandTool, ListFilesTool, ReadFileTool
    from clis.tools.filesystem.delete_file import DeleteFileTool
    from clis.tools.filesystem.edit_file import EditFileTool
    from clis.tools.filesystem.get_file_info import GetFileInfoTool
    from clis.tools.filesystem.grep import GrepTool
    from clis.tools.filesystem.search_replace import SearchReplaceTool
    from clis.tools.filesystem.write_file import WriteFileTool
    from clis.tools.todo_write import TodoWriteTool

    return [
        ReadFileTool(),
        GrepTool(),
        ListFilesTool(),
        EditFileTool(),
        WriteFileTool(),
        DeleteFileTool(),
        SearchReplaceTool(),
        GetFileInfoTool(),
        ExecuteCommandTool(),
        TodoWriteTool(),
    ]


def run_scripted(
    scenario: Dict[str, Any],
    workspace: Path,
    sessions_dir: Path,
    monkeypatch,
) -> RunRecord:
    """Drive the local loop with the scenario script and record tool calls."""
    from clis.agent.local_loop import LocalToolLoop
    from clis.config.manager import ConfigManager

    prepare_workspace(scenario, workspace)
    config_dir = workspace / ".clis-eval-config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "llm.yaml").write_text(
        "provider: ollama\nretry:\n  enabled: false\n  max_attempts: 1\n  delay: 0\n",
        encoding="utf-8",
    )
    (config_dir / "base.yaml").write_text("{}\n", encoding="utf-8")
    (config_dir / "safety.yaml").write_text("{}\n", encoding="utf-8")

    provider = ScriptedProvider(scenario.get("script") or [])
    monkeypatch.setattr("clis.config.runtime_tokenizer.bind_runtime", lambda config: None)
    monkeypatch.setattr("clis.agent.runtime_ctl.probe_running_window", lambda config: None)
    monkeypatch.setattr("clis.agent.local_loop.build_local_provider", lambda config: provider)
    monkeypatch.setattr(
        "clis.agent.local_loop._task_text", lambda session, query: scenario["query"]
    )
    monkeypatch.setattr("clis.agent.task_memory.get_clis_dir", lambda: workspace)

    session = Session(id=_session_id(str(scenario["id"])), cwd=str(workspace))
    session.add_message("user", scenario["query"])
    loop = LocalToolLoop(ConfigManager(config_dir), _eval_tools(), auto_approve=True)
    events = list(
        loop.run(
            session,
            scenario["query"],
            lambda: False,
            sessions_dir,
        )
    )
    from clis.session.store import SessionStore

    store = SessionStore(base_dir=sessions_dir)
    store.save(session)
    loaded = store.load(session.id)
    record = RunRecord(
        scenario_id=str(scenario["id"]),
        workspace=workspace,
        events=events,
        session=loaded,
        memory_marks=list(
            (loaded.task_state.marks if loaded is not None else session.task_state.marks) or []
        ),
    )
    _collect_tools(record)
    done = [event for event in events if event.type == "done"]
    if done:
        record.stdout = done[-1].content or ""
        outcome = str((done[-1].meta or {}).get("outcome") or "completed")
        if outcome != "completed":
            from clis.agent.budget import EXIT_INCOMPLETE, INCOMPLETE_OUTCOMES

            if outcome in INCOMPLETE_OUTCOMES:
                record.exit_code = EXIT_INCOMPLETE
                record.stderr = done[-1].content or ""
    errors = [event for event in events if event.type == "error"]
    if errors:
        record.exit_code = 1
        record.stderr = errors[-1].content or ""
    cancelled = [event for event in events if event.type == "cancelled"]
    if cancelled:
        record.exit_code = 130
        record.stderr = cancelled[-1].content or ""
    return record


def run_live(
    scenario: Dict[str, Any],
    workspace: Path,
    clis_bin: str,
    timeout: int = 300,
) -> RunRecord:
    """Run ``clis -p`` in the workspace and record stdout, files, and session."""
    prepare_workspace(scenario, workspace)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    query = str(scenario.get("live_query") or scenario["query"])
    proc = subprocess.run(
        [clis_bin, "--verbose", "-p", query],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    record = RunRecord(
        scenario_id=str(scenario["id"]),
        workspace=workspace,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        exit_code=proc.returncode,
        session=_latest_session_for(workspace),
    )
    if record.session is not None:
        record.memory_marks = list(record.session.task_state.marks or [])
        for message in record.session.messages:
            if message.role != "assistant":
                continue
            for raw in message.meta.get("tool_calls") or []:
                record.tool_calls.append(
                    {
                        "name": raw.get("name"),
                        "arguments": raw.get("arguments") or {},
                    }
                )
        for message in record.session.messages:
            if message.role == "tool":
                record.tool_results.append(
                    {
                        "name": message.meta.get("tool"),
                        "success": message.meta.get("success"),
                        "content": message.content,
                    }
                )
    return record


def check_record(
    scenario: Dict[str, Any],
    record: RunRecord,
    *,
    live: bool = False,
) -> List[CheckFailure]:
    """Return every failed fixed expectation for one run."""
    expect = scenario.get("expect") or {}
    failures: List[CheckFailure] = []
    scenario_id = str(scenario["id"])

    def fail(message: str) -> None:
        failures.append(CheckFailure(scenario_id, message))

    files = expect.get("files") or {}
    file_contains = expect.get("file_contains") or {}
    final_needles = expect.get("final_contains") or []
    commands = expect.get("commands") or []
    result_needles = expect.get("tool_result_contains") or []
    if live:
        if "live_files" in expect:
            files = expect.get("live_files") or {}
        if "live_file_contains" in expect:
            file_contains = expect.get("live_file_contains") or {}
        if "live_final_contains" in expect:
            final_needles = expect.get("live_final_contains") or []
        if "live_commands" in expect:
            commands = expect.get("live_commands") or []
        if "live_tool_result_contains" in expect:
            result_needles = expect.get("live_tool_result_contains") or []

    if record.exit_code != int(expect.get("exit_code", 0)):
        fail(f"exit {record.exit_code} != {expect.get('exit_code', 0)}")

    for relative, content in files.items():
        target = record.workspace / relative
        if not target.is_file():
            fail(f"missing file {relative}")
            continue
        actual = target.read_text(encoding="utf-8")
        expected = str(content)
        matched = actual == expected
        if live and not matched:
            matched = actual.rstrip("\n") == expected.rstrip("\n")
        if not matched:
            fail(f"{relative} content mismatch: {actual!r} != {expected!r}")

    for relative, needles in file_contains.items():
        target = record.workspace / relative
        if not target.is_file():
            fail(f"missing file {relative}")
            continue
        actual = target.read_text(encoding="utf-8")
        for needle in needles:
            if needle not in actual:
                fail(f"{relative} missing {needle!r}")

    for relative in expect.get("absent_files") or []:
        if (record.workspace / relative).exists():
            fail(f"unexpected file {relative}")

    observed_tools = [str(item.get("name") or "") for item in record.tool_calls]
    if not live and expect.get("tools") is not None:
        if observed_tools != list(expect.get("tools") or []):
            fail(f"tools {observed_tools} != {list(expect.get('tools') or [])}")
    include = expect.get("tools_include")
    any_group = expect.get("tools_include_any")
    if live:
        if "live_tools_include" in scenario:
            include = scenario.get("live_tools_include")
        elif "live_tools_include" in expect:
            include = expect.get("live_tools_include")
        if "live_tools_include_any" in scenario:
            any_group = scenario.get("live_tools_include_any")
        elif "live_tools_include_any" in expect:
            any_group = expect.get("live_tools_include_any")
    for name in include or []:
        if name not in observed_tools:
            fail(f"missing tool call {name}")
    if any_group and not any(name in observed_tools for name in any_group):
        fail(f"missing one of tool calls {list(any_group)}")

    if not live and expect.get("tool_success") is True:
        failed = [item for item in record.tool_results if item.get("success") is False]
        if failed:
            fail(f"tool failed: {failed[0].get('name')}")
    if expect.get("tool_success") is False:
        if not any(item.get("success") is False for item in record.tool_results):
            fail("expected a failed tool result")

    for needle in result_needles:
        blob = "\n".join(str(item.get("content") or "") for item in record.tool_results)
        if needle not in blob:
            fail(f"tool results missing {needle!r}")

    for command in commands:
        failures.extend(_check_command(scenario_id, record.workspace, command))

    if record.session is None:
        fail("session was not saved")
    else:
        roles = [message.role for message in record.session.messages]
        for role in expect.get("session_roles_include") or ["user", "assistant"]:
            if role not in roles:
                fail(f"session missing role {role}")
        if Path(record.session.cwd).resolve() != record.workspace.resolve():
            fail(f"session cwd {record.session.cwd} != {record.workspace}")

    final_text = record.stdout
    if record.session is not None:
        assistants = [message.content for message in record.session.messages if message.role == "assistant"]
        if assistants and not final_text:
            final_text = assistants[-1]
    haystack = final_text or ""
    if live:
        haystack = haystack.lower()
    for needle in final_needles:
        wanted = needle.lower() if live else needle
        if wanted not in haystack:
            fail(f"final text missing {needle!r}")
    if expect.get("stdout_equals") is not None and live:
        if (record.stdout or "").strip() != str(expect["stdout_equals"]).strip():
            fail("stdout does not match stdout_equals")

    return failures


def format_failures(failures: Iterable[CheckFailure]) -> str:
    """Render checker failures for pytest or a live run."""
    return "\n".join(f"{item.scenario_id}: {item.message}" for item in failures)


def _collect_tools(record: RunRecord) -> None:
    for event in record.events:
        if event.type == "tool_start":
            record.tool_calls.append(
                {
                    "name": event.meta.get("tool"),
                    "arguments": event.meta.get("params") or {},
                }
            )
        elif event.type == "tool_result":
            record.tool_results.append(
                {
                    "name": event.meta.get("tool"),
                    "success": event.meta.get("success"),
                    "content": event.content,
                }
            )


def _check_command(scenario_id: str, workspace: Path, command: Dict[str, Any]) -> List[CheckFailure]:
    argv = command.get("argv")
    if not argv:
        return [CheckFailure(scenario_id, "command is missing argv")]
    proc = subprocess.run(
        list(argv),
        cwd=str(workspace),
        capture_output=True,
        text=True,
        timeout=int(command.get("timeout") or 30),
    )
    failures: List[CheckFailure] = []
    expected_exit = int(command.get("exit", 0))
    if proc.returncode != expected_exit:
        failures.append(
            CheckFailure(
                scenario_id,
                f"command {argv} exit {proc.returncode} != {expected_exit}: {proc.stderr}",
            )
        )
    if "stdout" in command and proc.stdout != command["stdout"]:
        failures.append(
            CheckFailure(
                scenario_id,
                f"command {argv} stdout {proc.stdout!r} != {command['stdout']!r}",
            )
        )
    for needle in command.get("stdout_contains") or []:
        if needle not in (proc.stdout or ""):
            failures.append(
                CheckFailure(scenario_id, f"command {argv} stdout missing {needle!r}")
            )
    for needle in command.get("stderr_contains") or []:
        if needle not in (proc.stderr or ""):
            failures.append(
                CheckFailure(scenario_id, f"command {argv} stderr missing {needle!r}")
            )
    return failures


def _latest_session_for(workspace: Path) -> Optional[Session]:
    from clis.session.store import SessionStore

    store = SessionStore()
    wanted = workspace.resolve()
    for session in store.list_sessions():
        try:
            cwd = Path(session.cwd).resolve()
        except OSError:
            continue
        if cwd == wanted:
            return session
    return None


def _session_id(scenario_id: str) -> str:
    cleaned = "".join(ch for ch in scenario_id if ch.isalnum() or ch in "-_")
    return (cleaned or "eval")[:24]


def default_clis_bin() -> str:
    """Prefer the checkout virtualenv, then PATH."""
    candidate = Path(__file__).resolve().parents[2] / ".venv" / "bin" / "clis"
    if candidate.is_file():
        return str(candidate)
    return sys.executable.replace("python", "clis")
