"""
Built-in tools for CLIS.
"""

import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

from clis.config.context_budget import CHARS_PER_TOKEN, QUALITY_FILE_TOKENS
from clis.tools.base import Tool, ToolResult
from clis.tools.workspace import (
    artifact_id_from_path,
    read_artifact,
    resolve_path,
    turn_cancelled,
)
from clis.utils.logger import get_logger

DEFAULT_COMMAND_TIMEOUT = 120
MAX_COMMAND_TIMEOUT = 600
_DEFAULT_READ_LINES = 400

logger = get_logger(__name__)


def _clamp_timeout(timeout: int) -> int:
    try:
        value = int(timeout)
    except (TypeError, ValueError):
        value = DEFAULT_COMMAND_TIMEOUT
    if value <= 0:
        value = DEFAULT_COMMAND_TIMEOUT
    return min(value, MAX_COMMAND_TIMEOUT)


def _kill_group(proc: subprocess.Popen) -> None:
    """Stop a command and its children."""
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        proc.terminate()
    try:
        proc.wait(timeout=0.4)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        proc.kill()
    try:
        proc.wait(timeout=0.4)
    except subprocess.TimeoutExpired:
        pass


class ListFilesTool(Tool):
    """List files in a directory."""
    
    @property
    def name(self) -> str:
        return "list_files"
    
    @property
    def description(self) -> str:
        return (
            "List file names in a directory. pattern filters names, such as *.py. "
            "Set recursive to walk subdirectories. Hidden, gitignored, symlink, and dependency paths are skipped. "
            "Long listings are capped."
        )
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path to list (default: current directory)",
                    "default": "."
                },
                "pattern": {
                    "type": "string",
                    "description": "File pattern to filter (e.g., '*.py', '*.md')",
                    "default": "*"
                },
                "recursive": {
                    "type": "boolean",
                    "description": "Whether to list files recursively",
                    "default": False
                }
            },
            "required": []
        }
    
    def execute(self, path: str = ".", pattern: str = "*", recursive: bool = False) -> ToolResult:
        """Execute list files."""
        try:
            path_obj = resolve_path(path)

            if not path_obj.exists():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path does not exist: {path}"
                )

            if not path_obj.is_dir():
                return ToolResult(
                    success=False,
                    output="",
                    error=f"Path is not a directory: {path}"
                )

            from clis.native import list_files as native_list_files
            from clis.tools.filesystem.walk import (
                LIST_FILE_LIMIT,
                list_relative,
                render_file_list,
            )

            native = native_list_files(
                str(path_obj),
                pattern=pattern,
                recursive=recursive,
                max_files=LIST_FILE_LIMIT,
            )
            if native is not None and not native.get("error"):
                files = [str(item) for item in (native.get("files") or [])]
                total = int(native.get("total") or len(files))
                truncated = bool(native.get("truncated"))
            else:
                if native is not None and native.get("error"):
                    return ToolResult(success=False, output="", error=str(native["error"]))
                files, total, truncated = list_relative(
                    path_obj, pattern, recursive, LIST_FILE_LIMIT
                )

            output = render_file_list(path, files, total, truncated, pattern)
            return ToolResult(
                success=True,
                output=output,
                metadata={"count": total, "shown": len(files), "files": files},
            )

        except Exception as e:
            logger.error(f"Error listing files: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error listing files: {str(e)}"
            )


