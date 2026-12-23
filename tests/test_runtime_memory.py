"""Observe-only runtime memory reporting."""

from __future__ import annotations

from clis.agent.runtime_memory import (
    MemoryReport,
    ProcessMemory,
    RuntimeMemory,
    SystemMemory,
    _related_tree,
    format_bytes,
    format_memory_report,
    group_runtime_pids,
    runtime_ports,
)
from clis.config.models import LLMConfig
from clis.tui.commands import SlashContext, search_slash


class _FakeProc:
    def __init__(self, pid, name, cmdline, parent=None, children=None):
        self.pid = pid
        self._name = name
        self._cmdline = cmdline
        self._parent = parent
        self._children = children or []

    def name(self):
        return self._name

    def cmdline(self):
        return list(self._cmdline)

    def parent(self):
        return self._parent

    def children(self, recursive=False):
        del recursive
        return list(self._children)


class _FakePsutil:
    def __init__(self, table):
        self._table = table

    def Process(self, pid):  # noqa: N802
        return self._table[pid]


def test_format_bytes_and_hidden_report():
    assert format_bytes(None) == "unavailable"
    assert format_bytes(512) == "512 B"
    assert format_bytes(21 * 1024**3) == "21 GB"
    hidden = format_memory_report(include_memory=False)
    assert "Runtime memory hidden" in hidden
    assert "/doctor memory on" in hidden


def test_format_report_lists_stopped_and_running_runtimes():
    report = MemoryReport(
        system=SystemMemory(
            total=64 * 1024**3,
            available=2 * 1024**3,
            compressed=8 * 1024**3,
            swap_total=4 * 1024**3,
            swap_used=1 * 1024**3,
        ),
        runtimes=[
            RuntimeMemory(provider="ollama", running=False, port=11434),
            RuntimeMemory(
                provider="strata",
                running=True,
                port=8080,
                processes=[
                    ProcessMemory(
                        pid=11,
                        name="strata",
                        rss=7 * 1024**2,
                        footprint=21 * 1024**3,
                        swapped=20 * 1024**3,
                    )
                ],
            ),
        ],
    )
    text = format_memory_report(report)
    assert "observe only" in text
    assert "does not limit" in text
    assert "compressed 8 GB" in text
    assert "swap 1 GB / 4 GB" in text
    assert "ollama :11434  stopped" in text
    assert "pid 11" in text
    assert "RSS 7 MB" in text
    assert "footprint 21 GB" in text
    assert "swapped 20 GB" in text


def test_runtime_ports_include_configured_override():
    config = LLMConfig()
    config.provider = "strata"
    config.runtime.port = 18080
    config.api.base_url = "http://127.0.0.1:18080/v1"
    ports = runtime_ports(config)
    assert ports["strata"][0] == 18080
    assert 8080 in ports["strata"]
    assert 8888 in ports["unsloth"]


def test_group_runtime_pids_keeps_listener_children_and_related_parent():
    engine = _FakeProc(30, "strata", ["strata", "--serve"])
    vision = _FakeProc(31, "strata-vision", ["strata-vision"])
    server = _FakeProc(
        20,
        "python3.12",
        ["python3", "-m", "serve.server", "--engine", "strata"],
        children=[engine, vision],
    )
    control = _FakeProc(
        10,
        "python3.12",
        ["python3", "-m", "strata_control.runtime"],
        children=[server],
    )
    server._parent = control
    engine._parent = server
    vision._parent = server
    table = {10: control, 20: server, 30: engine, 31: vision}
    grouped = _related_tree(_FakePsutil(table), "strata", 20)
    assert grouped == [10, 20, 30, 31]


def test_group_runtime_pids_keeps_unknown_listener():
    assert group_runtime_pids("ollama", [999999]) == [999999]


def test_doctor_slash_menu_defaults_to_showing_memory():
    menu = search_slash("/doctor ", SlashContext(doctor_memory="on"))
    assert [item.name for item in menu.rows] == ["show", "memory"]
    assert "on" in menu.rows[1].description
    hidden = search_slash("/doctor memory ", SlashContext(doctor_memory="off"))
    assert [item.name for item in hidden.rows] == ["on", "off"]
    assert any(item.name == "off" and "current" in item.description for item in hidden.rows)
    chosen = search_slash("/doctor memory off ", SlashContext())
    assert chosen.rows[0].text == "/doctor memory off"


def test_tui_doctor_shows_then_hides_memory(monkeypatch):
    from clis.tui.app import ClisApp

    monkeypatch.setattr(
        "clis.agent.runtime_memory.format_memory_report",
        lambda config=None, include_memory=True, report=None: (
            "Runtime memory shown" if include_memory else "Runtime memory hidden"
        ),
    )

    app = ClisApp()
    shown = app._doctor_command("show")
    assert "Runtime memory shown" in shown
    hidden = app._doctor_command("memory off")
    assert "Runtime memory hidden" in hidden
    assert app._doctor_show_memory is False
    again = app._doctor_command("show")
    assert "Runtime memory hidden" in again
    restored = app._doctor_command("memory on")
    assert "Runtime memory shown" in restored


def test_collect_failure_still_formats(monkeypatch):
    from clis.agent import runtime_memory

    monkeypatch.setattr(
        runtime_memory,
        "read_system_memory",
        lambda: (_ for _ in ()).throw(RuntimeError("nope")),
    )
    monkeypatch.setattr(
        runtime_memory, "listen_pids_by_port", lambda ports: {port: [] for port in ports}
    )
    report = runtime_memory.collect_memory_report()
    text = format_memory_report(report)
    assert "RAM unavailable" in text
    assert "stopped" in text
