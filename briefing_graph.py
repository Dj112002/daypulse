"""Daypulse briefing graph.

LangGraph pipeline that talks to two separate MCP servers and turns their data
into a short daily briefing:

    START -> prepare -> fetch_weather (weather MCP server) --+
                     -> fetch_tasks   (tasks MCP server)   --+-> compose_briefing -> END

* ``fetch_weather`` and ``fetch_tasks`` run in parallel. Each one starts its MCP
  server as a subprocess (stdio transport) and calls one tool.
* ``compose_briefing`` asks Claude to write the briefing. Without an
  ``ANTHROPIC_API_KEY`` (or if the API call fails) it falls back to a
  deterministic template, so the app always works.

Use ``run_briefing()`` from sync code (Streamlit) and ``arun_briefing()`` from
async code (FastAPI). ``call_tool()`` / ``acall_tool()`` call any MCP tool directly.
"""

from __future__ import annotations

import asyncio
import json
import logging
import operator
import os
import re
import sys
import time
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, TypedDict

import anthropic
from dotenv import load_dotenv
from langgraph.graph import END, START, StateGraph
from mcp import Client, StdioServerParameters

from servers.clock import resolve_today as _clock_today

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")

logger = logging.getLogger("daypulse")

SERVERS: dict[str, Path] = {
    "weather": ROOT / "servers" / "weather_server.py",
    "tasks": ROOT / "servers" / "tasks_server.py",
}

DEFAULT_MODEL = "claude-haiku-5-5"
MCP_TIMEOUT_SECONDS = float(os.getenv("DAYPULSE_MCP_TIMEOUT", "25"))
MAX_NAME_LENGTH = 40
FORECAST_DAYS = 3

# The MCP SDK only passes a minimal, safe environment to server subprocesses.
# These extra variables are forwarded so storage paths and proxies keep working.
FORWARDED_ENV_PREFIXES = ("DAYPULSE_",)
FORWARDED_ENV_NAMES = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "TZ")

SYSTEM_PROMPT = """You write Daypulse, a short morning briefing that helps one person plan their day.

You receive JSON with today's date, the weather (current conditions, a short forecast and
outdoor flags) and the person's task agenda (overdue, due today, upcoming).

Write GitHub-flavoured Markdown with exactly these sections:
### 🌤️ Weather
One or two sentences: conditions now, today's high/low, rain chance, and what it means for the day.
### 🎯 Top priorities
Up to 3 numbered items picked from overdue and due-today tasks. Overdue and high-priority work first.
Mention the task id in brackets, e.g. [T-002], and a one-line reason.
### 🗓️ Suggested plan
3-5 bullets ordering the day's work. If rain/snow/heat/cold/wind flags are set, move or swap tasks
tagged "outdoor" and say why. If the weather is missing, say conditions are unknown and suggest
checking the forecast before outdoor tasks; never call the weather good or suitable without data.
Use the estimates to keep the plan realistic.
### 👀 Coming up
Up to 3 upcoming tasks worth preparing for, with how many days are left.

Rules: start with one friendly greeting line before the first section (use the person's name if given).
Only use facts from the JSON; never invent tasks, times or numbers. If weather or tasks are missing,
say so briefly in that section. Write for the person, not a developer: never mention JSON, flags,
field names or the data itself. Keep the whole briefing under 220 words. No closing remarks."""


# ---------------------------------------------------------------------------
# MCP client helpers
# ---------------------------------------------------------------------------


class McpToolError(RuntimeError):
    """An MCP tool returned an error, timed out, or its server could not start."""


def _server_env() -> dict[str, str]:
    return {
        key: value
        for key, value in os.environ.items()
        if key.startswith(FORWARDED_ENV_PREFIXES) or key in FORWARDED_ENV_NAMES
    }


def _result_payload(result: Any) -> dict[str, Any]:
    """Read a CallToolResult: structured content if present, else the JSON text block."""
    texts = [getattr(block, "text", "") for block in (result.content or []) if getattr(block, "type", "") == "text"]
    if result.is_error:
        message = " ".join(t for t in texts if t) or "The MCP tool reported an error."
        raise McpToolError(re.sub(r"^Error executing tool \S+: ", "", message))
    if isinstance(result.structured_content, dict):
        return result.structured_content
    joined = "".join(texts).strip()
    if not joined:
        return {}
    try:
        payload = json.loads(joined)
    except json.JSONDecodeError:
        return {"text": joined}
    return payload if isinstance(payload, dict) else {"result": payload}


