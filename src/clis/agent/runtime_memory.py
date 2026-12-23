"""Observe local runtime memory. This module never limits a process."""

from __future__ import annotations

import ctypes
import ctypes.util
import platform
import re
import subprocess
from dataclasses import dataclass, field
from typing import Iterable, Sequence
from urllib.parse import urlparse

from clis.config.models import LLMConfig
from clis.config.profiles import DEFAULT_PORTS, LOCAL_PROVIDERS

_RUSAGE_INFO_V4 = 4
_VMMAP_TIMEOUT_SECONDS = 4.5
_LIBPROC: ctypes.CDLL | None = None
_RUNTIME_MARKERS = {
    "ollama": ("ollama",),
    "strata": ("strata", "strata_control", "serve.server"),
    "unsloth": ("unsloth", "llama-server"),
    "llamacpp": ("llama-server", "llama.cpp"),
}


@dataclass
class SystemMemory:
    """Machine-wide RAM, compressor, and swap. Values are bytes when known."""

    total: int | None = None
    available: int | None = None
    compressed: int | None = None
    swap_total: int | None = None
    swap_used: int | None = None


@dataclass
class ProcessMemory:
    """One process in a runtime tree."""

    pid: int
    name: str
    rss: int | None = None
    footprint: int | None = None
    swapped: int | None = None


@dataclass
class RuntimeMemory:
    """Memory for one local runtime, or a stopped marker."""

    provider: str
    running: bool
    port: int | None = None
    processes: list[ProcessMemory] = field(default_factory=list)

    @property
    def rss(self) -> int | None:
        return _sum_known(item.rss for item in self.processes)

    @property
    def footprint(self) -> int | None:
        return _sum_known(item.footprint for item in self.processes)

    @property
    def swapped(self) -> int | None:
        return _sum_known(item.swapped for item in self.processes)


@dataclass
class MemoryReport:
    """System snapshot plus one row per local runtime."""

    system: SystemMemory
    runtimes: list[RuntimeMemory]


def format_bytes(value: int | None) -> str:
    """Short size for doctor output. Unknown values stay readable."""
    if value is None:
        return "unavailable"
    number = float(value)
    units = ("B", "KB", "MB", "GB", "TB")
    index = 0
    while number >= 1024 and index < len(units) - 1:
        number /= 1024.0
        index += 1
    if index == 0:
        return f"{int(number)} {units[index]}"
    if abs(number - round(number)) < 0.05:
        return f"{number:.0f} {units[index]}"
    if number >= 10 or index < 3:
        return f"{number:.0f} {units[index]}"
    return f"{number:.1f} {units[index]}"


def collect_memory_report(config: LLMConfig | None = None) -> MemoryReport:
    """Read system and runtime memory. Failures become unavailable fields."""
    try:
        system = read_system_memory()
    except Exception:
        system = SystemMemory()
    runtimes: list[RuntimeMemory] = []
    ports = runtime_ports(config)
    listeners = listen_pids_by_port(_all_ports(ports))
    for provider in LOCAL_PROVIDERS:
        try:
            runtimes.append(_runtime_memory(provider, ports.get(provider, []), listeners))
        except Exception:
            runtimes.append(RuntimeMemory(provider=provider, running=False))
    return MemoryReport(system=system, runtimes=runtimes)


def format_memory_report(
    report: MemoryReport | None = None,
    config: LLMConfig | None = None,
    *,
    include_memory: bool = True,
    include_full_checks: bool = True,
) -> str:
    """Plain-text observe-only report for the CLI and the TUI selector."""
    if not include_memory:
        hidden = (
            "Runtime memory hidden.\n"
            "Use /doctor memory on to show RSS, footprint, compressed memory, and swap."
        )
        if include_full_checks:
            hidden += "\nFull checks: clis doctor"
        return hidden
    snapshot = report if report is not None else collect_memory_report(config)
    system = snapshot.system
    lines = [
        "Runtime memory (observe only; CLIS does not limit these processes):",
        (
            f"  RAM {format_bytes(system.total)}"
            f"  available {format_bytes(system.available)}"
            f"  compressed {format_bytes(system.compressed)}"
        ),
        f"  swap {format_bytes(system.swap_used)} / {format_bytes(system.swap_total)}",
    ]
    for item in snapshot.runtimes:
        lines.append(_format_runtime_row(item))
    if include_full_checks:
        lines.append("Full checks: clis doctor")
    return "\n".join(lines)


