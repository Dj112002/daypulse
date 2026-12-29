"""Daypulse tests. No network and no API key needed:
the weather server and Claude are replaced with fakes; the tasks MCP server runs for real.

Run:  pytest -q
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "servers"))

import briefing_graph  # noqa: E402
import clock  # noqa: E402
import guard  # noqa: E402
import tasks_server  # noqa: E402
import weather_server  # noqa: E402

TODAY = date(2026, 12, 21)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def task_store(tmp_path, monkeypatch):
    """Point the tasks server at a temporary store with the sample tasks (dates relative to the day asked)."""
    store = tmp_path / "tasks.json"
    monkeypatch.setenv("DAYPULSE_TASKS_FILE", str(store))
    monkeypatch.setenv("DAYPULSE_SEED_FILE", str(ROOT / "data" / "sample_tasks.json"))
    tasks_server.seed_store()
    return store


FORECAST_PAYLOAD = {
    "timezone": "Asia/Kolkata",
    "current": {
        "time": "2026-12-21T08:00",
        "temperature_2m": 21.4,
        "apparent_temperature": 21.0,
        "relative_humidity_2m": 60,
        "wind_speed_10m": 8.0,
        "weather_code": 61,
    },
    "daily": {
        "time": ["2026-12-21", "2026-12-22"],
        "weather_code": [63, 1],
        "temperature_2m_max": [28.1, 29.0],
        "temperature_2m_min": [16.2, 15.8],
        "precipitation_probability_max": [80, 10],
        "sunrise": ["2026-12-21T06:58", "2026-12-22T06:58"],
        "sunset": ["2026-12-21T18:05", "2026-12-22T18:06"],
    },
}
LOCATION = {"name": "Pune", "region": "Maharashtra", "country": "India", "country_code": "IN",
            "latitude": 18.5, "longitude": 73.8, "timezone": "Asia/Kolkata"}


def fake_tools(weather=None, agenda=None, fail=()):
    """Replacement for briefing_graph.acall_tool."""

    async def _fake(server, tool, arguments=None):
        if server in fail:
            raise briefing_graph.McpToolError(f"{server}.{tool} failed: boom")
        if server == "weather":
            return weather or weather_server.parse_forecast(LOCATION, FORECAST_PAYLOAD)
        if server == "tasks":
            if agenda is not None:
                return agenda
            return tasks_server.build_agenda(tasks_server.load_tasks(), date.fromisoformat(arguments["today"]))
        raise AssertionError(server)

    return _fake


# ---------------------------------------------------------------------------
# Weather server (pure functions)
# ---------------------------------------------------------------------------


def test_weather_codes_and_city_query():
    assert weather_server.describe_weather_code(0) == "Clear sky"
    assert weather_server.describe_weather_code(None) == "Unknown"
    assert weather_server.describe_weather_code(1234) == "Weather code 1234"
    assert weather_server.split_city_query(" Pune , India") == ("Pune", "india")
    assert weather_server.split_city_query("London") == ("London", "")


def test_rank_matches_prefers_country_hint():
    matches = [
        {"name": "Hyderabad", "country": "Pakistan", "region": "Sindh", "country_code": "PK"},
        {"name": "Hyderabad", "country": "India", "region": "Telangana", "country_code": "IN"},
    ]
    assert weather_server.rank_matches(matches, "india")[0]["country"] == "India"
    assert weather_server.rank_matches(matches, "in")[0]["country_code"] == "IN"
    assert weather_server.rank_matches(matches, "")[0]["country"] == "Pakistan"


def test_parse_forecast_shapes_data_and_flags():
    parsed = weather_server.parse_forecast(LOCATION, FORECAST_PAYLOAD)
    assert parsed["current"]["description"] == "Light rain"
    assert len(parsed["daily"]) == 2
    assert parsed["daily"][0]["precipitation_probability_max"] == 80
    assert parsed["outdoor_flags"]["rain_likely"] is True
    assert parsed["outdoor_flags"]["hot"] is False
    assert "Pune" in parsed["summary"] and "80% chance of rain" in parsed["summary"]


def test_weather_rejects_empty_city():
    with pytest.raises(ValueError):
        asyncio.run(weather_server.get_weather("   "))


# ---------------------------------------------------------------------------
# Tasks server (functions + a real MCP round trip)
# ---------------------------------------------------------------------------


def test_seed_uses_relative_dates(task_store):
    tasks = {t["id"]: t for t in tasks_server.with_due_dates(tasks_server.load_tasks(), TODAY)}
    assert tasks["T-001"]["due"] == "2026-12-20"  # offset -1
    assert tasks["T-002"]["due"] == "2026-12-21"  # offset 0
    assert "due_offset_days" not in tasks["T-002"]


def test_demo_tasks_stay_current_without_reset(task_store):
    """Days after seeding, the demo still has overdue, due-today and upcoming tasks."""
    later = TODAY + timedelta(days=9)
    agenda = tasks_server.build_agenda(tasks_server.load_tasks(), later)
    assert [t["id"] for t in agenda["overdue"]] == ["T-001"]
    assert agenda["overdue"][0]["days_overdue"] == 1
    assert {t["id"] for t in agenda["due_today"]} == {"T-002", "T-003", "T-004"}
    # A user's own task keeps its fixed date.
    tasks_server.add_task("Fixed date", due=TODAY.isoformat())
    agenda = tasks_server.build_agenda(tasks_server.load_tasks(), later)
    assert any(t["title"] == "Fixed date" and t["days_overdue"] == 9 for t in agenda["overdue"])


def test_one_definition_of_today(task_store, monkeypatch):
    """The tasks server and the graph both get 'today' from clock.py, in DAYPULSE_TIMEZONE."""
    monkeypatch.setenv("DAYPULSE_TIMEZONE", "Pacific/Kiritimati")  # UTC+14: often a different date than UTC
    expected = clock.resolve_today()[0]
    assert tasks_server.parse_day(None) == expected
    assert briefing_graph.resolve_today(None) == (expected.isoformat(), "Pacific/Kiritimati")
    listed = {t["id"]: t for t in tasks_server.list_tasks("all")["tasks"]}
    assert listed["T-002"]["due"] == expected.isoformat()


def test_agenda_groups_tasks(task_store):
    agenda = tasks_server.build_agenda(tasks_server.load_tasks(), TODAY)
    assert [t["id"] for t in agenda["overdue"]] == ["T-001"]
    assert agenda["overdue"][0]["days_overdue"] == 1
    assert {t["id"] for t in agenda["due_today"]} == {"T-002", "T-003", "T-004"}
    assert agenda["due_today"][0]["priority"] == "high"  # sorted by priority
    assert [t["id"] for t in agenda["upcoming"]] == ["T-006", "T-005", "T-007"]
    assert agenda["later_count"] == 1  # T-008 is 10 days out
    assert agenda["stats"]["done"] == 1
    assert agenda["stats"]["minutes_due_today"] == 20 + 45 + 30 + 40


def test_add_and_complete_task(task_store):
    created = tasks_server.add_task("  Water   the plants ", due="2026-12-21", priority="LOW", tags=["Home", "home", "Out Door"])
    task = created["created"]
    assert task["id"] == "T-010"
    assert task["title"] == "Water the plants"
    assert task["tags"] == ["home", "out-door"]
    done = tasks_server.complete_task("t-010")
    assert done["completed"]["status"] == "done" and done["already_done"] is False
    assert tasks_server.complete_task("T-010")["already_done"] is True
    stored = json.loads(task_store.read_text())["tasks"]
    assert any(t["id"] == "T-010" and t["status"] == "done" for t in stored)


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"title": ""}, "Title"),
        ({"title": "x", "priority": "urgent"}, "priority"),
        ({"title": "x", "due": "21/12/2026"}, "YYYY-MM-DD"),
        ({"title": "x", "estimate_minutes": 0}, "estimate_minutes"),
    ],
)
def test_add_task_validation(task_store, kwargs, message):
    with pytest.raises(ValueError, match=message):
        tasks_server.add_task(**kwargs)


def test_complete_unknown_task(task_store):
    with pytest.raises(ValueError, match="No task"):
        tasks_server.complete_task("T-999")


def test_tasks_server_over_mcp(task_store):
    """Start the real tasks server as a subprocess and talk MCP to it."""
    agenda = asyncio.run(briefing_graph.acall_tool("tasks", "get_agenda", {"today": TODAY.isoformat()}))
    assert [t["id"] for t in agenda["overdue"]] == ["T-001"]

    with pytest.raises(briefing_graph.McpToolError, match="No task"):
        asyncio.run(briefing_graph.acall_tool("tasks", "complete_task", {"task_id": "T-404"}))


def test_simultaneous_adds_keep_every_task(task_store):
    """8 add_task calls at once, each in its own MCP server process: no lost tasks, no duplicate ids."""

    async def add_many() -> list[dict]:
        calls = [briefing_graph.acall_tool("tasks", "add_task", {"title": f"Parallel {i}"}) for i in range(8)]
        return await asyncio.gather(*calls)

    results = asyncio.run(add_many())
    ids = [r["created"]["id"] for r in results]
    assert len(set(ids)) == 8
    stored = tasks_server.load_tasks()
    assert len(stored) == 9 + 8
    assert len({t["id"] for t in stored}) == len(stored)
    assert {f"Parallel {i}" for i in range(8)} <= {t["title"] for t in stored}


def test_unknown_server_name():
    with pytest.raises(ValueError):
        asyncio.run(briefing_graph.acall_tool("calendar", "anything"))


# ---------------------------------------------------------------------------
# LangGraph pipeline
# ---------------------------------------------------------------------------


def test_graph_template_mode(task_store, monkeypatch):
    monkeypatch.setenv("DAYPULSE_LLM", "off")
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools())
    result = briefing_graph.run_briefing("Pune, India", name="Junaid", today=TODAY.isoformat())

    assert result["source"] == "template"
    assert result["today"] == "2026-12-21"
    for heading in ("### 🌤️ Weather", "### 🎯 Top priorities", "### 🗓️ Suggested plan", "### 👀 Coming up"):
        assert heading in result["briefing"]
    assert "Junaid" in result["briefing"]
    assert "[T-001]" in result["briefing"]
    # Rain is likely, so the outdoor tasks should be flagged.
    assert "consider moving it, rain is likely" in result["briefing"]
    nodes = [step["node"] for step in result["trace"]]
    assert nodes[0] == "prepare" and nodes[-1] == "compose_briefing"
    assert {"fetch_weather", "fetch_tasks"} <= set(nodes)
    assert result["errors"] == []


def test_graph_survives_failed_servers(monkeypatch):
    monkeypatch.setenv("DAYPULSE_LLM", "off")
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools(fail=("weather", "tasks")))
    result = briefing_graph.run_briefing("Nowhere", today=TODAY.isoformat())
    assert result["weather"] is None and result["agenda"] is None
    assert "Weather is unavailable" in result["briefing"]
    assert len(result["errors"]) == 2


def test_template_never_calls_missing_weather_good(task_store, monkeypatch):
    """Weather down, tasks fine: outdoor tasks get 'unknown', not 'good weather for it'."""
    monkeypatch.setenv("DAYPULSE_LLM", "off")
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools(fail=("weather",)))
    result = briefing_graph.run_briefing("Pune", today=TODAY.isoformat())
    briefing = result["briefing"]
    assert result["weather"] is None and result["agenda"] is not None
    assert "good weather" not in briefing.lower()
    assert "[T-003] 30-minute run" in briefing and "weather unknown" in briefing
    assert "never call the weather good" in briefing_graph.SYSTEM_PROMPT


def test_graph_defaults_blank_city(task_store, monkeypatch):
    monkeypatch.setenv("DAYPULSE_LLM", "off")
    monkeypatch.setenv("DAYPULSE_DEFAULT_CITY", "Mumbai")
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools())
    result = briefing_graph.run_briefing("   ", today=TODAY.isoformat())
    assert result["city"] == "Mumbai"
    assert any("No city given" in e for e in result["errors"])


def test_resolve_today_with_bad_timezone():
    today, tz_name = briefing_graph.resolve_today("Not/AZone")
    assert tz_name == "server local time"
    date.fromisoformat(today)


class FakeMessages:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


def fake_claude(monkeypatch, response):
    messages = FakeMessages(response)
    client = SimpleNamespace(beta=SimpleNamespace(messages=messages))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("DAYPULSE_LLM", "on")
    monkeypatch.setattr(briefing_graph, "_claude_client", lambda: client)
    return messages


def test_graph_uses_claude_when_configured(task_store, monkeypatch):
    response = SimpleNamespace(
        stop_reason="end_turn",
        model="claude-haiku-5-5",
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text="Hello! ### 🌤️ Weather")],
    )
    messages = fake_claude(monkeypatch, response)
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools())
    result = briefing_graph.run_briefing("Pune", today=TODAY.isoformat())

    assert result["source"] == "claude"
    assert result["model"] == "claude-haiku-5-5"
    assert result["briefing"] == "Hello! ### 🌤️ Weather"
    call = messages.calls[0]
    assert call["thinking"] == {"type": "adaptive"}
    assert call["fallbacks"] == "default"
    prompt = call["messages"][0]["content"]
    assert '"T-001"' in prompt and '"Pune"' in prompt


def test_graph_falls_back_when_claude_refuses(task_store, monkeypatch):
    fake_claude(monkeypatch, SimpleNamespace(stop_reason="refusal", model="claude-haiku-5-5", content=[]))
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools())
    result = briefing_graph.run_briefing("Pune", today=TODAY.isoformat())
    assert result["source"] == "template"
    assert any("declined" in e for e in result["errors"])


# ---------------------------------------------------------------------------
# FastAPI
# ---------------------------------------------------------------------------


@pytest.fixture
def api_client(task_store, monkeypatch):
    from fastapi.testclient import TestClient

    import api

    monkeypatch.setenv("DAYPULSE_LLM", "off")
    monkeypatch.setenv("DAYPULSE_API_KEY", API_KEY)
    monkeypatch.setattr(briefing_graph, "acall_tool", fake_tools())
    api.briefing_limiter.reset()
    return TestClient(api.app, headers={"X-API-Key": API_KEY})


API_KEY = "test-secret-key"


def test_api_meta_and_favicon(api_client):
    assert api_client.get("/health").json()["status"] == "ok"
    assert api_client.get("/").json()["name"] == "Daypulse"
    for path in ("/favicon.ico", "/favicon.svg"):
        response = api_client.get(path)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("image/svg+xml")
        assert b"<svg" in response.content


def test_api_briefing(api_client):
    response = api_client.post("/briefing", json={"city": "Pune", "name": "Junaid", "today": "2026-12-21"})
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "template"
    assert "### 🎯 Top priorities" in body["briefing"]
    assert body["agenda"]["stats"]["open"] == 8


def test_api_validation(api_client):
    assert api_client.post("/briefing", json={"city": "   "}).status_code == 422
    assert api_client.post("/briefing", json={"city": "Pune", "today": "not-a-date"}).status_code == 422
    assert api_client.post("/tasks", json={"title": "x", "priority": "urgent"}).status_code == 422


def test_api_tasks_routes_use_real_mcp_server(api_client):
    created = api_client.post("/tasks", json={"title": "Write README", "due": "2026-12-21", "priority": "high"})
    assert created.status_code == 201
    task_id = created.json()["created"]["id"]
    assert api_client.post(f"/tasks/{task_id}/complete").json()["completed"]["status"] == "done"
    assert api_client.post("/tasks/T-999/complete").status_code == 404
    listed = api_client.get("/tasks", params={"status": "done"}).json()
    assert task_id in {t["id"] for t in listed["tasks"]}


def test_api_write_routes_need_the_key(api_client, monkeypatch):
    task = {"title": "Sneaky"}
    assert api_client.post("/tasks", json=task, headers={"X-API-Key": "wrong"}).status_code == 401
    assert api_client.post("/tasks/T-002/complete", headers={"X-API-Key": ""}).status_code == 401
    # No key configured on the server: writes are switched off, not open.
    monkeypatch.delenv("DAYPULSE_API_KEY")
    response = api_client.post("/tasks", json=task)
    assert response.status_code == 503 and "DAYPULSE_API_KEY" in response.json()["detail"]
    assert "Sneaky" not in {t["title"] for t in tasks_server.load_tasks()}
    # Reads stay public.
    assert api_client.get("/tasks", headers={"X-API-Key": ""}).status_code == 200


def test_api_briefing_is_rate_limited(api_client, monkeypatch):
    monkeypatch.setenv("DAYPULSE_BRIEFINGS_PER_MINUTE", "2")
    body = {"city": "Pune", "today": "2026-12-21"}
    assert [api_client.post("/briefing", json=body).status_code for _ in range(2)] == [200, 200]
    blocked = api_client.post("/briefing", json=body)
    assert blocked.status_code == 429 and int(blocked.headers["Retry-After"]) >= 1
    # Another client still gets through.
    other = api_client.post("/briefing", json=body, headers={"X-Forwarded-For": "203.0.113.9:5555"})
    assert other.status_code == 200


def test_rate_limiter_windows(monkeypatch):
    limiter = guard.RateLimiter(per_minute=2, per_hour=3)
    assert limiter.check("a", now=0) == 0 and limiter.check("a", now=1) == 0
    assert limiter.check("a", now=2) == pytest.approx(58)  # per-client limit
    assert limiter.check("a", now=61) == 0  # window slid
    assert limiter.check("b", now=62) > 0  # hourly total of 3 reached
    assert limiter.check("b", now=3601) == 0
    monkeypatch.setenv("DAYPULSE_BRIEFINGS_PER_MINUTE", "not-a-number")
    assert guard.RateLimiter().per_minute == guard.DEFAULT_PER_MINUTE  # bad setting -> safe default