async def acall_tool(server: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Start one MCP server over stdio, call one tool and return its JSON result."""
    if server not in SERVERS:
        raise ValueError(f"Unknown MCP server '{server}'. Choose from: {', '.join(SERVERS)}.")
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(SERVERS[server])],
        env=_server_env(),
        cwd=str(ROOT),
    )
    try:
        async with asyncio.timeout(MCP_TIMEOUT_SECONDS):
            async with Client(params) as client:
                result = await client.call_tool(tool, arguments or {})
    except McpToolError:
        raise
    except TimeoutError as exc:
        raise McpToolError(f"{server}.{tool} timed out after {MCP_TIMEOUT_SECONDS:.0f}s.") from exc
    except Exception as exc:  # noqa: BLE001 - surface any transport failure as a tool error
        logger.exception("MCP call %s.%s failed", server, tool)
        raise McpToolError(f"{server}.{tool} failed: {exc}") from exc
    return _result_payload(result)


def call_tool(server: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Sync wrapper around ``acall_tool`` for scripts and Streamlit."""
    return asyncio.run(acall_tool(server, tool, arguments))


# ---------------------------------------------------------------------------
# Graph state and nodes
# ---------------------------------------------------------------------------


class BriefingState(TypedDict, total=False):
    city: str
    name: str
    timezone: str
    today: str
    weather: dict[str, Any] | None
    agenda: dict[str, Any] | None
    briefing: str
    source: str  # "claude" or "template"
    model: str | None
    errors: Annotated[list[str], operator.add]
    trace: Annotated[list[dict[str, Any]], operator.add]


def _ms_since(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


def resolve_today(timezone: str | None) -> tuple[str, str]:
    """Return (today as YYYY-MM-DD, timezone name actually used). Shared with the tasks server."""
    today, tz_name = _clock_today(timezone)
    return today.isoformat(), tz_name


async def prepare(state: BriefingState) -> dict[str, Any]:
    city = " ".join((state.get("city") or "").split())
    name = " ".join((state.get("name") or "").split())[:MAX_NAME_LENGTH]
    errors: list[str] = []
    if not city:
        city = os.getenv("DAYPULSE_DEFAULT_CITY", "Bengaluru")
        errors.append(f"No city given, using {city}.")
    if state.get("today"):
        today, tz_name = date.fromisoformat(state["today"]).isoformat(), state.get("timezone") or "given"
    else:
        today, tz_name = resolve_today(state.get("timezone"))
    return {
        "city": city,
        "name": name,
        "today": today,
        "timezone": tz_name,
        "errors": errors,
        "trace": [{"node": "prepare", "ms": 0, "detail": f"{city} · {today} ({tz_name})"}],
    }


async def fetch_weather(state: BriefingState) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        weather = await acall_tool("weather", "get_weather", {"city": state["city"], "days": FORECAST_DAYS})
    except McpToolError as exc:
        return {
            "weather": None,
            "errors": [f"Weather unavailable: {exc}"],
            "trace": [{"node": "fetch_weather", "ms": _ms_since(start), "detail": "weather.get_weather failed"}],
        }
    return {
        "weather": weather,
        "trace": [{"node": "fetch_weather", "ms": _ms_since(start), "detail": "MCP weather.get_weather"}],
    }


async def fetch_tasks(state: BriefingState) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        agenda = await acall_tool("tasks", "get_agenda", {"today": state["today"], "horizon_days": 7})
    except McpToolError as exc:
        return {
            "agenda": None,
            "errors": [f"Tasks unavailable: {exc}"],
            "trace": [{"node": "fetch_tasks", "ms": _ms_since(start), "detail": "tasks.get_agenda failed"}],
        }
    return {
        "agenda": agenda,
        "trace": [{"node": "fetch_tasks", "ms": _ms_since(start), "detail": "MCP tasks.get_agenda"}],
    }


# ---------------------------------------------------------------------------
# Briefing writers
# ---------------------------------------------------------------------------


def _task_line(task: dict[str, Any]) -> str:
    extra = []
    if task.get("days_overdue"):
        extra.append(f"{task['days_overdue']} day{'s' if task['days_overdue'] != 1 else ''} overdue")
    if task.get("estimate_minutes"):
        extra.append(f"~{task['estimate_minutes']} min")
    suffix = f" ({', '.join(extra)})" if extra else ""
    return f"[{task['id']}] {task['title']}{suffix}"


def _weather_flags_text(flags: dict[str, bool]) -> str | None:
    if flags.get("snow_likely"):
        return "snow is likely"
    if flags.get("rain_likely"):
        return "rain is likely"
    if flags.get("hot"):
        return "it will be hot"
    if flags.get("cold"):
        return "it will be cold"
    if flags.get("windy"):
        return "it is windy"
    return None


def template_briefing(state: BriefingState) -> str:
    """Deterministic briefing used when Claude is not configured or not reachable."""
    name = state.get("name")
    weather = state.get("weather")
    agenda = state.get("agenda")
    lines = [f"Good morning{', ' + name if name else ''}! Here is your Daypulse for {state.get('today')}.", ""]

    lines.append("### 🌤️ Weather")
    flags: dict[str, bool] = {}
    if weather:
        flags = weather.get("outdoor_flags") or {}
        lines.append(weather.get("summary") or "Weather data received.")
        warning = _weather_flags_text(flags)
        if warning:
            lines.append(f"Heads-up: {warning}, so plan outdoor tasks with care.")
    else:
        lines.append("Weather is unavailable right now.")
    lines.append("")

    lines.append("### 🎯 Top priorities")
    if agenda:
        focus = (agenda.get("overdue") or []) + (agenda.get("due_today") or [])
        focus.sort(key=lambda t: ({"high": 0, "medium": 1, "low": 2}.get(t.get("priority"), 1), -(t.get("days_overdue") or 0)))
        if focus:
            for index, task in enumerate(focus[:3], start=1):
                lines.append(f"{index}. {_task_line(task)} - {task.get('priority', 'medium')} priority")
        else:
            lines.append("Nothing overdue or due today. A good day to get ahead.")
    else:
        lines.append("Tasks are unavailable right now.")
    lines.append("")

    lines.append("### 🗓️ Suggested plan")
    if agenda:
        bad_weather = any(flags.get(k) for k in ("rain_likely", "snow_likely", "hot", "cold", "windy"))
        todays = (agenda.get("overdue") or []) + (agenda.get("due_today") or [])
        indoor = [t for t in todays if "outdoor" not in (t.get("tags") or [])]
        outdoor = [t for t in todays if "outdoor" in (t.get("tags") or [])]
        for task in indoor[:4]:
            lines.append(f"- {_task_line(task)}")
        for task in outdoor[:2]:
            if not weather:
                lines.append(f"- {_task_line(task)} - weather unknown, check the forecast before heading out")
            elif bad_weather:
                lines.append(f"- {_task_line(task)} - consider moving it, {_weather_flags_text(flags)}")
            else:
                lines.append(f"- {_task_line(task)} - good weather for it")
        if not todays:
            lines.append("- Use the free time for an upcoming task below.")
        minutes = (agenda.get("stats") or {}).get("minutes_due_today")
        if minutes:
            lines.append(f"- Planned work today: about {minutes} minutes.")
    else:
        lines.append("- Plan unavailable without tasks.")
    lines.append("")

    lines.append("### 👀 Coming up")
    upcoming = (agenda or {}).get("upcoming") or []
    if upcoming:
        for task in upcoming[:3]:
            days = task.get("days_until_due")
            lines.append(f"- [{task['id']}] {task['title']} - in {days} day{'s' if days != 1 else ''}")
    else:
        lines.append("- Nothing else due this week.")
    return "\n".join(lines).strip()


def _compact_for_prompt(state: BriefingState) -> str:
    """Only the fields Claude needs, to keep the prompt small."""
    weather = state.get("weather")
    agenda = state.get("agenda")
    payload: dict[str, Any] = {"today": state.get("today"), "name": state.get("name") or None}
    if weather:
        payload["weather"] = {
            "location": weather.get("location"),
            "current": weather.get("current"),
            "daily": weather.get("daily"),
            "outdoor_flags": weather.get("outdoor_flags"),
        }
    else:
        payload["weather"] = None
    if agenda:
        keep = ("id", "title", "due", "priority", "tags", "estimate_minutes", "notes", "days_overdue", "days_until_due")
        payload["agenda"] = {
            group: [{k: t.get(k) for k in keep if t.get(k) not in (None, "", [])} for t in agenda.get(group) or []]
            for group in ("overdue", "due_today", "upcoming", "no_due_date")
        }
        payload["agenda"]["stats"] = agenda.get("stats")
    else:
        payload["agenda"] = None
    return json.dumps(payload, ensure_ascii=False, indent=1)


@lru_cache(maxsize=1)
def _claude_client() -> anthropic.AsyncAnthropic:
    return anthropic.AsyncAnthropic(timeout=60.0, max_retries=2)


def claude_enabled() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY")) and os.getenv("DAYPULSE_LLM", "on").lower() != "off"


def claude_model() -> str:
    return os.getenv("CLAUDE_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


async def claude_briefing(state: BriefingState) -> tuple[str, str]:
    """Ask Claude for the briefing. Returns (markdown, model that served it)."""
    response = await _claude_client().beta.messages.create(
        model=claude_model(),
        max_tokens=8000,
        system=SYSTEM_PROMPT,
        thinking={"type": "adaptive"},
        output_config={"effort": os.getenv("CLAUDE_EFFORT", "low")},
        # Server-side fallback: if the model declines for policy reasons, the API retries
        # on its default fallback model inside the same call. Models without fallbacks ignore it.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": f"Write today's briefing from this data:\n\n{_compact_for_prompt(state)}"}],
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("Claude declined to write this briefing.")
    text = "".join(block.text for block in response.content if block.type == "text").strip()
    if not text:
        raise RuntimeError(f"Claude returned no text (stop reason: {response.stop_reason}).")
    return text, response.model


async def compose_briefing(state: BriefingState) -> dict[str, Any]:
    start = time.perf_counter()
    errors: list[str] = []
    if claude_enabled():
        try:
            text, model = await claude_briefing(state)
            return {
                "briefing": text,
                "source": "claude",
                "model": model,
                "trace": [{"node": "compose_briefing", "ms": _ms_since(start), "detail": f"Claude ({model})"}],
            }
        except anthropic.AuthenticationError:
            errors.append("Claude: the API key was rejected. Showing the template briefing.")
        except anthropic.RateLimitError:
            errors.append("Claude: rate limited. Showing the template briefing.")
        except anthropic.APIStatusError as exc:
            errors.append(f"Claude: API error {exc.status_code}. Showing the template briefing.")
        except anthropic.APIConnectionError:
            errors.append("Claude: could not connect. Showing the template briefing.")
        except RuntimeError as exc:
            errors.append(f"{exc} Showing the template briefing.")
        logger.warning("Claude briefing failed: %s", errors[-1])
    return {
        "briefing": template_briefing(state),
        "source": "template",
        "model": None,
        "errors": errors,
        "trace": [{"node": "compose_briefing", "ms": _ms_since(start), "detail": "Template (no LLM)"}],
    }


# ---------------------------------------------------------------------------
# Graph wiring and public API
# ---------------------------------------------------------------------------


@lru_cache(maxsize=1)
def build_graph():
    graph = StateGraph(BriefingState)
    graph.add_node("prepare", prepare)
    graph.add_node("fetch_weather", fetch_weather)
    graph.add_node("fetch_tasks", fetch_tasks)
    graph.add_node("compose_briefing", compose_briefing)

    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "fetch_weather")  # these two run in parallel
    graph.add_edge("prepare", "fetch_tasks")
    graph.add_edge(["fetch_weather", "fetch_tasks"], "compose_briefing")  # waits for both
    graph.add_edge("compose_briefing", END)
    return graph.compile()


async def arun_briefing(
    city: str, name: str | None = None, timezone: str | None = None, today: str | None = None
) -> dict[str, Any]:
    """Run the whole graph and return the final state as a plain dict."""
    if today:
        date.fromisoformat(today)  # raises ValueError for bad input before the graph starts
    start = time.perf_counter()
    initial: BriefingState = {"city": city, "name": name or "", "errors": [], "trace": []}
    if timezone:
        initial["timezone"] = timezone
    if today:
        initial["today"] = today
    final = await build_graph().ainvoke(initial)
    result = dict(final)
    result["elapsed_ms"] = _ms_since(start)
    return result


def run_briefing(
    city: str, name: str | None = None, timezone: str | None = None, today: str | None = None
) -> dict[str, Any]:
    """Sync wrapper around ``arun_briefing``."""
    return asyncio.run(arun_briefing(city, name=name, timezone=timezone, today=today))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Print a Daypulse briefing.")
    parser.add_argument("city", nargs="?", default=os.getenv("DAYPULSE_DEFAULT_CITY", "Bengaluru"))
    parser.add_argument("--name", default="")
    args = parser.parse_args()
    output = run_briefing(args.city, name=args.name)
    print(output["briefing"])
    print(f"\n-- source: {output['source']} · {output['elapsed_ms']} ms")
    for error in output.get("errors") or []:
        print(f"-- note: {error}")
