"""
One clock for the whole backend: current time and the company's time zone.

    now()          current time (UTC, with zone)
    local(dt)      the same moment in the company's time zone
    now_text()     "Montag, 14.12.2026, 15:08 Uhr (Europe/Berlin, UTC+01:00)" for the prompts

The LLM does not know the current date and time. Every prompt that plans
dates (Investigator, Planner, Replanner, Action Preparer) gets now_text().
Times without zone (e.g. "15:02" from the chat) mean the company's time
zone, not UTC (autonomy/agenda.py).

TIMEZONE in .env (default Europe/Berlin). Later a simulated clock can
replace now() here.
"""

import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


TIMEZONE = os.getenv("TIMEZONE") or "Europe/Berlin"
TZ = ZoneInfo(TIMEZONE)
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


def now() -> datetime:
    return datetime.now(timezone.utc)


def local(value: datetime | None = None) -> datetime:
    value = value or now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TZ)


def local_text(value: datetime) -> str:
    """'14.12.2026 15:08'"""
    return local(value).strftime("%d.%m.%Y %H:%M")


def now_text() -> str:
    current = local()
    offset = current.strftime("%z")
    return (f"{WEEKDAYS[current.weekday()]}, {current:%d.%m.%Y}, {current:%H:%M} Uhr "
            f"({TIMEZONE}, UTC{offset[:3]}:{offset[3:]}); as ISO: {current.isoformat(timespec='minutes')}")


def iso_utc(value) -> str | None:
    """
    Timestamp for the frontend, always with zone. Database columns without
    zone (timestamp) hold UTC: without the zone the browser would read them
    as local time (one hour off in Germany).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return str(value)
