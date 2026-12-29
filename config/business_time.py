"""
Business time next to the real time (sql/016_business_time.sql).

created_at is the real time of a row, business_at the time in the bakery
(the simulated clock, config/clock.py). The database fills business_at
itself (DEFAULT public.business_now()). Reading code shows the business
time with

    column("process_list")          -> "COALESCE(business_at, created_at)"
    select_list(COLUMNS, "table")   -> the column list with created_at replaced

Old rows without business_at show created_at. Without sql/016 (column
missing) everything stays on created_at, nothing breaks. Order by the real
created_at: it always counts up, the simulated clock can be set back.

Agent history events get "business_at" in Agent/state.py (stamp()).
"""

import logging
import threading
import time

from config import clock


logger = logging.getLogger(__name__)

RECHECK_SECONDS = 60.0

# created_at without time zone (holds UTC): read as UTC next to business_at
NAIVE_UTC = {"chat_messages"}

_known: dict[str, tuple[bool, float]] = {}
_lock = threading.Lock()


def _db():
    from config.db_connection import db
    return db


def has_column(table: str) -> bool:
    """Whether public.<table> has business_at (cached; a missing column is checked again)."""
    with _lock:
        known = _known.get(table)
        if known and (known[0] or time.monotonic() - known[1] < RECHECK_SECONDS):
            return known[0]
    try:
        rows = _db().execute(
            "SELECT 1 FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = %s AND column_name = 'business_at'",
            (table,))
        present = bool(rows)
    except Exception as exc:
        logger.debug("business_at check for %s failed: %s", table, exc)
        present = False
    with _lock:
        _known[table] = (present, time.monotonic())
    return present


def clear_cache() -> None:
    with _lock:
        _known.clear()


def column(table: str, real: str = "created_at") -> str:
    """SQL expression for the business time of a row of this table."""
    if not has_column(table):
        return real
    if table in NAIVE_UTC:
        return f"COALESCE(business_at, {real} AT TIME ZONE 'UTC')"
    return f"COALESCE(business_at, {real})"


def select_list(columns, table: str, real: str = "created_at") -> str:
    """Column list for SELECT, the real time column replaced by the business time."""
    expression = column(table, real)
    return ", ".join(expression if c == real else c for c in columns)


def stamp() -> str:
    """Business time for a history event (simulated if SIM_CLOCK=on)."""
    return clock.now().isoformat()


def sync_database_clock() -> None:
    """
    Tells the database whether the simulated clock is on (sim_clock.active),
    so its DEFAULT business_at follows the same clock as this backend.
    Called at startup; without sql/014 or sql/016 nothing happens.
    """
    try:
        _db().execute("UPDATE public.sim_clock SET active = %s WHERE id = 1", (clock.sim_enabled(),))
    except Exception as exc:
        logger.info("Business time in the database not synced (%s). Run sql/016_business_time.sql.",
                    type(exc).__name__)
