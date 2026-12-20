"""Session todo list the model can replace in one call."""

from __future__ import annotations

from typing import Any, Dict, List

from clis.tools.base import Tool, ToolResult

_STATUSES = ("pending", "in_progress", "done")


class TodoWriteTool(Tool):
    """Replace the current session todo list."""

    def __init__(self) -> None:
        self.items: List[Dict[str, str]] = []
        self.on_change = None

    @property
    def name(self) -> str:
        return "todo_write"

    @property
    def description(self) -> str:
        return "Replace the session todo list. Each item has content and status."

    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "description": "Todo items with content and status",
                }
            },
            "required": ["items"],
        }

    @property
    def is_readonly(self) -> bool:
        return False

    @property
    def requires_confirmation(self) -> bool:
        return False

    def execute(self, items: Any) -> ToolResult:
        parsed = _parse_items(items)
        if parsed is None:
            return ToolResult(
                success=False,
                output="",
                error="items must be a list of objects with content and status",
            )
        self.items = parsed
        if callable(self.on_change):
            self.on_change(parsed)
        open_count = sum(1 for item in parsed if item["status"] != "done")
        lines = [f"Todos: {open_count} open / {len(parsed)} total"]
        for item in parsed:
            mark = "x" if item["status"] == "done" else " "
            lines.append(f"- [{mark}] {item['content']} ({item['status']})")
        return ToolResult(success=True, output="\n".join(lines), metadata={"items": parsed})


def _parse_items(items: Any) -> List[Dict[str, str]] | None:
    if not isinstance(items, list):
        return None
    parsed: List[Dict[str, str]] = []
    for raw in items:
        if isinstance(raw, str):
            content = raw.strip()
            status = "pending"
        elif isinstance(raw, dict):
            content = str(raw.get("content") or raw.get("text") or "").strip()
            status = str(raw.get("status") or "pending").strip() or "pending"
        else:
            return None
        if not content:
            continue
        if status not in _STATUSES:
            status = "pending"
        parsed.append({"content": content, "status": status})
    return parsed
