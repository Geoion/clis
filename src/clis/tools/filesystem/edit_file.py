"""
Edit file tool - precise file editing using diff mode.
"""

import difflib
from pathlib import Path
from typing import Any, Dict

from clis.tools.base import Tool, ToolResult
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
            path_obj = Path(path).expanduser()
            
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

            # Check if old_content exists
            if old_content not in original_content:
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
            
            # Check uniqueness
            occurrences = original_content.count(old_content)
            if occurrences > 1:
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Old content appears {occurrences} times in the file. It must be unique for safe editing. Please include more context to make it unique."
                )
            
            # Perform replacement
            new_file_content = original_content.replace(old_content, new_content, 1)
            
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
