"""
One clock for the whole backend: current time and the company's time zone.

    now()          current time (UTC, with zone) - simulated if SIM_CLOCK=on
    today()        current date in the company's time zone
    real_now()     the real time (technical timestamps, retries, caches)
    local(dt)      the same moment in the company's time zone
    now_text()     "Montag, 14.12.2026, 15:08 Uhr (Europe/Berlin, UTC+01:00)" for the prompts

The LLM does not know the current date and time. Every prompt that plans
dates (Investigator, Planner, Replanner, Action Preparer) gets now_text().
Times without zone (e.g. "15:02" from the chat) mean the company's time
zone, not UTC (autonomy/agenda.py).

Simulated clock (SIM_CLOCK=on in .env, table public.sim_clock, sql/014):
one row for everybody, nothing counts up. Every backend computes

    simulated = sim_anchor + (real time - real_anchor) * speed

so all team members see the same time. Changing the speed, pausing or
jumping sets a new anchor (state(), set_clock()). The row is read at most
once per CACHE_SECONDS. Without SIM_CLOCK, or if the table cannot be read,
now() is the real time.

TIMEZONE in .env (default Europe/Berlin).
"""

import logging
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


logger = logging.getLogger(__name__)

TIMEZONE = os.getenv("TIMEZONE") or "Europe/Berlin"
TZ = ZoneInfo(TIMEZONE)
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")

CACHE_SECONDS = 1.0
MAX_SPEED = 36000            # 0.1 s real = 1 h simulated
DEFAULT_SPEED = 120          # 30 s real = 1 h simulated

_cache: dict = {"at": -1e9, "state": None}
_lock = threading.Lock()
_warned = False


def sim_enabled() -> bool:
    """SIM_CLOCK=on in .env switches the simulated clock on."""
    return (os.getenv("SIM_CLOCK") or "off").strip().lower() in ("on", "1", "true", "yes")


def real_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _db():
    from config.db_connection import db
    return db


def _read_state() -> dict | None:
    rows = _db().execute(
        "SELECT sim_anchor, real_anchor, speed, paused, updated_at FROM public.sim_clock WHERE id = 1")
    if not rows:
        return None
    sim_anchor, real_anchor, speed, paused, updated_at = rows[0]
    return {"sim_anchor": _utc(sim_anchor), "real_anchor": _utc(real_anchor),
            "speed": float(speed), "paused": bool(paused), "updated_at": updated_at}


def state(fresh: bool = False) -> dict | None:
    """The clock row (cached CACHE_SECONDS), or None if it cannot be read."""
    global _warned
    with _lock:
        if not fresh and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["state"]
    try:
        current = _read_state()
    except Exception as exc:                     # no table yet: real time, warn once
        if not _warned:
            logger.warning("Simulated clock unavailable (%s: %s); using the real time. "
                           "Run sql/014_sim_clock.sql.", type(exc).__name__, exc)
            _warned = True
        current = None
    with _lock:
        _cache.update(at=time.monotonic(), state=current)
    return current


def clear_cache() -> None:
    with _lock:
        _cache.update(at=-1e9, state=None)


def simulated(row: dict, real: datetime | None = None) -> datetime:
    """The simulated time of a clock row at a real moment."""
    if row["paused"]:
        return row["sim_anchor"]
    elapsed = ((real or real_now()) - row["real_anchor"]).total_seconds()
    return row["sim_anchor"] + timedelta(seconds=elapsed * row["speed"])


def now() -> datetime:
    if not sim_enabled():
        return real_now()
    row = state()
    return simulated(row) if row else real_now()


def local(value: datetime | None = None) -> datetime:
    value = value or now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TZ)


def today() -> date:
    """Current business date in the company's time zone (simulated if on)."""
    return local().date()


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


# ------------------------------------------------------------ control (api/clock_routes.py)

def now_text_of(value: datetime) -> str:
    current = local(value)
    return f"{WEEKDAYS[current.weekday()]}, {current:%d.%m.%Y}, {current:%H:%M} Uhr"


def status() -> dict:
    """What the frontend shows: simulated time, speed, paused."""
    real = real_now()
    row = state(fresh=True) if sim_enabled() else None
    current = simulated(row, real) if row else real
    speed = row["speed"] if row else 1.0
    return {
        "enabled": sim_enabled(),
        "available": row is not None,
        "now": current.isoformat(),
        "local": local(current).isoformat(),
        "text": now_text_of(current),
        "real_now": real.isoformat(),
        "speed": speed,
        "seconds_per_hour": round(3600 / speed, 3),
        "paused": bool(row["paused"]) if row else False,
    }


def set_clock(*, speed: float | None = None, paused: bool | None = None,
              jump_hours: float | None = None, set_time: datetime | None = None) -> dict:
    """
    Change the shared clock: speed (simulated s per real s), pause/run,
    jump forward, or set a time. A new anchor at the current simulated
    time, so the clock never jumps by itself.
    """
    if not sim_enabled():
        raise RuntimeError("The simulated clock is off (SIM_CLOCK=on in .env).")
    row = state(fresh=True)
    if row is None:
        raise RuntimeError("Table public.sim_clock is missing (run sql/014_sim_clock.sql).")

    real = real_now()
    current = simulated(row, real)
    if set_time is not None:
        current = _utc(set_time)
    if jump_hours:
        if not -24 * 365 <= float(jump_hours) <= 24 * 365:
            raise ValueError("jump_hours must be within one year.")
        current = current + timedelta(hours=float(jump_hours))
    new_speed = row["speed"] if speed is None else float(speed)
    if not 0 < new_speed <= MAX_SPEED:
        raise ValueError(f"speed must be > 0 and <= {MAX_SPEED}.")
    new_paused = row["paused"] if paused is None else bool(paused)

    _db().execute(
        "UPDATE public.sim_clock SET sim_anchor = %s, real_anchor = %s, speed = %s, paused = %s, "
        "updated_at = NOW() WHERE id = 1",
        (current, real, new_speed, new_paused))
    clear_cache()
    logger.info("Simulated clock: %s, speed %s, paused %s", current.isoformat(), new_speed, new_paused)
    return status()
