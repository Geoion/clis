"""
Edit file tool - precise file editing using diff mode.
"""

import difflib
from typing import Any, Dict, List, Optional, Tuple

from clis.tools.base import Tool, ToolResult
from clis.tools.workspace import resolve_path
from clis.utils.logger import get_logger

logger = get_logger(__name__)


class EditFileTool(Tool):
    """Edit file using diff mode for precise modifications."""
    
    @property
    def name(self) -> str:
        return "edit_file"
    
    @property
    def description(self) -> str:
        return (
            "Replace one exact old_content span with new_content. "
            "The span must match once, including whitespace. "
            "To insert or delete lines, include the surrounding lines in old_content."
        )
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the file to edit"
                },
                "old_content": {
                    "type": "string",
                    "description": "Content to replace (must be unique in the file)"
                },
                "new_content": {
                    "type": "string",
                    "description": "New content to insert"
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "Preview changes without actually modifying the file (default: false)",
                    "default": False
                }
            },
            "required": ["path", "old_content", "new_content"]
        }
    
    @property
    def is_readonly(self) -> bool:
        return False  # This is a write operation
    
    @property
    def risk_score(self) -> int:
        """Edit file is medium risk - modifies files."""
        return 50
    
    @property
    def requires_confirmation(self) -> bool:
        """Edit file requires confirmation as it modifies files."""
        return True
    
    def execute(self, path: str, old_content: str, new_content: str, dry_run: bool = False) -> ToolResult:
        """
        Execute file edit using diff mode.
        
        Args:
            path: Path to the file
            old_content: Content to replace (must be unique)
            new_content: New content to insert
            dry_run: Preview changes without modifying the file
            
        Returns:
            ToolResult with success status and diff output
        """
        try:
            path_obj = resolve_path(path)
            
            # Check if file exists
            if not path_obj.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"File does not exist: {path}"
                )
            
            if not path_obj.is_file():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path is not a file: {path}"
                )
            
            # Read current content
            try:
                with open(path_obj, 'r', encoding='utf-8') as f:
                    original_content = f.read()
            except UnicodeDecodeError:
                return ToolResult(
                    success=False,
                    output="",
                    error=f"File is not a text file or uses unsupported encoding: {path}"
                )
            
            if old_content == "":
                return ToolResult(
                    success=False,
                    output="",
                    error="old_content is empty. Include the exact lines to replace.",
                )

            matched, aligned = _resolve_span(original_content, old_content)
            if matched is None:
                if aligned == "ambiguous":
                    lines = _occurrence_lines(original_content, old_content)
                    shown = ", ".join(str(number) for number in lines[:8])
                    extra = f" Lines: {shown}." if shown else ""
                    return ToolResult(
                        success=False,
                        output="",
                        error=(
                            f"Old content appears more than once in {path}."
                            f"{extra} Include more context to make it unique."
                        ),
                    )
                if aligned == "whitespace":
                    return ToolResult(
                        success=False,
                        output="",
                        error=(
                            f"Old content in {path} differs only by whitespace, "
                            "and that looser span is not unique."
                        ),
                    )
                hint = _locate_hint(original_content, old_content)
                return ToolResult(
                    success=False,
                    output="",
                    error=(
                        f"Old content not found in {path}. "
                        "It must match exactly, including whitespace."
                        + hint
                    ),
                )

            new_file_content = original_content.replace(matched, new_content, 1)
            whitespace_aligned = aligned == "aligned"
            
            # Check if anything actually changed
            if new_file_content == original_content:
                return ToolResult(
                    success=True,
                    output="No changes made (old_content and new_content are identical)",
                    metadata={"changed": False, "dry_run": dry_run}
                )
            
            diff_output = _compact_diff(original_content, new_file_content, path)
            
            # Count changes
            lines_added = new_file_content.count('\n') - original_content.count('\n')
            if lines_added == 0:
                # Same number of lines, count actual changes
                lines_added = sum(1 for old, new in zip(original_content.splitlines(), new_file_content.splitlines()) if old != new)
                lines_removed = lines_added
            else:
                lines_removed = abs(min(0, lines_added))
                lines_added = max(0, lines_added)
            
            # Build output message
            if dry_run:
                output = f"DRY RUN - Preview of changes to: {path}\n\n"
                output += "Warning: File will NOT be modified (dry_run=true)\n\n"
            else:
                # Write new content (only if not dry run)
                with open(path_obj, 'w', encoding='utf-8') as f:
                    f.write(new_file_content)
                
                output = f"File edited successfully: {path}\n\n"
            
            if whitespace_aligned:
                output += "Whitespace was aligned to the unique matching span.\n\n"
            output += f"Changes: +{lines_added} -{lines_removed} lines\n\n"
            output += diff_output
            
            return ToolResult(
                success=True,
                output=output,
                metadata={
                    "path": str(path_obj),
                    "lines_added": lines_added,
                    "lines_removed": lines_removed,
                    "changed": True,
                    "dry_run": dry_run
                }
            )
        
        except PermissionError:
            return ToolResult(
                success=False,
                output="",
                error=f"Permission denied: {path}"
            )
        except Exception as e:
            logger.error(f"Error editing file: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error editing file: {str(e)}"
            )
    
