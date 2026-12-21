"""Fixed-output evaluation for the test split and the validation split."""

from __future__ import annotations

from pathlib import Path

import pytest

from clis.tools.filesystem.delete_file import DeleteFileTool
from clis.tools.workspace import bind_workspace, clear_workspace
from tests.eval.harness import (
    RunRecord,
    check_record,
    format_failures,
    load_split,
    run_scripted,
)


def _ids(split: str):
    return [item["id"] for item in load_split(split)]


def test_delete_file_resolves_against_session_cwd(tmp_path: Path):
    target = tmp_path / "trash.txt"
    target.write_text("gone\n", encoding="utf-8")
    bind_workspace(str(tmp_path))
    try:
        result = DeleteFileTool().execute(path="trash.txt")
        assert result.success
        assert not target.exists()
    finally:
        clear_workspace()


def test_eval_splits_are_disjoint_and_complete():
    test_ids = set(_ids("test"))
    validation_ids = set(_ids("validation"))
    assert test_ids
    assert validation_ids
    assert test_ids.isdisjoint(validation_ids)
    for split in ("test", "validation"):
        for scenario in load_split(split):
            assert scenario.get("query")
            assert scenario.get("script")
            assert scenario.get("expect")
            assert scenario.get("live_query")


def test_live_checker_ignores_trailing_newline_and_uses_live_tools(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "hello.txt").write_text("hello", encoding="utf-8")
    scenario = {
        "id": "hello",
        "expect": {
            "files": {"hello.txt": "hello\n"},
            "tools_include": ["search_replace"],
            "final_contains": ["hello"],
        },
        "live_tools_include": ["write_file"],
    }
    record = RunRecord(
        scenario_id="hello",
        workspace=workspace,
        stdout="hello",
        tool_calls=[{"name": "write_file", "arguments": {"path": "hello.txt"}}],
        session=_session(workspace),
    )
    assert check_record(scenario, record, live=True) == []
    scripted = check_record(scenario, record, live=False)
    assert any("hello.txt content mismatch" in item.message for item in scripted)
    assert any("missing tool call search_replace" in item.message for item in scripted)


def test_live_checker_can_skip_exact_files(tmp_path: Path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "data.json").write_text('{\n  "n": 3\n}\n', encoding="utf-8")
    scenario = {
        "id": "json",
        "expect": {
            "files": {"data.json": '{"n": 3}\n'},
            "live_files": {},
            "live_file_contains": {"data.json": ["n", "3"]},
            "commands": [
                {
                    "argv": ["python3", "-c", "import json; print(json.load(open('data.json'))['n'])"],
                    "exit": 0,
                    "stdout": "3\n",
                }
            ],
        },
        "live_tools_include": [],
    }
    record = RunRecord(
        scenario_id="json",
        workspace=workspace,
        stdout="3",
        session=_session(workspace),
    )
    assert check_record(scenario, record, live=True) == []
    assert check_record(scenario, record, live=False)


def _session(workspace: Path):
    from clis.session.models import Session

    session = Session(id="evalcheck", cwd=str(workspace))
    session.add_message("user", "check")
    session.add_message("assistant", "ok")
    return session


@pytest.mark.parametrize("scenario", load_split("test"), ids=_ids("test"))
def test_eval_test_split(scenario, tmp_path: Path, monkeypatch):
    workspace = tmp_path / "workspace"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    record = run_scripted(scenario, workspace, sessions, monkeypatch)
    failures = check_record(scenario, record, live=False)
    assert not failures, format_failures(failures)


@pytest.mark.parametrize("scenario", load_split("validation"), ids=_ids("validation"))
def test_eval_validation_split(scenario, tmp_path: Path, monkeypatch):
    workspace = tmp_path / "workspace"
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    record = run_scripted(scenario, workspace, sessions, monkeypatch)
    failures = check_record(scenario, record, live=False)
    assert not failures, format_failures(failures)
