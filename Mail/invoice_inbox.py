"""
Log of incoming invoice e-mails: table public.inbound_invoices (sql/004).

Every e-mail gets one row (by its Message-ID, so nothing is processed
twice) with a status:

    rejected_sender  sender not allowed (config INVOICE_ALLOWED_SENDERS)
    invalid          no readable invoice PDF (format: RECHNUNGSFORMAT.md)
    unmatched        no process created this Purchase Order
    parked           the process does not wait for the invoice yet
    matched          the process waits, but is busy: delivered at the next poll
    delivered        handed to the process

Tests use MemoryBackend (Tests/conftest.py).
"""

import json
import threading
from typing import Any


COLUMNS = ("id", "message_id", "received_at", "sender", "subject", "filename",
           "status", "process_id", "invoice", "error")


class PostgresBackend:

    def _db(self):
        from config.db_connection import db
        return db

    def exists(self, message_id: str) -> bool:
        return bool(self._db().execute(
            "SELECT 1 FROM public.inbound_invoices WHERE message_id = %s", (message_id,)))

    def add(self, row: dict[str, Any]) -> bool:
        """True if the row was new (False: another poll round has it already)."""
        return bool(self._db().execute(
            """
            INSERT INTO public.inbound_invoices
                (message_id, sender, subject, filename, status, process_id, invoice, error)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (message_id) DO NOTHING
            RETURNING id
            """,
            (row["message_id"], row.get("sender"), row.get("subject"), row.get("filename"),
             row["status"], row.get("process_id"),
             json.dumps(row["invoice"]) if row.get("invoice") else None, row.get("error")),
        ))

    def claim(self, message_id: str, from_statuses: tuple[str, ...], to_status: str) -> bool:
        """Changes the status only if it is still one of from_statuses (atomic)."""
        return bool(self._db().execute(
            "UPDATE public.inbound_invoices SET status = %s, updated_at = now() "
            "WHERE message_id = %s AND status = ANY(%s) RETURNING id",
            (to_status, message_id, list(from_statuses)),
        ))

    def set_status(self, message_id: str, status: str, error: str | None = None) -> None:
        self._db().execute(
            "UPDATE public.inbound_invoices SET status = %s, error = %s, updated_at = now() "
            "WHERE message_id = %s",
            (status, error, message_id),
        )

    def with_status(self, status: str, process_id: str | None = None) -> list[dict[str, Any]]:
        query = f"SELECT {', '.join(COLUMNS)} FROM public.inbound_invoices WHERE status = %s"
        params: tuple = (status,)
        if process_id:
            query += " AND process_id = %s"
            params += (process_id,)
        rows = self._db().execute(query + " ORDER BY received_at", params) or []
        return [_row(r) for r in rows]

    def latest(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.inbound_invoices "
            "ORDER BY received_at DESC LIMIT %s", (limit,)) or []
        return [_row(r) for r in rows]


def _row(values) -> dict[str, Any]:
    row = dict(zip(COLUMNS, values))
    for key in ("id", "received_at", "process_id"):
        if row.get(key) is not None:
            row[key] = str(row[key])
    if isinstance(row.get("invoice"), str):
        row["invoice"] = json.loads(row["invoice"])
    return row


class MemoryBackend:

    def __init__(self):
        self.rows: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def exists(self, message_id):
        return message_id in self.rows

    def add(self, row):
        with self.lock:
            if row["message_id"] in self.rows:
                return False
            self.rows[row["message_id"]] = {"error": None, "process_id": None, **row}
            return True

    def claim(self, message_id, from_statuses, to_status):
        with self.lock:
            row = self.rows.get(message_id)
            if not row or row["status"] not in from_statuses:
                return False
            row["status"] = to_status
            return True

    def set_status(self, message_id, status, error=None):
        self.rows[message_id].update(status=status, error=error)

    def with_status(self, status, process_id=None):
        return [dict(r) for r in self.rows.values()
                if r["status"] == status and (process_id is None or r.get("process_id") == process_id)]

    def latest(self, limit=50):
        return [dict(r) for r in list(self.rows.values())[::-1][:limit]]


_backend: Any = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend
