"""
Follow-ups (Wiedervorlagen): table public.agenda (sql/006).

The agent sets a follow-up with the tool followup_create
("look at process X again on 28.12.: has the rest of the flour arrived?").
There is NO stored action: when it is due, the agent looks at the
situation again (it may have changed) and decides then.

    create(process_id, due_at, reason)   new follow-up (limits below)
    cancel(followup_id, process_id)      no longer needed
    of_process(process_id)               open follow-ups of a process
    run_due(now)                         hands every due follow-up to its process

run_due() is called by POST /agenda/run-due (manual, for tests and demos)
and later by the scheduler loop (autonomy/scheduler.py, next step).

Limits: due date in the future and at most MAX_DAYS ahead, at most
MAX_OPEN open follow-ups per process (no endless loops).

Tests use MemoryBackend (Tests/conftest.py).
"""

import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from config import clock


MAX_OPEN = 5
MAX_DAYS = 60
COLUMNS = ("id", "process_id", "due_at", "reason", "status", "created_by",
           "created_at", "done_at", "result")


def now() -> datetime:
    """Current time (config/clock.py, so a simulated clock can replace it later)."""
    return clock.now()


def parse_due(value: str, current: datetime | None = None) -> datetime:
    """
    '2026-12-28', '2026-12-28T08:00', '2026-12-28 08:00' or an ISO time
    with zone. A date alone means 08:00. Times without zone are local time
    of the company (config/clock.py, e.g. Europe/Berlin), not UTC.
    Returned in UTC.
    """

    text = str(value or "").strip()
    if not text:
        raise ValueError("due_at is empty.")
    try:
        due = datetime.fromisoformat(text.replace(" ", "T").replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"due_at '{text}' is not a date (YYYY-MM-DD or YYYY-MM-DDTHH:MM).") from exc
    if len(text) == 10:
        due = due.replace(hour=8, minute=0)
    if due.tzinfo is None:
        due = due.replace(tzinfo=clock.TZ)
    return due.astimezone(timezone.utc)


def _row(values) -> dict[str, Any]:
    row = dict(zip(COLUMNS, values))
    for key in ("id", "process_id"):
        if row.get(key) is not None:
            row[key] = str(row[key])
    for key in ("due_at", "created_at", "done_at"):
        if isinstance(row.get(key), datetime):
            row[key] = row[key].isoformat()
    return row


class PostgresBackend:

    def _db(self):
        from config.db_connection import db
        return db

    def add(self, process_id, due_at, reason, created_by) -> str:
        rows = self._db().execute(
            "INSERT INTO public.agenda (process_id, due_at, reason, created_by) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (process_id, due_at, reason, created_by))
        return str(rows[0][0])

    def open_of(self, process_id) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.agenda "
            "WHERE process_id = %s AND status = 'pending' ORDER BY due_at", (process_id,)) or []
        return [_row(r) for r in rows]

    def all_of(self, process_id) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.agenda "
            "WHERE process_id = %s ORDER BY due_at", (process_id,)) or []
        return [_row(r) for r in rows]

    def upcoming(self, limit=100) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.agenda WHERE status IN ('pending', 'running') "
            "ORDER BY due_at LIMIT %s", (limit,)) or []
        return [_row(r) for r in rows]

    def due(self, current) -> list[dict[str, Any]]:

        rows = self._db().execute(
            f"""
            SELECT {', '.join(COLUMNS)}, wait_key

            FROM public.agenda

            WHERE status = 'pending'
            AND due_at <= %s

            ORDER BY due_at
            """,
            (current,),
        ) or []

        return [
            {
                **_row(row[:-1]),
                "wait_key": row[-1],
            }
            for row in rows
        ]

    def claim(self, followup_id, from_status, to_status, result=None) -> bool:
        """Changes the status only if it is still from_status (atomic)."""
        # done_at in business time, like due_at (simulated clock)
        finished = now() if to_status in ("done", "cancelled") else None
        return bool(self._db().execute(
            "UPDATE public.agenda SET status = %s, result = COALESCE(%s, result), "
            "done_at = COALESCE(%s, done_at) WHERE id = %s AND status = %s RETURNING id",
            (to_status, result, finished, int(followup_id), from_status)))

    def get(self, followup_id) -> dict[str, Any] | None:
        if not str(followup_id).isdigit():
            return None
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.agenda WHERE id = %s", (int(followup_id),))
        return _row(rows[0]) if rows else None


