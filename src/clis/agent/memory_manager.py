"""
Memory Lifecycle Manager

Responsibilities:
- Create and organize memory files
- Automatically clean up expired memories
- Archive long-term memories
- Provide query interface
"""

from pathlib import Path
from datetime import datetime, timedelta
import json
import shutil
from typing import Optional, List, Dict
from enum import Enum


class TaskStatus(Enum):
    """Task status"""
    ACTIVE = "active"           # In progress
    COMPLETED = "completed"     # Completed
    ARCHIVED = "archived"       # Archived
    FAILED = "failed"           # Failed


class MemoryManager:
    """
    Memory Lifecycle Manager
    
    Manages complete lifecycle of task memories:
    Create → active/ → completed/ → archived/
    """
    
    def __init__(self, memory_dir: Optional[str] = None):
        if memory_dir is None:
            from clis.agent.task_memory import import_legacy_memory, task_memory_dir

            import_legacy_memory()
            memory_dir = str(task_memory_dir())
        self.memory_dir = Path(memory_dir)
        self.tasks_dir = self.memory_dir / "tasks"
        self.active_dir = self.tasks_dir / "active"
        self.completed_dir = self.tasks_dir / "completed"
        self.archived_dir = self.tasks_dir / "archived"
        self.knowledge_dir = self.memory_dir / "knowledge"
        self.metadata_file = self.memory_dir / ".metadata.json"
        
        # Create directory structure
        self._ensure_dirs()
        
        # Load metadata
        self.metadata = self._load_metadata()
    
    def _ensure_dirs(self):
        """Ensure directory structure exists"""
        for dir_path in [self.active_dir, self.completed_dir, 
                         self.archived_dir, self.knowledge_dir]:
            dir_path.mkdir(parents=True, exist_ok=True)
    
    def _load_metadata(self) -> Dict:
        """Load memory metadata"""
        if self.metadata_file.exists():
            try:
                return json.loads(self.metadata_file.read_text(encoding='utf-8'))
            except (json.JSONDecodeError, Exception):
                # Metadata corrupted, return default
                return {"tasks": {}, "config": self._default_config()}
        return {"tasks": {}, "config": self._default_config()}
    
    def _save_metadata(self):
        """Save metadata"""
        self.metadata_file.write_text(
            json.dumps(self.metadata, indent=2, ensure_ascii=False),
            encoding='utf-8'
        )
    
    def _default_config(self) -> Dict:
        """Default configuration"""
        return {
            "retention_days": 7,      # Retention days for completed tasks
            "auto_archive": True,     # Auto archive
            "auto_cleanup": True,     # Auto cleanup
            "max_active_tasks": 10,   # Maximum concurrent tasks
        }
    
    def create_task_memory(
        self, 
        task_description: str,
        task_id: Optional[str] = None
    ) -> tuple[str, Path]:
        """
        Create new task memory
        
        Args:
            task_description: Task description
            task_id: Task ID (optional, auto-generated if not provided)
            
        Returns:
            (task_id, file_path)
        """
        if task_id is None:
            task_id = datetime.now().strftime('%Y%m%d_%H%M%S')
        
        task_file = self.active_dir / f"task_{task_id}.md"
        
        # Record metadata
        self.metadata["tasks"][task_id] = {
            "status": TaskStatus.ACTIVE.value,
            "description": task_description[:100],  # Only save first 100 characters
            "created_at": datetime.now().isoformat(),
            "file_path": str(task_file.relative_to(self.memory_dir)),
        }
        self._save_metadata()
        
        return task_id, task_file
    
    def complete_task(
        self,
        task_id: str,
        success: bool = True,
        extract_knowledge: bool = True,
        failure_reason: Optional[str] = None
    ):
        """
        Mark task as completed
        
        Args:
            task_id: Task ID
            success: Whether successfully completed
            extract_knowledge: Whether to extract knowledge to knowledge base
            failure_reason: Brief failure reason (for failed tasks, max 100 chars)
        """
        if task_id not in self.metadata["tasks"]:
            # Task doesn't exist, may be directly created file, add metadata
            self.metadata["tasks"][task_id] = {
                "status": TaskStatus.ACTIVE.value,
                "description": "Unknown task",
                "created_at": datetime.now().isoformat(),
            }
        
        # Move file: active → completed
        active_file = self.active_dir / f"task_{task_id}.md"
        completed_file = self.completed_dir / f"task_{task_id}.md"
        
        if active_file.exists():
            shutil.move(str(active_file), str(completed_file))
            
            # Add completion marker and failure reason at file header
            content = completed_file.read_text(encoding='utf-8')
            
            # Metadata comments
            header = f"""<!-- COMPLETED: {datetime.now().isoformat()} -->
<!-- SUCCESS: {success} -->

"""
            
            # For failed tasks: Add prominent failure reason as first line (human-readable)
            if not success and failure_reason:
                failure_reason_short = failure_reason[:100].strip()
                header += f"""**❌ FAILED: {failure_reason_short}**

"""
            
            completed_file.write_text(header + content, encoding='utf-8')
        
        # Update metadata with failure reason
        task_update = {
            "status": TaskStatus.COMPLETED.value if success else TaskStatus.FAILED.value,
            "completed_at": datetime.now().isoformat(),
            "file_path": str(completed_file.relative_to(self.memory_dir)),
        }
        if not success and failure_reason:
            task_update["failure_reason"] = failure_reason[:100].strip()
        
        self.metadata["tasks"][task_id].update(task_update)
        self._save_metadata()
        
        # Extract knowledge
        if extract_knowledge and success:
            self._extract_knowledge(task_id, completed_file)
    
    def _extract_knowledge(self, task_id: str, task_file: Path):
        """
        Extract knowledge from task to knowledge base
        
        Strategy:
        - Extract "Key Findings" section
        - Identify common patterns
        - Update project knowledge base
        """
        # TODO: Implement intelligent knowledge extraction
        # Can call LLM to summarize reusable knowledge from task
        pass
    
    def archive_old_tasks(self, days: Optional[int] = None):
        """
        Archive old tasks
        
        Args:
            days: Retention days (None = use config)
        """
        if days is None:
            days = self.metadata["config"]["retention_days"]

        self._scan_live_notes()
        cutoff_date = datetime.now() - timedelta(days=days)
        
        for task_id, task_info in list(self.metadata["tasks"].items()):
            if task_info["status"] != TaskStatus.COMPLETED.value:
                continue
            
            completed_at_str = task_info.get("completed_at") or task_info.get("created_at")
            if not completed_at_str:
                continue
            
            try:
                completed_at = datetime.fromisoformat(completed_at_str)
                if completed_at < cutoff_date:
                    self._archive_task(task_id)
            except (ValueError, Exception):
                continue
    
    def _archive_task(self, task_id: str):
        """Archive a single task"""
        if task_id not in self.metadata["tasks"]:
            return
        
        task_info = self.metadata["tasks"][task_id]
        completed_file = self.completed_dir / f"task_{task_id}.md"
        
        if not completed_file.exists():
            return
        
        # Archive by month
        completed_at_str = task_info.get("completed_at")
        if not completed_at_str:
            completed_at = datetime.now()
        else:
            try:
                completed_at = datetime.fromisoformat(completed_at_str)
            except ValueError:
                completed_at = datetime.now()
        
        archive_month_dir = self.archived_dir / completed_at.strftime('%Y-%m')
        archive_month_dir.mkdir(exist_ok=True)
        
        archive_file = archive_month_dir / f"task_{task_id}.md"
        shutil.move(str(completed_file), str(archive_file))
        
        # Update metadata
        task_info.update({
            "status": TaskStatus.ARCHIVED.value,
            "archived_at": datetime.now().isoformat(),
            "file_path": str(archive_file.relative_to(self.memory_dir)),
        })
        self._save_metadata()
    
    def cleanup(self):
        """Execute cleanup tasks"""
        if self.metadata["config"]["auto_archive"]:
            self.archive_old_tasks()
        
        if self.metadata["config"]["auto_cleanup"]:
            self._cleanup_failed_tasks()
    
    def _cleanup_failed_tasks(self):
        """Keep failed session notes so --resume can still read them."""
        return
    
    def list_tasks(
        self, 
        status: Optional[TaskStatus] = None,
        limit: int = 20
    ) -> List[Dict]:
        """
        List tasks
        
        Args:
            status: Filter by status (None = all)
            limit: Maximum number to return
            
        Returns:
            Task list (sorted by creation time descending)
        """
        self._scan_live_notes()
        tasks = []
        for task_id, task_info in self.metadata["tasks"].items():
            if status is None or task_info["status"] == status.value:
                tasks.append({
                    "id": task_id,
                    **task_info
                })
        
        # Sort by creation time descending
        tasks.sort(key=lambda t: t.get("created_at", ""), reverse=True)
        return tasks[:limit]
    
    def get_task_file(self, task_id: str) -> Optional[Path]:
        """Get task file path"""
        self._scan_live_notes()
        if task_id in self.metadata["tasks"]:
            rel_path = self.metadata["tasks"][task_id].get("file_path")
            if rel_path:
                path = self.memory_dir / rel_path
                if path.exists():
                    return path
        for folder in (self.active_dir, self.completed_dir):
            path = folder / f"task_{task_id}.md"
            if path.is_file():
                return path
        if self.archived_dir.is_dir():
            matches = list(self.archived_dir.glob(f"*/task_{task_id}.md"))
            if matches:
                return matches[0]
        return None
    
    def search_tasks(self, query: str) -> List[Dict]:
        """
        Search tasks (simple text matching)
        
        Args:
            query: Search keyword
            
        Returns:
            List of matching tasks
        """
        self._scan_live_notes()
        needle = query.lower()
        results = []
        for task_id, task_info in self.metadata["tasks"].items():
            description = task_info.get("description", "")
            hay = description.lower()
            path = self.get_task_file(task_id)
            if path is not None and path.is_file():
                try:
                    hay += "\n" + path.read_text(encoding="utf-8").lower()
                except OSError:
                    pass
            if needle in hay:
                results.append({
                    "id": task_id,
                    **task_info
                })
        return results

    def _scan_live_notes(self) -> None:
        """Refresh metadata from live markdown notes that the loop wrote."""
        changed = False
        folders = [
            (TaskStatus.ACTIVE, self.active_dir),
            (TaskStatus.COMPLETED, self.completed_dir),
        ]
        if self.archived_dir.is_dir():
            for month_dir in self.archived_dir.iterdir():
                if month_dir.is_dir():
                    folders.append((TaskStatus.ARCHIVED, month_dir))
        for status, folder in folders:
            if not folder.is_dir():
                continue
            for path in folder.glob("task_*.md"):
                task_id = path.stem[len("task_") :]
                try:
                    text = path.read_text(encoding="utf-8")
                except OSError:
                    continue
                description = text.splitlines()[0].replace("# Task:", "").strip()[:100]
                stamp = datetime.fromtimestamp(path.stat().st_mtime).isoformat()
                current = self.metadata["tasks"].get(task_id) or {}
                updated = {
                    "status": status.value,
                    "description": description or current.get("description") or task_id,
                    "created_at": current.get("created_at") or stamp,
                    "file_path": str(path.relative_to(self.memory_dir)),
                }
                if status == TaskStatus.COMPLETED and not current.get("completed_at"):
                    updated["completed_at"] = stamp
                elif current.get("completed_at"):
                    updated["completed_at"] = current["completed_at"]
                if current != {**current, **updated}:
                    self.metadata["tasks"][task_id] = {**current, **updated}
                    changed = True
        if changed:
            self._save_metadata()
    
    def get_stats(self) -> Dict:
        """
        Get memory statistics
        
        Returns:
            Statistics dictionary
        """
        stats = {
            "total": len(self.metadata["tasks"]),
            "active": 0,
            "completed": 0,
            "archived": 0,
            "failed": 0,
        }
        
        for task_info in self.metadata["tasks"].values():
            status = task_info.get("status", "")
            if status == TaskStatus.ACTIVE.value:
                stats["active"] += 1
            elif status == TaskStatus.COMPLETED.value:
                stats["completed"] += 1
            elif status == TaskStatus.ARCHIVED.value:
                stats["archived"] += 1
            elif status == TaskStatus.FAILED.value:
                stats["failed"] += 1
        
        return stats
    
    def delete_task(self, task_id: str):
        """
        Delete task
        
        Args:
            task_id: Task ID
        """
        if task_id not in self.metadata["tasks"]:
            return
        
        # Delete file
        task_info = self.metadata["tasks"][task_id]
        task_file = self.memory_dir / task_info["file_path"]
        if task_file.exists():
            task_file.unlink()
        
        # Delete metadata
        del self.metadata["tasks"][task_id]
        self._save_metadata()