def read_system_memory() -> SystemMemory:
    """Prefer macOS vm_stat and swapusage. Fall back to psutil."""
    if platform.system() == "Darwin":
        parsed = _read_darwin_system_memory()
        if parsed.total is not None:
            return parsed
    return _read_psutil_system_memory()


def runtime_ports(config: LLMConfig | None = None) -> dict[str, list[int]]:
    """Default ports, Unsloth's second port, and any configured override."""
    ports: dict[str, list[int]] = {name: [int(DEFAULT_PORTS[name])] for name in LOCAL_PROVIDERS}
    ports["unsloth"].append(8888)
    if config is None:
        return ports
    extras: list[int] = []
    if config.runtime.port:
        extras.append(int(config.runtime.port))
    parsed = urlparse(config.api.base_url or "")
    if parsed.port:
        extras.append(int(parsed.port))
    if config.provider in ports:
        for port in extras:
            if port not in ports[config.provider]:
                ports[config.provider].insert(0, port)
    return ports


def listen_pids_by_port(ports: Sequence[int]) -> dict[int, list[int]]:
    """Map a listen port to PIDs. net_connections() is blocked on some macOS setups."""
    wanted = {int(port) for port in ports}
    found: dict[int, list[int]] = {port: [] for port in wanted}
    if not wanted:
        return found
    try:
        import psutil  # type: ignore[import-untyped]
    except ImportError:
        return found
    for proc in psutil.process_iter(["pid"]):
        try:
            connections = proc.net_connections(kind="inet")
        except (psutil.Error, OSError, AttributeError):
            continue
        for conn in connections:
            if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                continue
            port = int(conn.laddr.port)
            if port in found and proc.pid not in found[port]:
                found[port].append(proc.pid)
    return found


def group_runtime_pids(provider: str, listener_pids: Sequence[int]) -> list[int]:
    """Listener, related ancestors, and the runtime child tree."""
    try:
        import psutil  # type: ignore[import-untyped]
    except ImportError:
        return list(listener_pids)
    grouped: list[int] = []
    seen = set()
    for pid in listener_pids:
        for item in _related_tree(psutil, provider, int(pid)):
            if item not in seen:
                seen.add(item)
                grouped.append(item)
    return grouped


def process_memory(pid: int, *, swapped: bool = False) -> ProcessMemory:
    """RSS always. Footprint on macOS. swapped only when the caller asks."""
    name = str(pid)
    rss: int | None = None
    try:
        import psutil  # type: ignore[import-untyped]

        proc = psutil.Process(pid)
        name = proc.name() or name
        rss = int(proc.memory_info().rss)
    except Exception:
        pass
    if platform.system() == "Darwin":
        footprint = macos_phys_footprint(pid)
    else:
        footprint = rss
    swapped_bytes = read_swapped_bytes(pid) if swapped else None
    return ProcessMemory(
        pid=pid,
        name=name,
        rss=rss,
        footprint=footprint,
        swapped=swapped_bytes,
    )


def macos_phys_footprint(pid: int) -> int | None:
    """Physical footprint from proc_pid_rusage. RSS misses Metal memory."""
    if platform.system() != "Darwin":
        return None
    libproc = _libproc()
    if libproc is None:
        return None
    try:
        info = _RUsageInfoV4()
        result = libproc.proc_pid_rusage(int(pid), _RUSAGE_INFO_V4, ctypes.byref(info))
        if result != 0:
            return None
        return int(info.ri_phys_footprint)
    except Exception:
        return None


def _libproc() -> ctypes.CDLL | None:
    """proc_pid_rusage lives in libproc. find_library('c') is empty on this Mac."""
    global _LIBPROC
    if _LIBPROC is not None:
        return _LIBPROC
    candidates = []
    found = ctypes.util.find_library("proc")
    if found:
        candidates.append(found)
    candidates.extend(("/usr/lib/libproc.dylib", "libproc.dylib"))
    for name in candidates:
        try:
            loaded = ctypes.CDLL(name, use_errno=True)
            loaded.proc_pid_rusage.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            loaded.proc_pid_rusage.restype = ctypes.c_int
            _LIBPROC = loaded
            return loaded
        except Exception:
            continue
    return None


