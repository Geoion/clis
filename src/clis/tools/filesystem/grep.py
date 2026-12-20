"""
Grep tool - enhanced code search with regex support.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Pattern, Sequence, Tuple

from clis.tools.base import Tool, ToolResult
from clis.utils.logger import get_logger

logger = get_logger(__name__)


def _display_path(path: Path, cwd: Path) -> str:
    try:
        return str(path.relative_to(cwd))
    except ValueError:
        return str(path)


def _read_text(path: Path) -> Optional[str]:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _scan_file(
    path: Path,
    compiled: Pattern[str],
    context_lines: int,
    cwd: Path,
    limit: int,
) -> List[Dict[str, Any]]:
    text = _read_text(path)
    if text is None or limit <= 0:
        return []
    lines = text.splitlines()
    display = _display_path(path, cwd)
    hits: List[Dict[str, Any]] = []
    for line_num, line in enumerate(lines, 1):
        if not compiled.search(line):
            continue
        context_before = []
        context_after = []
        if context_lines > 0:
            start_idx = max(0, line_num - context_lines - 1)
            end_idx = min(len(lines), line_num + context_lines)
            context_before = [(i + 1, lines[i]) for i in range(start_idx, line_num - 1)]
            context_after = [(i + 1, lines[i]) for i in range(line_num, end_idx)]
        hits.append(
            {
                "file": display,
                "line": line_num,
                "content": line,
                "context_before": context_before,
                "context_after": context_after,
            }
        )
        if len(hits) >= limit:
            break
    return hits


def _search_python(
    files: Sequence[Path],
    compiled: Pattern[str],
    max_results: int,
    context_lines: int,
) -> Tuple[List[Dict[str, Any]], int]:
    from clis.tools.workspace import workspace_cwd

    cwd = Path(workspace_cwd())
    results: List[Dict[str, Any]] = []
    files_searched = 0
    workers = min(8, os.cpu_count() or 1)
    if workers <= 1 or len(files) < 32:
        for path in files:
            if len(results) >= max_results:
                break
            files_searched += 1
            room = max_results - len(results)
            results.extend(_scan_file(path, compiled, context_lines, cwd, room))
        return results, files_searched

    batch = workers * 8
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(files), batch):
            if len(results) >= max_results:
                break
            chunk = files[start : start + batch]
            scanned = list(
                pool.map(
                    lambda path: _scan_file(path, compiled, context_lines, cwd, max_results),
                    chunk,
                )
            )
            files_searched += len(chunk)
            for hits in scanned:
                room = max_results - len(results)
                if room <= 0:
                    break
                results.extend(hits[:room])
    return results, files_searched


def render_grep_matches(
    pattern: str,
    path: str,
    results: List[Dict[str, Any]],
    files_searched: int,
    max_results: int,
) -> ToolResult:
    """Format structured matches the way GrepTool always has."""
    if not results:
        output = f"No matches found for pattern '{pattern}'\n"
        output += f"Searched {files_searched} files in {path}"
    else:
        output = f"Found {len(results)} match(es) in {files_searched} file(s):\n\n"
        current_file = None
        for result in results:
            if result["file"] != current_file:
                if current_file is not None:
                    output += "\n"
                output += f"=== {result['file']} ===\n"
                current_file = result["file"]
            for ctx_line_num, ctx_content in result["context_before"]:
                output += f"  {ctx_line_num:4d} | {ctx_content}\n"
            output += f"→ {result['line']:4d} | {result['content']}\n"
            for ctx_line_num, ctx_content in result["context_after"]:
                output += f"  {ctx_line_num:4d} | {ctx_content}\n"
        if len(results) >= max_results:
            output += f"\n(Results limited to {max_results}. Use max_results parameter to see more.)"
    return ToolResult(
        success=True,
        output=output,
        metadata={
            "count": len(results),
            "files_searched": files_searched,
            "results": results,
        },
    )


class GrepTool(Tool):
    """Enhanced code search tool with regex support."""
    
    @property
    def name(self) -> str:
        return "grep"
    
    @property
    def description(self) -> str:
        return (
            "Search files for a literal string, or a regex when regex is true. "
            "Use file_pattern such as *.py to limit the search."
        )
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Search pattern (literal or regex)"
                },
                "path": {
                    "type": "string",
                    "description": "Path to search in (file or directory, default: current directory)",
                    "default": "."
                },
                "regex": {
                    "type": "boolean",
                    "description": "Whether to use regex pattern matching (default: false)",
                    "default": False
                },
                "ignore_case": {
                    "type": "boolean",
                    "description": "Whether to ignore case (default: false)",
                    "default": False
                },
                "file_pattern": {
                    "type": "string",
                    "description": "File pattern to filter. Supports: single pattern ('*.py'), comma-separated ('*.py,*.js'), or brace expansion ('*.{py,js,ts}'). Default: '*'",
                    "default": "*"
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default: 100)",
                    "default": 100
                },
                "context_lines": {
                    "type": "integer",
                    "description": "Number of context lines to show before and after match (default: 0)",
                    "default": 0
                }
            },
            "required": ["pattern"]
        }
    
    @property
    def is_readonly(self) -> bool:
        return True  # Read-only operation
    
    def execute(
        self,
        pattern: str,
        path: str = ".",
        regex: bool = False,
        ignore_case: bool = False,
        file_pattern: str = "*",
        max_results: int = 100,
        context_lines: int = 0
    ) -> ToolResult:
        """
        Execute grep search.
        
        Args:
            pattern: Search pattern
            path: Path to search in
            regex: Use regex pattern matching
            ignore_case: Ignore case
            file_pattern: File pattern filter
            max_results: Maximum results
            context_lines: Context lines to show
            
        Returns:
            ToolResult with search results
        """
        try:
            from clis.tools.workspace import resolve_path

            path_obj = resolve_path(path)
            
            if not path_obj.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path does not exist: {path}"
                )

            from clis.native import grep_search

            native = grep_search(
                pattern=pattern,
                path=str(path_obj),
                regex=regex,
                ignore_case=ignore_case,
                file_pattern=file_pattern,
                max_results=max_results,
                context_lines=context_lines,
            )
            if native is not None and not native.get("fallback"):
                if native.get("error"):
                    return ToolResult(success=False, output="", error=str(native["error"]))
                return render_grep_matches(
                    pattern,
                    path,
                    list(native.get("results") or []),
                    int(native.get("files_searched") or 0),
                    max_results,
                )

            # Compile pattern
            flags = re.IGNORECASE if ignore_case else 0
            try:
                if regex:
                    compiled_pattern = re.compile(pattern, flags)
                else:
                    # Escape special regex characters for literal search
                    compiled_pattern = re.compile(re.escape(pattern), flags)
            except re.error as e:
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Invalid regex pattern: {e}"
                )
            
            from clis.tools.filesystem.walk import iter_files

            if path_obj.is_file():
                files_to_search = [path_obj]
            else:
                files_to_search = list(iter_files(path_obj, file_pattern, recursive=True))

            results, files_searched = _search_python(
                files_to_search,
                compiled_pattern,
                max_results,
                context_lines,
            )
            return render_grep_matches(pattern, path, results, files_searched, max_results)
        
        except Exception as e:
            logger.error(f"Error during grep: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error during search: {str(e)}"
            )
