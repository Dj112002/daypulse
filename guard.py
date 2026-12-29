"""Daypulse - protection for the public app.

* ``check_api_key``: write routes need ``X-API-Key`` matching ``DAYPULSE_API_KEY``.
  If the setting is missing, writes are switched off (fail closed), never open.
* ``RateLimiter``: an in-memory sliding-window limit on briefings, because every
  briefing can spend Claude credit. One process serves the app (Azure F1, one
  container), so memory is enough; the API and the Streamlit UI each use one.

Settings (all optional):
    DAYPULSE_API_KEY                  secret for POST /tasks and POST /tasks/{id}/complete
    DAYPULSE_BRIEFINGS_PER_MINUTE     per client (IP in the API, browser session in Streamlit), default 5
    DAYPULSE_BRIEFINGS_PER_HOUR       across all clients, default 60
"""

from __future__ import annotations

import os
import secrets
import threading
import time
from collections import defaultdict, deque

DEFAULT_PER_MINUTE = 5
DEFAULT_PER_HOUR = 60


def _int_setting(name: str, default: int) -> int:
    """A positive int from the environment; bad or missing values fall back to the safe default."""
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


class ApiKeyError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def check_api_key(supplied: str | None) -> None:
    """Raise ApiKeyError unless the supplied key matches DAYPULSE_API_KEY."""
    expected = os.getenv("DAYPULSE_API_KEY", "").strip()
    if not expected:
        raise ApiKeyError(503, "Write routes are disabled: the server has no DAYPULSE_API_KEY set.")
    if not supplied or not secrets.compare_digest(supplied.encode(), expected.encode()):
        raise ApiKeyError(401, "Missing or invalid X-API-Key header.")


class RateLimiter:
    """Sliding-window limits: N per minute per client, M per hour in total."""

    def __init__(self, per_minute: int | None = None, per_hour: int | None = None) -> None:
        self._per_minute = per_minute
        self._per_hour = per_hour
        self._clients: dict[str, deque[float]] = defaultdict(deque)
        self._all: deque[float] = deque()
        self._lock = threading.Lock()

    @property
    def per_minute(self) -> int:
        return self._per_minute or _int_setting("DAYPULSE_BRIEFINGS_PER_MINUTE", DEFAULT_PER_MINUTE)

    @property
    def per_hour(self) -> int:
        return self._per_hour or _int_setting("DAYPULSE_BRIEFINGS_PER_HOUR", DEFAULT_PER_HOUR)

    def check(self, client: str, now: float | None = None) -> float:
        """Record one request. Returns 0 if allowed, else seconds to wait before retrying."""
        now = time.monotonic() if now is None else now
        with self._lock:
            hits = self._clients[client]
            while hits and now - hits[0] >= 60:
                hits.popleft()
            while self._all and now - self._all[0] >= 3600:
                self._all.popleft()
            if len(hits) >= self.per_minute:
                return 60 - (now - hits[0])
            if len(self._all) >= self.per_hour:
                return 3600 - (now - self._all[0])
            hits.append(now)
            self._all.append(now)
            if len(self._clients) > 1000:  # forget idle clients so memory stays small
                for key in [k for k, v in self._clients.items() if not v or now - v[-1] >= 60]:
                    del self._clients[key]
            return 0.0

    def reset(self) -> None:
        with self._lock:
            self._clients.clear()
            self._all.clear()