def read_swapped_bytes(pid: int) -> int | None:
    """Best-effort vmmap swapped size. A timeout leaves the field empty."""
    if platform.system() != "Darwin":
        return None
    try:
        proc = subprocess.run(
            ["vmmap", "-summary", str(pid)],
            capture_output=True,
            text=True,
            timeout=_VMMAP_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = (proc.stdout or "") + (proc.stderr or "")
    match = re.search(r"Writable regions:.*?swapped_out=([0-9.]+)([KMGT])", text)
    if not match:
        return None
    return _parse_scaled_bytes(match.group(1), match.group(2))


class _RUsageInfoV4(ctypes.Structure):
    _fields_ = [
        ("ri_uuid", ctypes.c_uint8 * 16),
        ("ri_user_time", ctypes.c_uint64),
        ("ri_system_time", ctypes.c_uint64),
        ("ri_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_interrupt_wkups", ctypes.c_uint64),
        ("ri_pageins", ctypes.c_uint64),
        ("ri_wired_size", ctypes.c_uint64),
        ("ri_resident_size", ctypes.c_uint64),
        ("ri_phys_footprint", ctypes.c_uint64),
        ("ri_proc_start_abstime", ctypes.c_uint64),
        ("ri_proc_exit_abstime", ctypes.c_uint64),
        ("ri_child_user_time", ctypes.c_uint64),
        ("ri_child_system_time", ctypes.c_uint64),
        ("ri_child_pkg_idle_wkups", ctypes.c_uint64),
        ("ri_child_interrupt_wkups", ctypes.c_uint64),
        ("ri_child_pageins", ctypes.c_uint64),
        ("ri_child_elapsed_abstime", ctypes.c_uint64),
        ("ri_diskio_bytesread", ctypes.c_uint64),
        ("ri_diskio_byteswritten", ctypes.c_uint64),
        ("ri_cpu_time_qos_default", ctypes.c_uint64),
        ("ri_cpu_time_qos_maintenance", ctypes.c_uint64),
        ("ri_cpu_time_qos_background", ctypes.c_uint64),
        ("ri_cpu_time_qos_utility", ctypes.c_uint64),
        ("ri_cpu_time_qos_legacy", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_initiated", ctypes.c_uint64),
        ("ri_cpu_time_qos_user_interactive", ctypes.c_uint64),
        ("ri_billed_system_time", ctypes.c_uint64),
        ("ri_serviced_system_time", ctypes.c_uint64),
        ("ri_logical_writes", ctypes.c_uint64),
        ("ri_lifetime_max_phys_footprint", ctypes.c_uint64),
        ("ri_instructions", ctypes.c_uint64),
        ("ri_cycles", ctypes.c_uint64),
        ("ri_billed_energy", ctypes.c_uint64),
        ("ri_serviced_energy", ctypes.c_uint64),
        ("ri_interval_max_phys_footprint", ctypes.c_uint64),
        ("ri_runnable_time", ctypes.c_uint64),
    ]


def _runtime_memory(
    provider: str,
    ports: Sequence[int],
    listeners: dict[int, list[int]],
) -> RuntimeMemory:
    listener_pids: list[int] = []
    chosen_port: int | None = None
    for port in ports:
        pids = listeners.get(int(port) or 0) or []
        if pids:
            chosen_port = int(port)
            listener_pids.extend(pids)
            break
    if not listener_pids:
        return RuntimeMemory(provider=provider, running=False, port=ports[0] if ports else None)
    pids = group_runtime_pids(provider, listener_pids)
    processes = [process_memory(pid) for pid in pids]
    main = _main_process(processes)
    if main is not None:
        swapped = read_swapped_bytes(main.pid)
        if swapped is not None:
            main.swapped = swapped
    return RuntimeMemory(
        provider=provider,
        running=True,
        port=chosen_port,
        processes=processes,
    )


def _main_process(processes: Sequence[ProcessMemory]) -> ProcessMemory | None:
    if not processes:
        return None
    engines = [
        item
        for item in processes
        if any(token in item.name.lower() for token in ("strata", "llama-server", "ollama"))
        and "vision" not in item.name.lower()
    ]
    pool = engines or list(processes)
    ranked = sorted(
        pool,
        key=lambda item: (
            item.footprint or 0,
            item.rss or 0,
        ),
        reverse=True,
    )
    return ranked[0]


def _related_tree(psutil_mod: object, provider: str, pid: int) -> list[int]:
    psutil = psutil_mod
    try:
        proc = psutil.Process(pid)  # type: ignore[attr-defined]
    except Exception:
        return [pid]
    ordered: list[int] = []
    ancestors: list[int] = []
    current = proc
    while True:
        try:
            parent = current.parent()
        except Exception:
            break
        if parent is None or not _looks_related(provider, parent):
            break
        ancestors.append(parent.pid)
        current = parent
    for item in reversed(ancestors):
        ordered.append(item)
    ordered.append(pid)
    try:
        children = proc.children(recursive=True)
    except Exception:
        children = []
    for child in children:
        ordered.append(child.pid)
    return ordered


def _looks_related(provider: str, proc: object) -> bool:
    markers = _RUNTIME_MARKERS.get(provider, ())
    try:
        name = str(proc.name() or "").lower()  # type: ignore[attr-defined]
        cmdline = " ".join(proc.cmdline() or []).lower()  # type: ignore[attr-defined]
    except Exception:
        return False
    blob = f"{name} {cmdline}"
    return any(marker in blob for marker in markers)


def _format_runtime_row(item: RuntimeMemory) -> str:
    if not item.running:
        port = f" :{item.port}" if item.port else ""
        return f"  {item.provider}{port}  stopped"
    swapped = ""
    if item.swapped is not None:
        swapped = f"  swapped {format_bytes(item.swapped)}"
    pids = ",".join(str(proc.pid) for proc in item.processes) or "unavailable"
    return (
        f"  {item.provider}  pid {pids}"
        f"  RSS {format_bytes(item.rss)}"
        f"  footprint {format_bytes(item.footprint)}"
        f"{swapped}"
    )


def _read_darwin_system_memory() -> SystemMemory:
    snapshot = SystemMemory()
    try:
        total_text = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2)
        snapshot.total = int(total_text.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        snapshot.total = None
    try:
        page = int(subprocess.check_output(["pagesize"], text=True, timeout=2).strip())
        vm_text = subprocess.check_output(["vm_stat"], text=True, timeout=2)
        snapshot.compressed = _vm_stat_pages(vm_text, "Pages occupied by compressor", page)
        free_pages = _vm_stat_pages(vm_text, "Pages free", page)
        speculative = _vm_stat_pages(vm_text, "Pages speculative", page)
        if free_pages is not None:
            snapshot.available = free_pages + (speculative or 0)
    except (OSError, ValueError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        pass
    try:
        swap_text = subprocess.check_output(["sysctl", "vm.swapusage"], text=True, timeout=2)
        snapshot.swap_total, snapshot.swap_used = _parse_swapusage(swap_text)
    except (OSError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        pass
    fallback = _read_psutil_system_memory()
    if snapshot.total is None:
        snapshot.total = fallback.total
    # psutil available is closer to usable RAM than free+speculative pages.
    if fallback.available is not None:
        snapshot.available = fallback.available
    if snapshot.swap_total is None:
        snapshot.swap_total = fallback.swap_total
        snapshot.swap_used = fallback.swap_used
    return snapshot


def _read_psutil_system_memory() -> SystemMemory:
    try:
        import psutil  # type: ignore[import-untyped]
    except ImportError:
        return SystemMemory()
    virtual = psutil.virtual_memory()
    swap = psutil.swap_memory()
    compressed = getattr(virtual, "compressed", None)
    return SystemMemory(
        total=int(virtual.total),
        available=int(virtual.available),
        compressed=int(compressed) if compressed is not None else None,
        swap_total=int(swap.total),
        swap_used=int(swap.used),
    )


def _vm_stat_pages(text: str, label: str, page_size: int) -> int | None:
    match = re.search(rf"{re.escape(label)}:\s+([0-9]+)", text)
    if not match:
        return None
    return int(match.group(1)) * int(page_size)


def _parse_swapusage(text: str) -> tuple[int | None, int | None]:
    total = re.search(r"total\s*=\s*([0-9.]+)([MG])", text)
    used = re.search(r"used\s*=\s*([0-9.]+)([MG])", text)
    total_bytes = _parse_scaled_bytes(total.group(1), total.group(2)) if total else None
    used_bytes = _parse_scaled_bytes(used.group(1), used.group(2)) if used else None
    return total_bytes, used_bytes


def _parse_scaled_bytes(number: str, unit: str) -> int:
    scale = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}
    return int(float(number) * scale.get(unit.upper(), 1))


def _all_ports(ports: dict[str, list[int]]) -> list[int]:
    found: list[int] = []
    for values in ports.values():
        for port in values:
            if port not in found:
                found.append(port)
    return found


def _sum_known(values: Iterable[int | None]) -> int | None:
    total = 0
    seen = False
    for value in values:
        if value is None:
            continue
        total += int(value)
        seen = True
    return total if seen else None
