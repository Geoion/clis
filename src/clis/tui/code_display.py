"""Format and highlight code shown in the TUI transcript."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Sequence

from rich.style import Style
from rich.syntax import Syntax
from rich.text import Text

from clis.tui.theme import detect_appearance

_TOOL_HEADER = re.compile(r"^\[tool [^\]]+\][^\n]*(?:\n|$)")
_GREP_LINE = re.compile(r"^([ →]\s*\d+\s*\|\s?)(.*)$")
_SOURCE_SUFFIXES = (
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".rs",
    ".go",
    ".java",
    ".kt",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".cs",
    ".rb",
    ".php",
    ".swift",
    ".sh",
    ".bash",
    ".zsh",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
    ".xml",
    ".html",
    ".css",
    ".scss",
    ".sql",
    ".md",
)
_LINENO = Style(dim=True)
_DIFF_ADD = Style(color="green")
_DIFF_DEL = Style(color="red")


def code_theme() -> str:
    """Pygments theme that follows a light or dark terminal."""
    return "ansi_light" if detect_appearance() == "light" else "ansi_dark"


def markdown_code_theme() -> str:
    """Theme for fenced blocks in assistant markdown."""
    return "ansi_light" if detect_appearance() == "light" else "monokai"


def strip_tool_header(output: str) -> str:
    """Drop the stored ``[tool name]`` evidence header from a TUI card."""
    text = output or ""
    match = _TOOL_HEADER.match(text)
    if match:
        return text[match.end() :]
    return text


def language_for_path(path: str) -> str:
    """Return a lexer alias for ``path``, or empty when unknown."""
    return _suffix_language(path)


def _suffix_language(path: str) -> str:
    lower = path.lower()
    mapping = {
        ".py": "python",
        ".pyi": "python",
        ".js": "javascript",
        ".jsx": "javascript",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".rs": "rust",
        ".go": "go",
        ".java": "java",
        ".kt": "kotlin",
        ".c": "c",
        ".h": "c",
        ".cc": "cpp",
        ".cpp": "cpp",
        ".hpp": "cpp",
        ".cs": "csharp",
        ".rb": "ruby",
        ".php": "php",
        ".swift": "swift",
        ".json": "json",
        ".yml": "yaml",
        ".yaml": "yaml",
        ".toml": "toml",
        ".xml": "xml",
        ".html": "html",
        ".css": "css",
        ".scss": "scss",
        ".sql": "sql",
        ".sh": "bash",
        ".bash": "bash",
        ".zsh": "bash",
        ".md": "markdown",
    }
    for suffix, language in mapping.items():
        if lower.endswith(suffix):
            return language
    return ""


def looks_like_source(path: str) -> bool:
    """True when the path suffix is a known source or markup file."""
    lower = (path or "").lower()
    return any(lower.endswith(suffix) for suffix in _SOURCE_SUFFIXES)


def pretty_json(text: str) -> Optional[str]:
    """Indent JSON when the whole snippet parses. Otherwise return None."""
    raw = (text or "").strip()
    if not raw or raw[0] not in "{[":
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return json.dumps(parsed, indent=2, ensure_ascii=False)


def highlight_code(code: str, language: str = "", path: str = "") -> List[Text]:
    """Split ``code`` into highlighted lines, keeping blank lines."""
    source = (code or "").expandtabs(4)
    lexer = language or language_for_path(path) or "text"
    try:
        rendered = Syntax(
            source,
            lexer,
            theme=code_theme(),
            background_color="default",
        ).highlight(source)
    except Exception:
        rendered = Text(source)
    lines = list(rendered.split("\n", allow_blank=True))
    plain_lines = source.splitlines()
    if lines and lines[-1].plain == "" and len(lines) == len(plain_lines) + 1:
        lines.pop()
    if not plain_lines:
        return []
    if len(lines) != len(plain_lines):
        return [Text(line) for line in plain_lines]
    return lines


def number_lines(lines: Sequence[Text]) -> List[Text]:
    """Prefix code lines with dim 1-based numbers."""
    width = max(1, len(str(len(lines) or 1)))
    numbered: List[Text] = []
    for index, line in enumerate(lines, 1):
        row = Text()
        row.append(f"{index:>{width}} │ ", style=_LINENO)
        row.append_text(line)
        numbered.append(row)
    return numbered


def highlight_grep_lines(output: str, path: str = "") -> List[Text]:
    """Highlight the code half of grep hit lines."""
    rows: List[Text] = []
    current_path = path
    for raw in (output or "").splitlines():
        line = raw.expandtabs(4)
        if line.startswith("=== ") and line.endswith(" ==="):
            current_path = line[4:-4].strip()
            rows.append(Text(line, style=Style(bold=True)))
            continue
        match = _GREP_LINE.match(line)
        if not match:
            rows.append(Text(line))
            continue
        prefix, code = match.group(1), match.group(2)
        language = language_for_path(current_path)
        highlighted = highlight_code(code, language=language, path=current_path)
        row = Text()
        row.append(prefix, style=_LINENO)
        if highlighted:
            row.append_text(highlighted[0])
        else:
            row.append(code)
        rows.append(row)
    return rows


def _diff_or_plain(line: str) -> Text:
    expanded = line.expandtabs(4)
    if expanded.startswith("+") and not expanded.startswith("+++"):
        return Text(expanded, style=_DIFF_ADD)
    if expanded.startswith("-") and not expanded.startswith("---"):
        return Text(expanded, style=_DIFF_DEL)
    return Text(expanded)


def format_tool_output(
    name: str,
    args: Optional[Dict[str, Any]],
    output: str,
    *,
    success: bool,
) -> List[Text]:
    """Turn a tool result into display lines with highlighting and preserved layout."""
    args = args or {}
    text = strip_tool_header(output or "").replace("\r\n", "\n").replace("\r", "\n")
    path = str(args.get("path") or args.get("file") or "")
    tool = name or ""

    if success and tool == "read_file":
        pretty = pretty_json(text) if path.lower().endswith(".json") else None
        source = pretty if pretty is not None else text
        language = language_for_path(path)
        if pretty is not None:
            language = "json"
        lines = highlight_code(source, language=language, path=path)
        if looks_like_source(path) or pretty is not None:
            return number_lines(lines)
        return lines

    if success and tool == "grep":
        return highlight_grep_lines(text, path=path)

    pretty = pretty_json(text) if success else None
    if pretty is not None:
        return highlight_code(pretty, language="json")

    return [_diff_or_plain(line) for line in text.splitlines()]