def _normalize_ws(text: str) -> str:
    unified = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in unified.split("\n")).strip("\n")


def _occurrence_lines(original: str, needle: str) -> List[int]:
    lines: List[int] = []
    start = 0
    while needle:
        index = original.find(needle, start)
        if index < 0:
            break
        lines.append(original.count("\n", 0, index) + 1)
        start = index + max(1, len(needle))
    return lines


def _resolve_span(original: str, old_content: str) -> Tuple[Optional[str], str]:
    """Prefer the native matcher, then fall back to the Python scan."""
    from clis.native import match_span as native_match_span

    native = native_match_span(original, old_content)
    if native is not None and native.get("status"):
        span = native.get("span")
        return (str(span) if span is not None else None), str(native["status"])
    return _match_span(original, old_content)


def _match_span(original: str, old_content: str) -> Tuple[Optional[str], str]:
    """Return the span to replace and how it was found."""
    count = original.count(old_content)
    if count == 1:
        return old_content, "exact"
    if count > 1:
        return None, "ambiguous"
    target = _normalize_ws(old_content)
    if not target:
        return None, "missing"
    original_lines = original.splitlines(keepends=True)
    needle_lines = old_content.splitlines()
    width = max(1, len(needle_lines))
    hits: List[str] = []
    for index in range(0, max(0, len(original_lines) - width + 1)):
        chunk = "".join(original_lines[index : index + width])
        if _normalize_ws(chunk) == target:
            hits.append(chunk)
    if len(hits) == 1:
        return hits[0], "aligned"
    if len(hits) > 1:
        return None, "whitespace"
    return None, "missing"


def _locate_hint(original: str, old_content: str) -> str:
    """Point at a nearby line when the span missed because of whitespace."""
    tokens = [part for part in old_content.split() if len(part) >= 4]
    if not tokens:
        return ""
    token = tokens[0]
    lines = [index for index, line in enumerate(original.splitlines(), 1) if token in line]
    if not lines:
        return ""
    if len(lines) == 1:
        return f" A line containing {token} is at line {lines[0]}."
    shown = ", ".join(str(number) for number in lines[:3])
    return f" Lines containing {token} include {shown}. Include more surrounding context."


def _compact_diff(original: str, modified: str, filepath: str) -> str:
    """Unified diff with two lines of context, capped so it does not refill the prompt."""
    chunks = difflib.unified_diff(
        original.splitlines(keepends=True),
        modified.splitlines(keepends=True),
        fromfile=f"a/{filepath}",
        tofile=f"b/{filepath}",
        n=2,
    )
    text = "".join(chunks).rstrip()
    if not text:
        return "No line-based differences found"
    if len(text) > 2000:
        return text[:2000].rstrip() + "\n... diff truncated"
    return text