class ReadFileTool(Tool):
    """Read file content with intelligent chunking support."""
    
    def __init__(self, chunker=None):
        """
        Initialize ReadFileTool.
        
        Args:
            chunker: Optional FileChunker instance for intelligent file splitting.
                     If None, chunking is disabled.
        """
        self._chunker = chunker
    
    @property
    def name(self) -> str:
        return "read_file"
    
    @property
    def description(self) -> str:
        return "Read a text file. Use max_lines or chunk_index when the file is long."
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the file to read"
                },
                "max_lines": {
                    "type": "integer",
                    "description": "Maximum number of lines to read (default: all, -1)",
                    "default": -1
                },
                "chunk_index": {
                    "type": "integer",
                    "description": "Which chunk to read for large files (0-indexed, default: 0)",
                    "default": 0
                },
                "auto_chunk": {
                    "type": "boolean",
                    "description": "Enable automatic chunking for large files (default: true if chunker configured)",
                    "default": True
                }
            },
            "required": ["path"]
        }
    
    def set_chunker(self, chunker) -> None:
        """Set the file chunker instance."""
        self._chunker = chunker
    
    def execute(
        self,
        path: str,
        max_lines: int = -1,
        chunk_index: int = 0,
        auto_chunk: bool = True
    ) -> ToolResult:
        """
        Execute read file with optional chunking.
        
        Args:
            path: Path to the file (supports ~ path expansion)
            max_lines: Maximum lines to read (-1 for all)
            chunk_index: Which chunk to read (0-indexed)
            auto_chunk: Whether to use automatic chunking
        """
        try:
            artifact_id = artifact_id_from_path(path)
            if artifact_id is not None:
                if not artifact_id:
                    return ToolResult(
                        success=False,
                        output="",
                        error="artifact id must be 12 hex characters",
                    )
                text = read_artifact(artifact_id)
                if not text:
                    return ToolResult(
                        success=False,
                        output="",
                        error=f"Artifact not found: {artifact_id}",
                    )
                return ToolResult(
                    success=True,
                    output=text,
                    metadata={"path": path, "artifact_id": artifact_id},
                )

            path_obj = resolve_path(path)
            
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
            
            # Check if chunking should be used
            use_chunking = (
                auto_chunk and 
                self._chunker is not None and 
                max_lines <= 0  # Don't chunk if max_lines is specified
            )
            
            if use_chunking:
                needs_chunk, estimated_tokens, line_count = self._chunker.needs_chunking(path)
                
                if needs_chunk:
                    return self._read_with_chunking(path_obj, chunk_index, estimated_tokens, line_count)
            
            # Standard file reading
            return self._read_standard(path_obj, max_lines)
        
        except UnicodeDecodeError:
            return ToolResult(
                success=False,
                output="",
                error=f"File is not a text file or uses unsupported encoding: {path}"
            )
        except Exception as e:
            logger.error(f"Error reading file: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error reading file: {str(e)}"
            )
    
    def _read_standard(self, path_obj: Path, max_lines: int) -> ToolResult:
        """Standard file reading without chunking."""
        from clis.native import read_text_window

        native = read_text_window(
            str(path_obj),
            max_lines=max_lines,
            quality_chars=QUALITY_FILE_TOKENS * CHARS_PER_TOKEN,
            default_lines=_DEFAULT_READ_LINES,
        )
        if native is not None:
            error = native.get("error")
            if error:
                return ToolResult(success=False, output="", error=str(error))
            return ToolResult(
                success=True,
                output=str(native.get("content") or ""),
                metadata={"path": str(path_obj), "size": path_obj.stat().st_size},
            )

        with open(path_obj, 'r', encoding='utf-8') as f:
            if max_lines > 0:
                lines = []
                i = 0
                for i, line in enumerate(f):
                    if i >= max_lines:
                        break
                    lines.append(line.rstrip('\n'))
                content = '\n'.join(lines)
                if i >= max_lines:
                    content += f"\n... (truncated, showing first {max_lines} lines)"
            else:
                content = f.read()
                quality_chars = QUALITY_FILE_TOKENS * CHARS_PER_TOKEN
                if len(content) > quality_chars:
                    lines = content.splitlines()
                    kept = lines[:_DEFAULT_READ_LINES]
                    content = "\n".join(kept)
                    content += (
                        f"\n... (truncated, showing first {len(kept)} lines. "
                        "Pass max_lines or read a later span to continue.)"
                    )
        
        return ToolResult(
            success=True,
            output=content,
            metadata={"path": str(path_obj), "size": path_obj.stat().st_size}
        )
    
    def _read_with_chunking(
        self,
        path_obj: Path,
        chunk_index: int,
        estimated_tokens: int,
        line_count: int
    ) -> ToolResult:
        """Read file with chunking support."""
        chunks = self._chunker.chunk_file(str(path_obj))
        total_chunks = len(chunks)
        
        if chunk_index < 0 or chunk_index >= total_chunks:
            return ToolResult(
                success=False,
                output="",
                error=f"Invalid chunk_index: {chunk_index}. File has {total_chunks} chunks (0-{total_chunks-1})"
            )
        
        chunk = chunks[chunk_index]
        
        # Add chunk navigation info
        chunk_info = (
            f"=== File: {path_obj} ===\n"
            f"=== Chunk {chunk.chunk_index + 1}/{chunk.total_chunks} | "
            f"Lines {chunk.start_line}-{chunk.end_line} | "
            f"~{estimated_tokens} total tokens ===\n\n"
        )
        
        # Navigation hints
        if total_chunks > 1:
            nav_hints = []
            if chunk_index > 0:
                nav_hints.append(f"Previous: chunk_index={chunk_index - 1}")
            if chunk_index < total_chunks - 1:
                nav_hints.append(f"Next: chunk_index={chunk_index + 1}")
            if nav_hints:
                chunk_info += f"[Navigation: {' | '.join(nav_hints)}]\n\n"
        
        content = chunk_info + chunk.content
        
        return ToolResult(
            success=True,
            output=content,
            metadata={
                "path": str(path_obj),
                "size": path_obj.stat().st_size,
                "chunk_index": chunk_index,
                "total_chunks": total_chunks,
                "start_line": chunk.start_line,
                "end_line": chunk.end_line,
                "estimated_tokens": estimated_tokens,
                "total_lines": line_count
            }
        )


