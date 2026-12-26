"""Post-edit checks whose diagnostics ride on the edit tool result.

The local loop snapshots a file before ``edit_file`` or ``write_file``, then
appends only newly introduced problems to that same tool result. Nothing is
inserted into earlier messages, so the cached prompt prefix stays intact.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

from clis.tools.workspace import resolve_path, workspace_cwd

logger = logging.getLogger(__name__)

_EDIT_TOOLS = frozenset({"edit_file", "write_file"})
_FALSE = frozenset({"0", "false", "off", "no"})
_TRUE = frozenset({"1", "true", "on", "yes"})
_MAX_SOURCE_BYTES = 1_000_000
_DEFAULT_MAX_ITEMS = 10
_DEFAULT_MAX_CHARS = 1200
_DEFAULT_LINE_CHARS = 240
_DEFAULT_LINTER_TIMEOUT = 8.0
_DEFAULT_TEST_TIMEOUT = 30.0
_PYTHON_SUFFIXES = frozenset({".py", ".pyw"})
_JSON_SUFFIXES = frozenset({".json"})
_LINTER_SUFFIXES = frozenset({".py", ".pyw", ".js", ".jsx", ".ts", ".tsx"})
_PYFLAKE_PREFIXES = ("F", "E9")
_SENSOR_HEADER = "[sensor]"


@dataclass
class SensorConfig:
    """Workspace and environment switches for the post-edit checker."""

    enabled: bool = True
    linter: bool = True
    test_command: str = ""
    max_items: int = _DEFAULT_MAX_ITEMS
    max_chars: int = _DEFAULT_MAX_CHARS
    line_chars: int = _DEFAULT_LINE_CHARS
    linter_timeout: float = _DEFAULT_LINTER_TIMEOUT
    test_timeout: float = _DEFAULT_TEST_TIMEOUT


@dataclass
class SensorBaseline:
    """File snapshot taken before an edit tool writes."""

    path: Path
    display_path: str
    existed: bool
    content: Optional[str]
    diagnostics: List["Diagnostic"] = field(default_factory=list)
    test_fingerprint: str = ""


@dataclass(frozen=True)
class Diagnostic:
    """One checker finding, with a location-free identity for diffs."""

    checker: str
    identity: Tuple[str, ...]
    text: str


def capture_edit_baseline(name: str, arguments: Dict[str, Any]) -> Optional[SensorBaseline]:
    """Read the current file and its existing findings before a write tool runs."""
    if name not in _EDIT_TOOLS:
        return None
    if arguments.get("dry_run"):
        return None
    raw_path = str(arguments.get("path") or "").strip()
    if not raw_path:
        return None
    config = load_sensor_config()
    if not config.enabled:
        return None
    try:
        path = resolve_path(raw_path)
    except Exception as exc:
        logger.debug("Sensor baseline skipped for %s: %s", raw_path, exc)
        return None
    existed = path.is_file()
    content: Optional[str] = None
    if existed:
        content = _read_text(path)
        if content is None:
            return SensorBaseline(
                path=path,
                display_path=raw_path,
                existed=True,
                content=None,
            )
    diagnostics = _collect_diagnostics(path, content or "", config) if existed else []
    test_fingerprint = ""
    if config.test_command:
        test_fingerprint = _run_test_command(config)
    return SensorBaseline(
        path=path,
        display_path=raw_path,
        existed=existed,
        content=content if existed else "",
        diagnostics=diagnostics,
        test_fingerprint=test_fingerprint,
    )


def append_edit_sensor(
    text: str,
    name: str,
    arguments: Dict[str, Any],
    baseline: Optional[SensorBaseline],
) -> str:
    """Append new diagnostics to one successful edit result. Empty when clean."""
    del arguments
    if baseline is None or name not in _EDIT_TOOLS:
        return text
    config = load_sensor_config()
    if not config.enabled:
        return text
    try:
        block = _sensor_block(baseline, config)
    except Exception as exc:
        logger.debug("Sensor check failed for %s: %s", baseline.display_path, exc)
        return text
    if not block:
        return text
    body = (text or "").rstrip()
    if not body:
        return block
    return body + "\n\n" + block


def load_sensor_config(cwd: Optional[str] = None) -> SensorConfig:
    """Load defaults, then workspace ``.clis/sensor.yaml``, then environment."""
    config = SensorConfig()
    root = Path(cwd or workspace_cwd() or ".")
    path = root / ".clis" / "sensor.yaml"
    if path.is_file():
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError) as exc:
            logger.debug("Sensor config unreadable at %s: %s", path, exc)
            data = {}
        if isinstance(data, dict):
            _apply_mapping(config, data)
    enabled = _env_flag("CLIS_SENSOR")
    if enabled is not None:
        config.enabled = enabled
    linter = _env_flag("CLIS_SENSOR_LINTER")
    if linter is not None:
        config.linter = linter
    if "CLIS_SENSOR_TEST" in os.environ:
        config.test_command = os.environ.get("CLIS_SENSOR_TEST", "").strip()
    config.max_items = max(1, int(config.max_items))
    config.max_chars = max(80, int(config.max_chars))
    config.line_chars = max(40, int(config.line_chars))
    return config


def _sensor_block(baseline: SensorBaseline, config: SensorConfig) -> str:
    path = baseline.path
    if not path.is_file():
        return ""
    after = _read_text(path)
    if after is None:
        return ""
    before = baseline.content if baseline.existed else ""
    if baseline.existed and after == before:
        return ""
    if baseline.content is None and baseline.existed:
        return ""
    current = _collect_diagnostics(path, after, config)
    fresh = _new_diagnostics(baseline.diagnostics, current)
    if config.test_command:
        after_test = _run_test_command(config)
        if after_test and after_test != baseline.test_fingerprint:
            fresh.append(
                Diagnostic(
                    checker="test",
                    identity=("test", after_test),
                    text=after_test,
                )
            )
    return format_sensor_block(fresh, config)


def format_sensor_block(diagnostics: Sequence[Diagnostic], config: SensorConfig) -> str:
    """Render a capped ``[sensor]`` section. Empty when there is nothing new."""
    if not diagnostics:
        return ""
    lines = [_SENSOR_HEADER]
    kept = list(diagnostics[: config.max_items])
    omitted = max(0, len(diagnostics) - len(kept))
    for item in kept:
        if item.checker == "test":
            lines.append(_clip_block(item.text, config.max_chars))
        else:
            lines.append(_clip_line(item.text, config.line_chars))
    if omitted:
        lines.append(f"[sensor] {omitted} more finding(s) omitted")
    rendered = "\n".join(lines)
    if len(rendered) > config.max_chars:
        rendered = rendered[: config.max_chars].rstrip() + "\n[sensor] truncated"
    return rendered


def _collect_diagnostics(path: Path, source: str, config: SensorConfig) -> List[Diagnostic]:
    findings: List[Diagnostic] = []
    suffix = path.suffix.lower()
    if suffix in _PYTHON_SUFFIXES:
        findings.extend(_python_syntax(path, source))
    elif suffix in _JSON_SUFFIXES:
        findings.extend(_json_syntax(path, source))
    if findings:
        return findings
    if config.linter and suffix in _LINTER_SUFFIXES and path.is_file():
        findings.extend(_linter_errors(path, config))
    return findings


def _python_syntax(path: Path, source: str) -> List[Diagnostic]:
    try:
        compile(source, str(path), "exec")
    except SyntaxError as exc:
        line = int(exc.lineno or 0)
        message = str(exc.msg or "invalid syntax")
        snippet = (exc.text or "").strip()
        location = f"{path.name}, line {line}" if line else path.name
        text = f"[sensor] python syntax: SyntaxError: {message} ({location})"
        if snippet:
            text += f" | {snippet}"
        return [
            Diagnostic(
                checker="python",
                identity=("python", message, snippet),
                text=text,
            )
        ]
    except Exception as exc:
        logger.debug("Python syntax check skipped for %s: %s", path, exc)
    return []


def _json_syntax(path: Path, source: str) -> List[Diagnostic]:
    try:
        json.loads(source)
    except json.JSONDecodeError as exc:
        text = (
            f"[sensor] json: JSONDecodeError: {exc.msg} "
            f"({path.name}, line {exc.lineno} column {exc.colno})"
        )
        return [
            Diagnostic(
                checker="json",
                identity=("json", str(exc.msg or "")),
                text=text,
            )
        ]
    except Exception as exc:
        logger.debug("JSON check skipped for %s: %s", path, exc)
    return []


def _linter_errors(path: Path, config: SensorConfig) -> List[Diagnostic]:
    from clis.tools.filesystem.read_lints import (
        detect_linter,
        run_linter,
    )

    try:
        linter = detect_linter(path)
    except Exception as exc:
        logger.debug("Linter detection skipped for %s: %s", path, exc)
        return []
    if not linter:
        return []
    try:
        raw = run_linter(
            linter,
            path,
            timeout=config.linter_timeout,
            error_only=True,
            cwd=workspace_cwd(),
        )
    except Exception as exc:
        logger.debug("Linter %s skipped for %s: %s", linter, path, exc)
        return []
    findings: List[Diagnostic] = []
    for item in raw:
        if not _keep_linter_item(linter, item):
            continue
        line = int(item.get("line") or 0)
        column = int(item.get("column") or 0)
        code = str(item.get("code") or "").strip()
        message = str(item.get("message") or "").strip()
        if not message and not code:
            continue
        location = path.name
        if line:
            location += f":{line}"
            if column:
                location += f":{column}"
        label = f"{code} {message}".strip()
        text = f"[sensor] {linter}: {location} {label}".rstrip()
        findings.append(
            Diagnostic(
                checker=linter,
                identity=(linter, code, message),
                text=text,
            )
        )
    return findings


def _keep_linter_item(linter: str, item: Dict[str, Any]) -> bool:
    severity = str(item.get("severity") or "error").strip().lower()
    code = str(item.get("code") or "").strip().upper()
    if linter in {"ruff", "flake8"}:
        return code.startswith(_PYFLAKE_PREFIXES)
    if linter == "pylint":
        return severity in {"error", "fatal"}
    if linter == "eslint":
        return severity == "error"
    return severity in {"error", "fatal"}


def _new_diagnostics(before: Sequence[Diagnostic], after: Sequence[Diagnostic]) -> List[Diagnostic]:
    remaining: Dict[Tuple[str, ...], int] = {}
    for item in before:
        remaining[item.identity] = remaining.get(item.identity, 0) + 1
    fresh: List[Diagnostic] = []
    for item in after:
        count = remaining.get(item.identity, 0)
        if count:
            remaining[item.identity] = count - 1
            continue
        fresh.append(item)
    return fresh


def _run_test_command(config: SensorConfig) -> str:
    command = (config.test_command or "").strip()
    if not command:
        return ""
    try:
        proc = subprocess.run(
            command,
            shell=True,
            cwd=workspace_cwd() or None,
            capture_output=True,
            text=True,
            timeout=config.test_timeout,
        )
    except subprocess.TimeoutExpired:
        return f"[sensor] test: timed out after {int(config.test_timeout)}s: {command}"
    except Exception as exc:
        logger.debug("Sensor test command failed to start: %s", exc)
        return ""
    if proc.returncode == 0:
        return ""
    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    summary = f"[sensor] test: exit {proc.returncode}: {command}"
    if output:
        summary += "\n" + output
    return summary


def _read_text(path: Path) -> Optional[str]:
    try:
        if path.stat().st_size > _MAX_SOURCE_BYTES:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _apply_mapping(config: SensorConfig, data: Dict[str, Any]) -> None:
    if "enabled" in data:
        config.enabled = bool(data.get("enabled"))
    if "linter" in data:
        config.linter = bool(data.get("linter"))
    if "test_command" in data:
        config.test_command = str(data.get("test_command") or "").strip()
    if "max_items" in data:
        config.max_items = int(data.get("max_items") or _DEFAULT_MAX_ITEMS)
    if "max_chars" in data:
        config.max_chars = int(data.get("max_chars") or _DEFAULT_MAX_CHARS)
    if "linter_timeout" in data:
        config.linter_timeout = float(data.get("linter_timeout") or _DEFAULT_LINTER_TIMEOUT)
    if "test_timeout" in data:
        config.test_timeout = float(data.get("test_timeout") or _DEFAULT_TEST_TIMEOUT)


def _env_flag(name: str) -> Optional[bool]:
    if name not in os.environ:
        return None
    raw = os.environ.get(name, "").strip().lower()
    if raw in _FALSE:
        return False
    if raw in _TRUE or raw == "":
        return True
    return True


def _clip_line(text: str, limit: int) -> str:
    value = " ".join((text or "").split())
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def _clip_block(text: str, limit: int) -> str:
    value = (text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"
