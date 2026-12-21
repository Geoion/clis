"""
Search files tool - search for text patterns in files.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from clis.tools.base import Tool, ToolResult
from clis.tools.workspace import resolve_path
from clis.utils.logger import get_logger

logger = get_logger(__name__)


def _format_search(results: List) -> ToolResult:
    """Render native matches as path:line:text lines."""
    if not results:
        return ToolResult(success=True, output="No matches found", metadata={"matches": 0})
    lines = [f"{item['file']}:{item['line']}:{item['content']}" for item in results]
    return ToolResult(
        success=True,
        output="\n".join(lines),
        metadata={"matches": len(lines)},
    )


class SearchFilesTool(Tool):
    """Search for text patterns in files."""
    
    @property
    def name(self) -> str:
        return "search_files"
    
    @property
    def description(self) -> str:
        return (
            "Search for text patterns in files (basic search, no regex control). "
            "Use grep tool for advanced regex features."
        )
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "pattern": {
                    "type": "string",
                    "description": "Search pattern (literal text, treated as regex by ripgrep/grep backend but no regex mode control)"
                },
                "path": {
                    "type": "string",
                    "default": ".",
                    "description": "Directory to search in"
                },
                "file_pattern": {
                    "type": "string",
                    "description": "File pattern to search (e.g., '*.py', '*.js')"
                },
                "case_sensitive": {
                    "type": "boolean",
                    "default": True,
                    "description": "Case sensitive search"
                },
                "max_results": {
                    "type": "integer",
                    "default": 100,
                    "description": "Maximum number of results"
                }
            },
            "required": ["pattern"]
        }
    
    def execute(self, pattern: str, path: str = ".", 
                file_pattern: Optional[str] = None, case_sensitive: bool = True,
                max_results: int = 100) -> ToolResult:
        """Execute search."""
        try:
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
                regex=True,
                ignore_case=not case_sensitive,
                file_pattern=file_pattern or "*",
                max_results=max_results,
                context_lines=0,
            )
            if native is not None and not native.get("fallback"):
                if native.get("error"):
                    return ToolResult(success=False, output="", error=str(native["error"]))
                return _format_search(list(native.get("results") or []))
            return self._search_with_python(
                pattern, str(path_obj), file_pattern, case_sensitive, max_results
            )
        
        except Exception as e:
            logger.error(f"Error searching files: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error searching files: {str(e)}"
            )
    
    def _search_with_python(self, pattern: str, path: str, file_pattern: Optional[str],
                            case_sensitive: bool, max_results: int) -> ToolResult:
        """Search using Python (fallback for Windows)."""
        matches = []
        pattern_re = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        
        from clis.tools.filesystem.grep import _read_text
        from clis.tools.filesystem.walk import iter_files

        path_obj = resolve_path(path)
        files = [path_obj] if path_obj.is_file() else iter_files(path_obj, file_pattern or "*", True)

        for file_path in files:
            text = _read_text(file_path)
            if text is None:
                continue
            for line_no, line in enumerate(text.splitlines(), 1):
                if pattern_re.search(line):
                    matches.append(f"{file_path}:{line_no}:{line.rstrip()}")
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break
        
        if matches:
            return ToolResult(
                success=True,
                output='\n'.join(matches),
                metadata={"matches": len(matches)}
            )
        else:
            return ToolResult(
                success=True,
                output="No matches found",
                metadata={"matches": 0}
            )