class ExecuteCommandTool(Tool):
    """Execute a shell command."""
    
    @property
    def name(self) -> str:
        return "execute_command"
    
    @property
    def description(self) -> str:
        return "Run one shell command and return its output. Use this for git, docker, tests, and lint."
    
    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command to execute"
                },
                "timeout": {
                    "type": "integer",
                    "description": "Command timeout in seconds (default: 120)",
                    "default": DEFAULT_COMMAND_TIMEOUT
                },
                "working_directory": {
                    "type": "string",
                    "description": "Working directory to execute command in (optional)",
                    "default": None
                }
            },
            "required": ["command"]
        }
    
    @property
    def is_readonly(self) -> bool:
        """Command execution is not read-only."""
        return False
    
    @property
    def risk_score(self) -> int:
        """Execute command is high risk - runs arbitrary commands."""
        return 60
    
    @property
    def requires_confirmation(self) -> bool:
        """Execute command always requires confirmation."""
        return True
    
    def execute(
        self,
        command: str,
        timeout: int = DEFAULT_COMMAND_TIMEOUT,
        working_directory: Optional[str] = None,
    ) -> ToolResult:
        """Execute shell command."""
        try:
            timeout = _clamp_timeout(timeout)
            cwd = None
            if working_directory:
                cwd_path = resolve_path(working_directory)
                if not cwd_path.exists():
                    return ToolResult(
                        success=False,
                        output="",
                        error=f"Working directory does not exist: {working_directory}"
                    )
                if not cwd_path.is_dir():
                    return ToolResult(
                        success=False,
                        output="",
                        error=f"Working directory is not a directory: {working_directory}"
                    )
                cwd = str(cwd_path)
            else:
                cwd = str(resolve_path("."))

            proc = subprocess.Popen(
                command,
                shell=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=cwd,
                start_new_session=True,
            )
            started = time.monotonic()
            stdout = ""
            stderr = ""
            while True:
                if turn_cancelled():
                    _kill_group(proc)
                    return ToolResult(
                        success=False,
                        output="",
                        error="Command cancelled",
                    )
                remaining = timeout - (time.monotonic() - started)
                if remaining <= 0:
                    _kill_group(proc)
                    return ToolResult(
                        success=False,
                        output="",
                        error=f"Command timed out after {timeout} seconds",
                    )
                try:
                    stdout, stderr = proc.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue

            output = stdout or ""
            if stderr:
                output += f"\n[stderr]\n{stderr}"

            error_msg = None
            suggestion = None
            if proc.returncode != 0:
                error_msg = f"Command exited with code {proc.returncode}"
                suggestion = self._analyze_error(command, proc.returncode, stderr or "")
                if suggestion:
                    error_msg += f"\n\nSuggestion: {suggestion}"

            return ToolResult(
                success=proc.returncode == 0,
                output=output,
                error=error_msg,
                metadata={"exit_code": proc.returncode}
            )
        except Exception as e:
            logger.error(f"Error executing command: {e}")
            return ToolResult(
                success=False,
                output="",
                error=f"Error executing command: {str(e)}"
            )
    
    def _analyze_error(self, command: str, exit_code: int, stderr: str) -> Optional[str]:
        """
        Analyze command error and provide intelligent suggestions.
        
        Args:
            command: Executed command
            exit_code: Exit code
            stderr: Standard error output
            
        Returns:
            Suggestion message if available
        """
        stderr_lower = stderr.lower() if stderr else ""
        
        # Git related errors
        if "git" in command:
            if exit_code == 128:
                if "not a git repository" in stderr_lower:
                    return "This is not a Git repository. Check if you need to run 'git init' to initialize, or cd to the correct directory"
                elif "fatal: not a valid object name" in stderr_lower:
                    return "Branch or commit does not exist. Use 'git branch' to see available branches"
            elif exit_code == 1:
                if "nothing to commit" in stderr_lower:
                    return "No changes to commit. Use 'git status' to check status"
                elif "pathspec" in stderr_lower:
                    return "File path does not exist. Check if the file path is correct"
        
        # File/directory errors
        if exit_code == 1 and ("no such file or directory" in stderr_lower or "cannot find" in stderr_lower):
            return "File or directory does not exist. Check if the path is correct, or if you need to create it first"
        
        # Permission errors
        if "permission denied" in stderr_lower:
            return "Insufficient permissions. May need to modify file permissions or use sudo (if allowed)"
        
        # Port already in use
        if "address already in use" in stderr_lower or "port" in stderr_lower and "in use" in stderr_lower:
            # Extract port number
            port_match = re.search(r'port\s+(\d+)', stderr_lower)
            port = port_match.group(1) if port_match else "unknown"
            
            return f"""Port {port} is already in use.

💡 Solutions (by priority):
1. Use another port (recommended): Change port number in code to {int(port)+1 if port.isdigit() else '5001'}
2. Check process using port: lsof -i :{port}
3. Stop process using port (caution): lsof -ti:{port} | xargs kill

⚠️ Note: If it's a system service, choose solution 1!"""
        
        # Command not found
        if exit_code == 127 or "command not found" in stderr_lower:
            cmd_name = command.split()[0] if command else ""
            return f"Command '{cmd_name}' not found. Check if it's installed or if spelling is correct"
        
        return None
