"""
Episodic memory: short markdown notes for the live session task state.

Notes live under ``~/.clis/task_memory``. Old template files are migrated
when they are read. The prompt form is a short state block, not the empty
checklist template.
"""

import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from clis.agent.subtask_manager import SubtaskManager


class EpisodicMemory:
    """Read and write one session task note."""

    def __init__(self, task_id: str, memory_dir: Optional[str] = None):
        self.task_id = task_id
        if memory_dir is None:
            from clis.agent.task_memory import task_memory_dir

            memory_dir = str(task_memory_dir())
        self.memory_dir = Path(memory_dir)
        self.tasks_dir = self.memory_dir / "tasks" / "active"
        self.task_file = self.tasks_dir / f"task_{task_id}.md"
        self._subtask_manager: Optional["SubtaskManager"] = None
        self.tasks_dir.mkdir(parents=True, exist_ok=True)

    def load_or_create(self, task_description: str) -> str:
        """Load an existing note, migrate an old template, or create a short note."""
        if self.task_file.exists():
            content = self.task_file.read_text(encoding="utf-8")
            if self._is_legacy(content):
                content = self._migrate_legacy(content, task_description)
                self.task_file.write_text(content, encoding="utf-8")
            return content
        return self._create_initial_doc(task_description)

    def _is_legacy(self, content: str) -> bool:
        return "Steps will be automatically identified" in content or (
            "## Goal" not in content and "## ✅ Task Breakdown" in content
        )

    def _migrate_legacy(self, content: str, task_description: str) -> str:
        goal = task_description.strip()
        match = re.search(r"^# Task:\s*(.+)$", content, re.MULTILINE)
        if match and match.group(1).strip():
            goal = match.group(1).strip()
        return self._short_doc(goal)

    def _short_doc(self, goal: str) -> str:
        return (
            f"# Task: {goal}\n\n"
            f"Session: {self.task_id}\n"
            "Status: active\n"
            f"Updated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            "## Goal\n\n"
            f"{goal}\n\n"
            "## Todos\n\n"
            "(none)\n"
        )

    def _create_initial_doc(self, task_description: str) -> str:
        """Create a short task note."""
        doc = self._short_doc(task_description)
        self.task_file.write_text(doc, encoding="utf-8")
        return doc

    def replace_todos(self, items: list) -> None:
        """Rewrite the todo checklist from the latest ``todo_write`` list."""
        if not self.task_file.exists():
            self.load_or_create("")
        content = self.task_file.read_text(encoding="utf-8")
        lines = ["## Todos", ""]
        if items:
            for item in items:
                status = str(item.get("status") or "pending")
                box = "x" if status == "done" else " "
                lines.append(f"- [{box}] {item.get('content') or ''} ({status})")
        else:
            lines.append("(none)")
        block = "\n".join(lines) + "\n"
        if "## Todos" in content:
            content = re.sub(r"## Todos\n.*?(?=\n## |\Z)", block, content, flags=re.DOTALL)
        elif "## ✅ Task Breakdown" in content:
            content = re.sub(
                r"## ✅ Task Breakdown\n.*?(?=\n## |\Z)",
                block,
                content,
                flags=re.DOTALL,
            )
        else:
            content = content.rstrip() + "\n\n" + block
        self.task_file.write_text(content, encoding="utf-8")

    def update_step(self, step_description: str, status: str = "done"):
        """Update or insert one checklist item, including a status change."""
        if not self.task_file.exists():
            return
        content = self.task_file.read_text(encoding="utf-8")
        box = {"done": "x", "in_progress": " ", "pending": " "}.get(status, " ")
        new_line = f"- [{box}] {step_description} ({status})"
        pattern = re.compile(
            rf"^- \[[ x]\] {re.escape(step_description)}(?: \([^)]+\))?$",
            re.MULTILINE,
        )
        if pattern.search(content):
            content = pattern.sub(new_line, content, count=1)
        else:
            if "## Todos" in content:
                content = content.replace("## Todos\n\n(none)\n", f"## Todos\n\n{new_line}\n")
                if new_line not in content:
                    content = content.rstrip() + "\n" + new_line + "\n"
            else:
                content = content.rstrip() + "\n" + new_line + "\n"
        self.task_file.write_text(content, encoding="utf-8")

    def add_finding(self, finding: str, category: str = "general"):
        """Add a fact line to the short note."""
        if not self.task_file.exists():
            return
        content = self.task_file.read_text(encoding="utf-8")
        line = f"- {finding} ({category})"
        if "## Facts" in content:
            content = content.rstrip() + "\n" + line + "\n"
        else:
            content = content.rstrip() + "\n\n## Facts\n\n" + line + "\n"
        self.task_file.write_text(content, encoding="utf-8")

    def update_progress(self, phase: str, progress: str):
        """Keep progress on the status line of the short note."""
        if not self.task_file.exists():
            return
        content = self.task_file.read_text(encoding="utf-8")
        status = f"Status: {phase} {progress}".rstrip()
        content = re.sub(r"^Status:.*$", status, content, flags=re.M)
        self.task_file.write_text(content, encoding="utf-8")

    def update_next_action(self, action: str):
        """Store the next action as a fact-style line."""
        self.add_finding(action, category="next")

    def append_log(self, log_entry: str):
        """Append one log line. Prompt injection still omits the log."""
        if not self.task_file.exists():
            return
        content = self.task_file.read_text(encoding="utf-8")
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if "## Log" not in content:
            content = content.rstrip() + "\n\n## Log\n"
        content = content.rstrip() + f"\n[{timestamp}] {log_entry}\n"
        self.task_file.write_text(content, encoding="utf-8")

    def inject_to_prompt(self, include_log: bool = False) -> str:
        """Return the short prompt block for this note."""
        if not self.task_file.exists():
            return ""
        content = self.task_file.read_text(encoding="utf-8")
        if not include_log:
            content = re.sub(r"## Log.*", "", content, flags=re.DOTALL)
        goal = ""
        match = re.search(r"^# Task:\s*(.+)$", content, re.MULTILINE)
        if match:
            goal = match.group(1).strip()
        todos = []
        in_todos = False
        constraints = []
        in_constraints = False
        facts = []
        in_facts = False
        files = []
        in_files = False
        for raw in content.splitlines():
            line = raw.strip()
            if line.startswith("## "):
                in_todos = line == "## Todos"
                in_constraints = line == "## Constraints"
                in_facts = line == "## Facts"
                in_files = line == "## Files written"
                continue
            if in_todos and line.startswith("- ["):
                todos.append(line)
            elif in_constraints and line.startswith("- "):
                constraints.append(line[2:])
            elif in_facts and line.startswith("- "):
                facts.append(line[2:])
            elif in_files and line.startswith("- "):
                files.append(line[2:])
        lines = ["Session state:"]
        if goal:
            lines.append(f"Goal: {goal}")
        if constraints:
            lines.append("Constraints:")
            lines.extend(f"- {item}" for item in constraints)
        if todos:
            lines.append("Todos:")
            lines.extend(todos)
        if files:
            lines.append("Files written: " + ", ".join(files))
        if facts:
            lines.append("Facts: " + "; ".join(facts))
        body = "\n".join(lines).strip()
        return (
            f"{body}\n\n"
            "When the task is finished, reply with a short summary and do not call a tool."
        )

    def get_file_path(self) -> Path:
        """Get task file path."""
        return self.task_file

    def get_subtask_manager(self) -> "SubtaskManager":
        """Get subtask manager (lazy loading)."""
        if self._subtask_manager is None:
            from clis.agent.subtask_manager import SubtaskManager

            self._subtask_manager = SubtaskManager(self.task_id, str(self.memory_dir))
        return self._subtask_manager

    def has_subtasks(self) -> bool:
        """Check if there are subtasks."""
        if self._subtask_manager is None:
            subtasks_dir = self.memory_dir / "tasks" / "active" / f"subtasks_{self.task_id}"
            return subtasks_dir.exists()
        return len(self._subtask_manager.subtasks) > 0

    def exists(self) -> bool:
        """Check if task file exists."""
        return self.task_file.exists()
