"""
Read lints tool - read linter errors from various linters.
"""

import json
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from clis.tools.base import Tool, ToolResult
from clis.tools.workspace import resolve_path
from clis.utils.logger import get_logger

logger = get_logger(__name__)

_AVAILABLE: Dict[str, bool] = {}
_ERROR_ONLY_SELECT = "F,E9"


class ReadLintsTool(Tool):
    """Read linter errors from various linters (flake8, pylint, eslint, etc.)."""

    @property
    def name(self) -> str:
        return "read_lints"

    @property
    def description(self) -> str:
        return (
            "Read linter errors from code files. Supports Python (flake8, pylint, ruff), "
            "JavaScript/TypeScript (eslint), and auto-detection based on file type. "
            "Returns formatted error messages with file paths, line numbers, and descriptions."
        )

    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "File or directory path to check (default: current directory)",
                    "default": ".",
                },
                "linter": {
                    "type": "string",
                    "description": "Linter to use: 'auto', 'flake8', 'pylint', 'ruff', 'eslint' (default: auto)",
                    "default": "auto",
                    "enum": ["auto", "flake8", "pylint", "ruff", "eslint"],
                },
                "max_errors": {
                    "type": "integer",
                    "description": "Maximum number of errors to return (default: 50)",
                    "default": 50,
                },
            },
            "required": [],
        }

    @property
    def is_readonly(self) -> bool:
        return True  # Read-only operation

    def execute(self, path: str = ".", linter: str = "auto", max_errors: int = 50) -> ToolResult:
        """
        Execute linter and read errors.

        Args:
            path: Path to check
            linter: Linter to use
            max_errors: Maximum errors to return

        Returns:
            ToolResult with linter errors
        """
        try:
            path_obj = resolve_path(path)

            if not path_obj.exists():
                return ToolResult(success=False, output="", error=f"Path does not exist: {path}")

            # Auto-detect linter if needed
            if linter == "auto":
                linter = self._detect_linter(path_obj)
                if not linter:
                    return ToolResult(
                        success=False,
                        output="",
                        error="Could not auto-detect linter. Please specify linter explicitly.",
                    )

            # Check if linter is available
            if not self._is_linter_available(linter):
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Linter '{linter}' is not installed. Please install it first.",
                )

            # Run linter
            errors = self._run_linter(linter, path_obj)

            # Limit errors
            if len(errors) > max_errors:
                errors = errors[:max_errors]
                truncated = True
            else:
                truncated = False

            # Format output
            if not errors:
                output = f"✓ No linter errors found using {linter}\n"
                output += f"Checked: {path}"
            else:
                output = f"Found {len(errors)} linter error(s) using {linter}:\n\n"
                output += self._format_errors(errors)

                if truncated:
                    output += (
                        f"\n\n(Results limited to {max_errors} errors. "
                        "Use max_errors parameter to see more.)"
                    )

            return ToolResult(
                success=True,
                output=output,
                metadata={
                    "linter": linter,
                    "error_count": len(errors),
                    "errors": errors,
                    "truncated": truncated,
                },
            )

        except Exception as e:
            logger.error(f"Error reading lints: {e}")
            return ToolResult(success=False, output="", error=f"Error reading lints: {str(e)}")

    def _detect_linter(self, path: Path) -> Optional[str]:
        return detect_linter(path)

    def _is_linter_available(self, linter: str) -> bool:
        return is_linter_available(linter)

    def _run_linter(self, linter: str, path: Path) -> List[Dict[str, Any]]:
        return run_linter(linter, path)

    def _run_flake8(self, path: Path) -> List[Dict[str, Any]]:
        return run_flake8(path)

    def _run_pylint(self, path: Path) -> List[Dict[str, Any]]:
        return run_pylint(path)

    def _run_ruff(self, path: Path) -> List[Dict[str, Any]]:
        return run_ruff(path)

    def _run_eslint(self, path: Path) -> List[Dict[str, Any]]:
        return run_eslint(path)

    def _format_errors(self, errors: List[Dict[str, Any]]) -> str:
        """
        Format errors for display.

        Args:
            errors: List of error dictionaries

        Returns:
            Formatted string
        """
        output = []
        current_file = None

        for error in errors:
            file_path = error.get("file", "")

            # Print file header if changed
            if file_path != current_file:
                if current_file is not None:
                    output.append("")
                output.append(f"=== {file_path} ===")
                current_file = file_path

            # Format error line
            line = error.get("line", 0)
            column = error.get("column", 0)
            code = error.get("code", "")
            message = error.get("message", "")
            severity = error.get("severity", "error")

            # Severity icon
            icon = "❌" if severity == "error" else "⚠️"

            # Build error line
            error_line = f"{icon} Line {line}"
            if column:
                error_line += f":{column}"
            if code:
                error_line += f" [{code}]"
            error_line += f" {message}"

            output.append(error_line)

        return "\n".join(output)


def detect_linter(path: Path) -> Optional[str]:
    """Auto-detect an available linter for one file or directory."""
    if path.is_file():
        suffix = path.suffix.lower()
        if suffix == ".py":
            if is_linter_available("ruff"):
                return "ruff"
            if is_linter_available("flake8"):
                return "flake8"
            if is_linter_available("pylint"):
                return "pylint"
        elif suffix in [".js", ".jsx", ".ts", ".tsx"]:
            if is_linter_available("eslint"):
                return "eslint"
        return None
    if (path / "setup.py").exists() or (path / "pyproject.toml").exists():
        if is_linter_available("ruff"):
            return "ruff"
        if is_linter_available("flake8"):
            return "flake8"
    elif (path / "package.json").exists():
        if is_linter_available("eslint"):
            return "eslint"
    return None


