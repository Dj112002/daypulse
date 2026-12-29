"""One definition of "today" for every part of Daypulse.

The briefing graph and the tasks MCP server both call ``resolve_today`` so they
always agree on the date. The time zone comes from the caller, else the
``DAYPULSE_TIMEZONE`` setting (servers often run in UTC), else server local time.
"""

from __future__ import annotations

import logging
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("daypulse.clock")

SERVER_LOCAL = "server local time"


def resolve_today(timezone: str | None = None) -> tuple[date, str]:
    """Return (today's date, time zone name actually used)."""
    tz_name = (timezone or os.getenv("DAYPULSE_TIMEZONE") or "").strip()
    if tz_name:
        try:
            return datetime.now(ZoneInfo(tz_name)).date(), tz_name
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("Unknown timezone %r, using server local date", tz_name)
    return date.today(), SERVER_LOCAL