class MemoryBackend:

    def __init__(self):
        self.rows: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.next_id = 1

    def add(self, process_id, due_at, reason, created_by):
        with self.lock:
            followup_id = str(self.next_id)
            self.next_id += 1
            self.rows[followup_id] = {
                "id": followup_id, "process_id": process_id, "due_at": due_at.isoformat(),
                "reason": reason, "status": "pending", "created_by": created_by,
                "created_at": now().isoformat(), "done_at": None, "result": None,
            }
            return followup_id

    def open_of(self, process_id):
        return sorted((dict(r) for r in self.rows.values()
                       if r["process_id"] == process_id and r["status"] == "pending"),
                      key=lambda r: r["due_at"])

    def all_of(self, process_id):
        return sorted((dict(r) for r in self.rows.values() if r["process_id"] == process_id),
                      key=lambda r: r["due_at"])

    def upcoming(self, limit=100):
        return sorted((dict(r) for r in self.rows.values() if r["status"] in ("pending", "running")),
                      key=lambda r: r["due_at"])[:limit]

    def due(self, current):
        return sorted((dict(r) for r in self.rows.values()
                       if r["status"] == "pending" and datetime.fromisoformat(r["due_at"]) <= current),
                      key=lambda r: r["due_at"])

    def claim(self, followup_id, from_status, to_status, result=None):
        with self.lock:
            row = self.rows.get(str(followup_id))
            if not row or row["status"] != from_status:
                return False
            row["status"] = to_status
            if result is not None:
                row["result"] = result
            if to_status in ("done", "cancelled"):
                row["done_at"] = now().isoformat()
            return True

    def get(self, followup_id):
        row = self.rows.get(str(followup_id))
        return dict(row) if row else None


_backend = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend


# ------------------------------------------------------------ operations

def deliver_automatic_deadline(
    row: dict[str, Any],
    deliver,
) -> str:
    """Deliver a follow-up for a specific waiting point."""

    from autonomy import wait_deadlines

    if not wait_deadlines.enabled():

        return "busy"

    return deliver(
        row["process_id"],
        message_for(row),
        "followup",
        expected_wait_key=row["wait_key"],
    )

def create(process_id: str, due_at: str, reason: str, created_by: str = "agent",
           current: datetime | None = None) -> dict[str, Any]:
    """New follow-up. Raises ValueError if a limit is violated."""

    if not process_id:
        raise ValueError("A follow-up needs a process.")
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ValueError("reason must say what to check, e.g. 'Check whether the rest of the flour arrived'.")

    current = current or now()
    due = parse_due(due_at, current)
    if due <= current:
        raise ValueError(f"due_at {clock.local_text(due)} is not in the future "
                         f"(now: {clock.local_text(current)}, {clock.TIMEZONE}).")
    if due > current + timedelta(days=MAX_DAYS):
        raise ValueError(f"due_at is more than {MAX_DAYS} days ahead.")

    backend = get_backend()
    if len(backend.open_of(process_id)) >= MAX_OPEN:
        raise ValueError(f"This process has {MAX_OPEN} open follow-ups already; cancel one first.")

    followup_id = backend.add(process_id, due, reason, created_by)
    return {"id": followup_id, "process_id": process_id, "due_at": due.isoformat(),
            "due_local": clock.local_text(due), "reason": reason}


def cancel(followup_id: str, process_id: str | None = None, result: str = "cancelled by the agent") -> bool:
    """True if a pending follow-up (of this process) was cancelled."""

    row = get_backend().get(followup_id)
    if not row or (process_id and row["process_id"] != process_id):
        return False
    return get_backend().claim(followup_id, "pending", "cancelled", result)


def of_process(process_id: str) -> list[dict[str, Any]]:
    return get_backend().open_of(process_id)


def message_for(row: dict[str, Any]) -> str:
    """Chat message that wakes the agent up."""
    return (f"⏰ Wiedervorlage (#{row['id']}) ist fällig. Aufgabe: {row['reason']}\n"
            "Erledige sie jetzt. Prüfe dazu die aktuelle Lage; ist nur eine Auskunft "
            "gefragt, hole die Daten und antworte.")


def run_due(
    current: datetime | None = None,
    deliver=None,
) -> dict[str, str]:
    """
    Hand every due follow-up to its process.

    Returns {followup_id: status}.

    A busy process keeps its follow-up pending
    so the next scheduler round can retry it.
    """

    if deliver is None:
        from services.process_trigger import (
            deliver as default_deliver,
        )

        deliver = default_deliver

    results = {}
    backend = get_backend()

    for row in backend.due(current or now()):

        if not backend.claim(
            row["id"],
            "pending",
            "running",
        ):
            continue

        automatic = bool(
            row.get("wait_key")
        )

        try:

            if automatic:

                outcome = deliver_automatic_deadline(
                    row,
                    deliver,
                )

            else:

                outcome = deliver(
                    row["process_id"],
                    message_for(row),
                    "followup",
                )

        except Exception as exc:

            outcome = (
                "uncertain"
                if automatic
                else f"error: {type(exc).__name__}: {exc}"
            )

        if outcome in ("delivered", "reminded"):

            backend.claim(
                row["id"],
                "running",
                "done",
                outcome,
            )

        elif outcome == "stale":

            backend.claim(
                row["id"],
                "running",
                "cancelled",
                "Waiting point no longer active.",
            )

        elif outcome == "uncertain":

            # Do not retry an uncertain handover.
            # Keep the record for manual reconciliation.
            pass

        else:

            backend.claim(
                row["id"],
                "running",
                "pending",
            )

        results[row["id"]] = outcome

        results[row["id"]] = outcome

    return results