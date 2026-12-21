"""Daypulse - FastAPI service.

The same LangGraph + MCP pipeline as the Streamlit app, as a JSON API.

Run locally:
    uvicorn api:app --reload --port 8000
Interactive docs: http://localhost:8000/docs
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from briefing_graph import McpToolError, acall_tool, arun_briefing, claude_enabled, claude_model

ROOT = Path(__file__).resolve().parent
FAVICON_PATH = ROOT / "assets" / "favicon.svg"
APP_NAME = "Daypulse"
TAGLINE = "Two-server LangGraph + MCP daily briefing"
VERSION = "1.0.0"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(
    title=f"{APP_NAME} API",
    description=f"{TAGLINE}. A LangGraph pipeline that calls a weather MCP server and a tasks MCP server.",
    version=VERSION,
)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------


class BriefingRequest(BaseModel):
    city: str = Field(..., min_length=1, max_length=80, examples=["Pune, India"])
    name: str | None = Field(None, max_length=40, examples=["Junaid"])
    timezone: str | None = Field(None, max_length=64, examples=["Asia/Kolkata"])
    today: date | None = Field(None, description="Override today's date (YYYY-MM-DD), useful for testing.")

    @field_validator("city")
    @classmethod
    def city_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("city must not be blank")
        return value.strip()


class TraceStep(BaseModel):
    node: str
    ms: int
    detail: str


class BriefingResponse(BaseModel):
    city: str
    today: str
    timezone: str | None = None
    briefing: str
    source: Literal["claude", "template"]
    model: str | None = None
    weather: dict[str, Any] | None = None
    agenda: dict[str, Any] | None = None
    errors: list[str] = []
    trace: list[TraceStep] = []
    elapsed_ms: int


class NewTask(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    due: date | None = None
    priority: Literal["high", "medium", "low"] = "medium"
    tags: list[str] = Field(default_factory=list, max_length=8)
    estimate_minutes: int | None = Field(None, ge=1, le=1440)
    notes: str = Field("", max_length=1000)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _bad_input(message: str) -> bool:
    lowered = message.lower()
    return any(word in lowered for word in ("must", "could not find", "no task with", "unknown"))


async def _tool(server: str, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Call an MCP tool and turn its errors into HTTP errors."""
    try:
        return await acall_tool(server, tool, arguments)
    except McpToolError as exc:
        message = str(exc)
        if "no task with" in message.lower():
            raise HTTPException(status_code=404, detail=message) from exc
        if _bad_input(message):
            raise HTTPException(status_code=422, detail=message) from exc
        raise HTTPException(status_code=502, detail=message) from exc


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/", tags=["meta"])
async def root() -> dict[str, Any]:
    return {
        "name": APP_NAME,
        "tagline": TAGLINE,
        "version": VERSION,
        "docs": "/docs",
        "endpoints": {
            "POST /briefing": "Run the full LangGraph pipeline",
            "GET /weather?city=": "Weather MCP server: get_weather",
            "GET /tasks": "Tasks MCP server: list_tasks",
            "GET /tasks/agenda": "Tasks MCP server: get_agenda",
            "POST /tasks": "Tasks MCP server: add_task",
            "POST /tasks/{task_id}/complete": "Tasks MCP server: complete_task",
            "GET /health": "Liveness check",
        },
    }


@app.get("/health", tags=["meta"])
async def health() -> dict[str, Any]:
    return {"status": "ok", "llm": claude_model() if claude_enabled() else "template"}


@app.get("/favicon.ico", include_in_schema=False)
@app.get("/favicon.svg", include_in_schema=False)
async def favicon() -> FileResponse:
    return FileResponse(FAVICON_PATH, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=86400"})


@app.post("/briefing", response_model=BriefingResponse, tags=["briefing"])
async def create_briefing(request: BriefingRequest) -> dict[str, Any]:
    result = await arun_briefing(
        request.city,
        name=request.name,
        timezone=request.timezone,
        today=request.today.isoformat() if request.today else None,
    )
    return result


@app.get("/weather", tags=["weather MCP"])
async def weather(
    city: str = Query(..., min_length=1, max_length=80), days: int = Query(3, ge=1, le=7)
) -> dict[str, Any]:
    return await _tool("weather", "get_weather", {"city": city, "days": days})


@app.get("/tasks", tags=["tasks MCP"])
async def list_tasks(
    status: Literal["open", "done", "all"] = "open", tag: str | None = Query(None, max_length=30)
) -> dict[str, Any]:
    return await _tool("tasks", "list_tasks", {"status": status, "tag": tag})


@app.get("/tasks/agenda", tags=["tasks MCP"])
async def agenda(today: date | None = None, horizon_days: int = Query(7, ge=1, le=30)) -> dict[str, Any]:
    return await _tool(
        "tasks", "get_agenda", {"today": today.isoformat() if today else None, "horizon_days": horizon_days}
    )


@app.post("/tasks", status_code=201, tags=["tasks MCP"])
async def add_task(task: NewTask) -> dict[str, Any]:
    arguments = task.model_dump()
    arguments["due"] = task.due.isoformat() if task.due else None
    return await _tool("tasks", "add_task", arguments)


@app.post("/tasks/{task_id}/complete", tags=["tasks MCP"])
async def complete_task(task_id: str) -> dict[str, Any]:
    return await _tool("tasks", "complete_task", {"task_id": task_id})