def is_linter_available(linter: str) -> bool:
    """Return True when ``linter --version`` succeeds."""
    cached = _AVAILABLE.get(linter)
    if cached is not None:
        return cached
    try:
        result = subprocess.run(
            [linter, "--version"],
            capture_output=True,
            timeout=5,
        )
        available = result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, PermissionError):
        available = False
    _AVAILABLE[linter] = available
    return available


def run_linter(
    linter: str,
    path: Path,
    timeout: float = 30,
    error_only: bool = False,
    cwd: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run one linter and return parsed findings."""
    if linter == "flake8":
        return run_flake8(path, timeout=timeout, error_only=error_only, cwd=cwd)
    if linter == "pylint":
        return run_pylint(path, timeout=timeout, cwd=cwd)
    if linter == "ruff":
        return run_ruff(path, timeout=timeout, error_only=error_only, cwd=cwd)
    if linter == "eslint":
        return run_eslint(path, timeout=timeout, cwd=cwd)
    return []


def run_flake8(
    path: Path,
    timeout: float = 30,
    error_only: bool = False,
    cwd: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run flake8 and parse output."""
    command = ["flake8", "--format=json"]
    if error_only:
        command.extend(["--select", _ERROR_ONLY_SELECT])
    command.append(str(path))
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )

        # flake8 with json format (requires flake8-json plugin)
        # If not available, fall back to default format
        if result.stdout and result.stdout.startswith("["):
            try:
                data = json.loads(result.stdout)
                errors = []
                for item in data:
                    errors.append(
                        {
                            "file": item.get("filename", ""),
                            "line": item.get("line_number", 0),
                            "column": item.get("column_number", 0),
                            "code": item.get("code", ""),
                            "message": item.get("text", ""),
                            "severity": "error",
                        }
                    )
                return errors
            except json.JSONDecodeError:
                pass

        # Fall back to parsing default format
        # Format: path:line:column: code message
        errors = []
        for line in result.stdout.splitlines():
            if not line.strip():
                continue
            parts = line.split(":", 3)
            if len(parts) >= 4:
                message = parts[3].strip()
                code = message.split(" ", 1)[0] if message else ""
                errors.append(
                    {
                        "file": parts[0].strip(),
                        "line": int(parts[1].strip()) if parts[1].strip().isdigit() else 0,
                        "column": int(parts[2].strip()) if parts[2].strip().isdigit() else 0,
                        "code": code if code[:1].isalpha() else "",
                        "message": message,
                        "severity": "error",
                    }
                )
        return errors

    except Exception as e:
        logger.error(f"Error running flake8: {e}")
        return []


def run_pylint(
    path: Path,
    timeout: float = 30,
    cwd: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run pylint and parse output."""
    try:
        result = subprocess.run(
            ["pylint", "--output-format=json", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )

        if result.stdout:
            try:
                data = json.loads(result.stdout)
                errors = []
                for item in data:
                    errors.append(
                        {
                            "file": item.get("path", ""),
                            "line": item.get("line", 0),
                            "column": item.get("column", 0),
                            "code": item.get("message-id", ""),
                            "message": item.get("message", ""),
                            "severity": item.get("type", "error"),
                        }
                    )
                return errors
            except json.JSONDecodeError:
                pass

        return []

    except Exception as e:
        logger.error(f"Error running pylint: {e}")
        return []


def run_ruff(
    path: Path,
    timeout: float = 30,
    error_only: bool = False,
    cwd: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run ruff and parse output."""
    command = ["ruff", "check", "--output-format=json"]
    if error_only:
        command.extend(["--select", _ERROR_ONLY_SELECT])
    command.append(str(path))
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )

        if result.stdout:
            try:
                data = json.loads(result.stdout)
                errors = []
                for item in data:
                    location = item.get("location") or {}
                    errors.append(
                        {
                            "file": item.get("filename", ""),
                            "line": location.get("row", 0),
                            "column": location.get("column", 0),
                            "code": item.get("code", ""),
                            "message": item.get("message", ""),
                            "severity": "error",
                        }
                    )
                return errors
            except json.JSONDecodeError:
                pass

        return []

    except Exception as e:
        logger.error(f"Error running ruff: {e}")
        return []


def run_eslint(
    path: Path,
    timeout: float = 30,
    cwd: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Run eslint and parse output."""
    try:
        result = subprocess.run(
            ["eslint", "--format=json", str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
        )

        if result.stdout:
            try:
                data = json.loads(result.stdout)
                errors = []
                for file_result in data:
                    for message in file_result.get("messages", []):
                        errors.append(
                            {
                                "file": file_result.get("filePath", ""),
                                "line": message.get("line", 0),
                                "column": message.get("column", 0),
                                "code": message.get("ruleId", ""),
                                "message": message.get("message", ""),
                                "severity": "error" if message.get("severity") == 2 else "warning",
                            }
                        )
                return errors
            except json.JSONDecodeError:
                pass

        return []

    except Exception as e:
        logger.error(f"Error running eslint: {e}")
        return []
