"""Homebrew update plan and the local dev-install script."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from click.testing import CliRunner

from clis.cli_commands.system_cli import update
from clis.install import brew_update_commands


def test_update_upgrades_an_installed_formula():
    assert brew_update_commands(True, "geoion/tap/clis") == [
        ["brew", "tap", "geoion/tap"],
        ["brew", "update"],
        ["brew", "upgrade", "geoion/tap/clis"],
    ]


def test_update_installs_when_the_formula_is_missing():
    assert brew_update_commands(False, "geoion/tap/clis") == [
        ["brew", "tap", "geoion/tap"],
        ["brew", "update"],
        ["brew", "install", "geoion/tap/clis"],
    ]


def test_update_command_runs_brew_upgrade(monkeypatch):
    calls = []

    class Result:
        def __init__(self, returncode: int):
            self.returncode = returncode

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        return Result(0)

    monkeypatch.setattr(shutil, "which", lambda _name: "/opt/homebrew/bin/brew")
    monkeypatch.setattr(subprocess, "run", fake_run)

    result = CliRunner().invoke(update)
    assert result.exit_code == 0
    assert calls == [
        ["brew", "list", "--formula", "clis"],
        ["brew", "tap", "geoion/tap"],
        ["brew", "update"],
        ["brew", "upgrade", "geoion/tap/clis"],
    ]


def test_update_command_installs_when_brew_list_misses(monkeypatch):
    calls = []

    class Result:
        def __init__(self, returncode: int):
            self.returncode = returncode

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:3] == ["brew", "list", "--formula"]:
            return Result(1)
        return Result(0)

    monkeypatch.setattr(shutil, "which", lambda _name: "/opt/homebrew/bin/brew")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("CLIS_BREW_FORMULA", "example/tap/clis")

    result = CliRunner().invoke(update)
    assert result.exit_code == 0
    assert calls[-1] == ["brew", "install", "example/tap/clis"]
    assert ["brew", "tap", "example/tap"] in calls


def test_update_command_stops_without_homebrew(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    result = CliRunner().invoke(update)
    assert result.exit_code == 1
    assert "Homebrew" in result.output + (result.stderr or "")


def test_dev_install_script_chains_editable_pip_and_maturin():
    script = Path(__file__).resolve().parents[1] / "scripts" / "dev-install.sh"
    text = script.read_text(encoding="utf-8")
    assert 'pip install -e ".[dev]"' in text
    assert "maturin develop --release" in text
    assert script.stat().st_mode & 0o111
