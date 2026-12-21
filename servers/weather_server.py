"""Daypulse weather MCP server.

A small Model Context Protocol server that exposes weather tools backed by the
free Open-Meteo API (https://open-meteo.com, no API key needed).

Run it on its own (it speaks MCP over stdin/stdout):

    python servers/weather_server.py

The LangGraph app in ``briefing_graph.py`` starts it as a subprocess and calls
its tools through an MCP client, so the app never talks to Open-Meteo directly.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HTTP_TIMEOUT = float(os.getenv("DAYPULSE_HTTP_TIMEOUT", "10"))
MAX_CITY_LENGTH = 80

# WMO weather interpretation codes used by Open-Meteo.
WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Light freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers",
    81: "Showers",
    82: "Violent showers",
    85: "Light snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with light hail",
    99: "Thunderstorm with heavy hail",
}

WET_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
SNOW_CODES = {71, 73, 75, 77, 85, 86}


class InputError(ToolError, ValueError):
    """Bad input. As a ToolError, MCP sends this message back to the client (other exceptions are hidden)."""

mcp = MCPServer(
    "daypulse-weather",
    log_level="WARNING",  # keep stderr quiet; the host app logs failures
    instructions=(
        "Weather tools for the Daypulse daily briefing. Use search_city to resolve a "
        "place name, and get_weather for current conditions plus a short daily forecast."
    ),
)


def describe_weather_code(code: int | None) -> str:
    """Turn a WMO weather code into a short human label."""
    if code is None:
        return "Unknown"
    return WMO_CODES.get(int(code), f"Weather code {code}")


def _clean_city(city: str) -> str:
    cleaned = " ".join((city or "").split())
    if not cleaned:
        raise InputError("City must not be empty.")
    if len(cleaned) > MAX_CITY_LENGTH:
        raise InputError(f"City must be at most {MAX_CITY_LENGTH} characters.")
    return cleaned


def build_outdoor_flags(today: dict[str, Any], current: dict[str, Any]) -> dict[str, bool]:
    """Simple yes/no signals the briefing uses to plan outdoor tasks."""
    code = today.get("weather_code")
    rain_chance = today.get("precipitation_probability_max") or 0
    high = today.get("temperature_max")
    low = today.get("temperature_min")
    wind = current.get("wind_speed_kmh") or 0
    return {
        "rain_likely": rain_chance >= 50 or code in WET_CODES,
        "snow_likely": code in SNOW_CODES,
        "hot": high is not None and high >= 33,
        "cold": low is not None and low <= 5,
        "windy": wind >= 35,
    }


def summarize_forecast(location: dict[str, Any], current: dict[str, Any], daily: list[dict[str, Any]]) -> str:
    """One-sentence summary for today, used as a fallback and in the UI."""
    if not daily:
        return f"No forecast available for {location.get('name', 'this location')}."
    today = daily[0]
    parts = [
        f"{location['name']}: {current.get('description', today['description']).lower()}",
        f"{current.get('temperature_c')}°C now (feels like {current.get('feels_like_c')}°C)",
        f"high {today['temperature_max']}°C / low {today['temperature_min']}°C",
    ]
    rain = today.get("precipitation_probability_max")
    if rain is not None:
        parts.append(f"{rain}% chance of rain")
    return ", ".join(parts) + "."


def parse_forecast(location: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """Convert the raw Open-Meteo response into a compact, stable shape."""
    raw_current = payload.get("current") or {}
    current = {
        "time": raw_current.get("time"),
        "temperature_c": raw_current.get("temperature_2m"),
        "feels_like_c": raw_current.get("apparent_temperature"),
        "humidity_pct": raw_current.get("relative_humidity_2m"),
        "wind_speed_kmh": raw_current.get("wind_speed_10m"),
        "weather_code": raw_current.get("weather_code"),
        "description": describe_weather_code(raw_current.get("weather_code")),
    }

    raw_daily = payload.get("daily") or {}
    dates = raw_daily.get("time") or []

    def column(name: str) -> list[Any]:
        values = raw_daily.get(name) or []
        return list(values) + [None] * (len(dates) - len(values))

    codes = column("weather_code")
    highs = column("temperature_2m_max")
    lows = column("temperature_2m_min")
    rain = column("precipitation_probability_max")
    sunrise = column("sunrise")
    sunset = column("sunset")

    daily = [
        {
            "date": dates[i],
            "weather_code": codes[i],
            "description": describe_weather_code(codes[i]),
            "temperature_max": highs[i],
            "temperature_min": lows[i],
            "precipitation_probability_max": rain[i],
            "sunrise": sunrise[i],
            "sunset": sunset[i],
        }
        for i in range(len(dates))
    ]

    flags = build_outdoor_flags(daily[0], current) if daily else {}
    return {
        "location": location,
        "timezone": payload.get("timezone"),
        "current": current,
        "daily": daily,
        "outdoor_flags": flags,
        "summary": summarize_forecast(location, current, daily),
        "source": "Open-Meteo",
    }


def split_city_query(city: str) -> tuple[str, str]:
    """'Pune, India' -> ('Pune', 'india'). Open-Meteo only matches the place name itself."""
    name, _, hint = city.partition(",")
    return name.strip(), hint.strip().lower()


def rank_matches(matches: list[dict[str, Any]], hint: str) -> list[dict[str, Any]]:
    """Move matches whose region/country fits the hint (e.g. 'india', 'IN', 'Maharashtra') to the front."""
    if not hint:
        return matches

    def fits(item: dict[str, Any]) -> bool:
        fields = [str(f).lower() for f in (item.get("country"), item.get("region"), item.get("country_code")) if f]
        # Exact match always counts; substring only for longer hints, so 'in' doesn't match 'Sindh'.
        return any(hint == field or (len(hint) > 3 and hint in field) for field in fields)

    return [m for m in matches if fits(m)] + [m for m in matches if not fits(m)]


async def _geocode(client: httpx.AsyncClient, city: str, count: int) -> list[dict[str, Any]]:
    name, hint = split_city_query(city)
    if not name:
        raise InputError("City must not be empty.")
    response = await client.get(
        GEOCODE_URL,
        params={"name": name, "count": max(count, 10) if hint else count, "language": "en", "format": "json"},
    )
    response.raise_for_status()
    results = response.json().get("results") or []
    matches = [
        {
            "name": item.get("name"),
            "region": item.get("admin1"),
            "country": item.get("country"),
            "country_code": item.get("country_code"),
            "latitude": item.get("latitude"),
            "longitude": item.get("longitude"),
            "timezone": item.get("timezone"),
        }
        for item in results
    ]
    return rank_matches(matches, hint)[:count]


@mcp.tool()
async def search_city(city: str, limit: int = 5) -> dict[str, Any]:
    """Find places matching a city name. Returns name, region, country and coordinates."""
    city = _clean_city(city)
    limit = max(1, min(int(limit), 10))
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            matches = await _geocode(client, city, limit)
    except httpx.HTTPError as exc:
        raise ToolError(f"Weather service unavailable ({type(exc).__name__}). Try again shortly.") from exc
    return {"query": city, "matches": matches}


@mcp.tool()
async def get_weather(city: str, days: int = 3) -> dict[str, Any]:
    """Current weather and a daily forecast (1-7 days) for a city, with outdoor-planning flags."""
    city = _clean_city(city)
    days = max(1, min(int(days), 7))
    try:
        return await _fetch_weather(city, days)
    except httpx.HTTPError as exc:
        raise ToolError(f"Weather service unavailable ({type(exc).__name__}). Try again shortly.") from exc


async def _fetch_weather(city: str, days: int) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
        matches = await _geocode(client, city, 1)
        if not matches:
            raise InputError(f"Could not find a place called '{city}'. Try adding the country, e.g. 'Pune, India'.")
        location = matches[0]
        response = await client.get(
            FORECAST_URL,
            params={
                "latitude": location["latitude"],
                "longitude": location["longitude"],
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": (
                    "weather_code,temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,sunrise,sunset"
                ),
                "timezone": "auto",
                "forecast_days": days,
            },
        )
        response.raise_for_status()
    return parse_forecast(location, response.json())


if __name__ == "__main__":
    mcp.run()
