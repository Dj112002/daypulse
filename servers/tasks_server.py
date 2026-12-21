"""Daypulse tasks MCP server.

A Model Context Protocol server that owns the to-do list. It keeps tasks in a
JSON file and exposes tools to read the agenda, add tasks and complete them.

Run it on its own (it speaks MCP over stdin/stdout):

    python servers/tasks_server.py

Storage:
    DAYPULSE_TASKS_FILE  path of the live task store (default: data/tasks.json)
    DAYPULSE_SEED_FILE   seed data used when the store doesn't exist yet
                         (default: data/sample_tasks.json)

Seed tasks use ``due_offset_days`` (relative to the day the store is created),
so the demo always has something overdue, due today and coming up.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_STORE = ROOT / "data" / "tasks.json"
DEFAULT_SEED = ROOT / "data" / "sample_tasks.json"

PRIORITIES = ("high", "medium", "low")
PRIORITY_RANK = {name: rank for rank, name in enumerate(PRIORITIES)}
STATUSES = ("open", "done")
MAX_TITLE_LENGTH = 200
MAX_NOTES_LENGTH = 1000
MAX_TAGS = 8


class InputError(ToolError, ValueError):
    """Bad input. As a ToolError, MCP sends this message back to the client (other exceptions are hidden)."""

mcp = MCPServer(
    "daypulse-tasks",
    log_level="WARNING",  # keep stderr quiet; the host app logs failures
    instructions=(
        "Task tools for the Daypulse daily briefing. get_agenda groups open tasks into "
        "overdue, due today and upcoming; list_tasks, add_task and complete_task manage the list."
    ),
)


# ---------------------------------------------------------------------------
# Storage helpers
# ---------------------------------------------------------------------------


def store_path() -> Path:
    return Path(os.getenv("DAYPULSE_TASKS_FILE") or DEFAULT_STORE)


def seed_path() -> Path:
    return Path(os.getenv("DAYPULSE_SEED_FILE") or DEFAULT_SEED)


def parse_day(value: str | None, *, field: str = "date") -> date:
    """Parse YYYY-MM-DD; None means today (server local date)."""
    if value in (None, ""):
        return date.today()
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise InputError(f"{field} must be a date in YYYY-MM-DD format, got '{value}'.") from exc


def build_seed_tasks(seed: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """Turn seed entries into real tasks with absolute due dates."""
    tasks = []
    for item in seed.get("tasks", []):
        task = {key: value for key, value in item.items() if key != "due_offset_days"}
        offset = item.get("due_offset_days")
        if offset is not None:
            task["due"] = (today + timedelta(days=int(offset))).isoformat()
        task.setdefault("due", None)
        task.setdefault("status", "open")
        task.setdefault("priority", "medium")
        task.setdefault("tags", [])
        task.setdefault("estimate_minutes", None)
        task.setdefault("notes", "")
        tasks.append(task)
    return tasks


def write_tasks(tasks: list[dict[str, Any]], path: Path | None = None) -> None:
    """Atomic write: a crash mid-write never leaves a half-written file."""
    path = path or store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".tasks-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"tasks": tasks}, handle, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def seed_store(today: date | None = None) -> list[dict[str, Any]]:
    seed = json.loads(seed_path().read_text(encoding="utf-8"))
    tasks = build_seed_tasks(seed, today or date.today())
    write_tasks(tasks)
    return tasks


def load_tasks() -> list[dict[str, Any]]:
    path = store_path()
    if not path.exists():
        return seed_store()
    data = json.loads(path.read_text(encoding="utf-8"))
    return list(data.get("tasks", []))


def next_task_id(tasks: list[dict[str, Any]]) -> str:
    numbers = []
    for task in tasks:
        task_id = str(task.get("id", ""))
        if task_id.startswith("T-") and task_id[2:].isdigit():
            numbers.append(int(task_id[2:]))
    return f"T-{(max(numbers) + 1) if numbers else 1:03d}"


def sort_key(task: dict[str, Any]) -> tuple[Any, ...]:
    return (
        task.get("due") or "9999-12-31",
        PRIORITY_RANK.get(task.get("priority", "medium"), 1),
        task.get("id", ""),
    )


def build_agenda(tasks: list[dict[str, Any]], today: date, horizon_days: int = 7) -> dict[str, Any]:
    """Group open tasks by urgency. Pure function so it is easy to test."""
    horizon = today + timedelta(days=horizon_days)
    overdue, due_today, upcoming, later, no_date = [], [], [], [], []

    for task in sorted((t for t in tasks if t.get("status") == "open"), key=sort_key):
        due = task.get("due")
        if not due:
            no_date.append(task)
            continue
        due_day = date.fromisoformat(due)
        if due_day < today:
            overdue.append({**task, "days_overdue": (today - due_day).days})
        elif due_day == today:
            due_today.append(task)
        elif due_day <= horizon:
            upcoming.append({**task, "days_until_due": (due_day - today).days})
        else:
            later.append(task)

    def by_priority(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(items, key=lambda t: (PRIORITY_RANK.get(t.get("priority", "medium"), 1), sort_key(t)))

    open_tasks = [t for t in tasks if t.get("status") == "open"]
    return {
        "date": today.isoformat(),
        "horizon_days": horizon_days,
        "overdue": by_priority(overdue),
        "due_today": by_priority(due_today),
        "upcoming": upcoming,
        "no_due_date": no_date,
        "later_count": len(later),
        "stats": {
            "open": len(open_tasks),
            "done": sum(1 for t in tasks if t.get("status") == "done"),
            "high_priority_open": sum(1 for t in open_tasks if t.get("priority") == "high"),
            "minutes_due_today": sum(int(t.get("estimate_minutes") or 0) for t in overdue + due_today),
        },
    }


def _clean_tags(tags: list[str] | None) -> list[str]:
    cleaned: list[str] = []
    for tag in tags or []:
        tag = "-".join(str(tag).strip().lower().split())[:30]
        if tag and tag not in cleaned:
            cleaned.append(tag)
    return cleaned[:MAX_TAGS]


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------


@mcp.tool()
def get_agenda(today: str | None = None, horizon_days: int = 7) -> dict[str, Any]:
    """Open tasks grouped into overdue, due today and upcoming (within horizon_days), plus stats."""
    day = parse_day(today, field="today")
    horizon_days = max(1, min(int(horizon_days), 30))
    return build_agenda(load_tasks(), day, horizon_days)


@mcp.tool()
def list_tasks(status: str = "open", tag: str | None = None) -> dict[str, Any]:
    """List tasks. status is 'open', 'done' or 'all'; tag optionally filters by one tag."""
    status = (status or "open").lower()
    if status not in (*STATUSES, "all"):
        raise InputError("status must be 'open', 'done' or 'all'.")
    tasks = load_tasks()
    if status != "all":
        tasks = [t for t in tasks if t.get("status") == status]
    if tag:
        wanted = tag.strip().lower()
        tasks = [t for t in tasks if wanted in (t.get("tags") or [])]
    tasks.sort(key=sort_key)
    return {"status": status, "tag": tag, "count": len(tasks), "tasks": tasks}


@mcp.tool()
def add_task(
    title: str,
    due: str | None = None,
    priority: str = "medium",
    tags: list[str] | None = None,
    estimate_minutes: int | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Add an open task. due is YYYY-MM-DD (optional); priority is high, medium or low."""
    title = " ".join((title or "").split())
    if not title:
        raise InputError("Title must not be empty.")
    if len(title) > MAX_TITLE_LENGTH:
        raise InputError(f"Title must be at most {MAX_TITLE_LENGTH} characters.")
    priority = (priority or "medium").lower()
    if priority not in PRIORITIES:
        raise InputError("priority must be 'high', 'medium' or 'low'.")
    due_value = parse_day(due, field="due").isoformat() if due else None
    if estimate_minutes is not None and not 0 < int(estimate_minutes) <= 24 * 60:
        raise InputError("estimate_minutes must be between 1 and 1440.")
    notes = (notes or "").strip()
    if len(notes) > MAX_NOTES_LENGTH:
        raise InputError(f"Notes must be at most {MAX_NOTES_LENGTH} characters.")

    tasks = load_tasks()
    task = {
        "id": next_task_id(tasks),
        "title": title,
        "due": due_value,
        "priority": priority,
        "status": "open",
        "tags": _clean_tags(tags),
        "estimate_minutes": int(estimate_minutes) if estimate_minutes is not None else None,
        "notes": notes,
    }
    tasks.append(task)
    write_tasks(tasks)
    return {"created": task}


@mcp.tool()
def complete_task(task_id: str) -> dict[str, Any]:
    """Mark a task as done by its id (for example 'T-002')."""
    wanted = (task_id or "").strip().upper()
    tasks = load_tasks()
    for task in tasks:
        if str(task.get("id", "")).upper() == wanted:
            already_done = task.get("status") == "done"
            task["status"] = "done"
            write_tasks(tasks)
            return {"completed": task, "already_done": already_done}
    raise InputError(f"No task with id '{task_id}'.")


@mcp.tool()
def reset_demo_data() -> dict[str, Any]:
    """Restore the sample tasks, with due dates relative to today."""
    tasks = seed_store()
    return {"reset": True, "count": len(tasks)}


if __name__ == "__main__":
    mcp.run()
