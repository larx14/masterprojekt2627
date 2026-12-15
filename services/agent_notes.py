"""
Notes of the agent (its memory across processes): table public.agent_notes
(sql/006).

The chat of one process only knows its own history. Notes keep what is
worth knowing later, e.g. "Rhineland Mill liefert seit Dezember nur noch
dienstags" or "Butter: Lieferant B war zweimal zu spät". The agent writes
them with note_write and reads them with note_read (Agent/tools/notes_tools.py).

subject_type: supplier | item | process | general
subject:      e.g. the supplier name or item code ("" for general)

Tests use MemoryBackend (Tests/conftest.py).
"""

import threading
from datetime import datetime, timezone
from typing import Any


SUBJECT_TYPES = ("supplier", "item", "process", "general")
MAX_TEXT = 1000
COLUMNS = ("id", "subject_type", "subject", "text", "process_id", "created_at")


def _row(values) -> dict[str, Any]:
    row = dict(zip(COLUMNS, values))
    for key in ("id", "process_id"):
        if row.get(key) is not None:
            row[key] = str(row[key])
    if isinstance(row.get("created_at"), datetime):
        row["created_at"] = row["created_at"].isoformat()
    return row


class PostgresBackend:

    def _db(self):
        from config.db_connection import db
        return db

    def add(self, subject_type, subject, text, process_id) -> str:
        rows = self._db().execute(
            "INSERT INTO public.agent_notes (subject_type, subject, text, process_id) "
            "VALUES (%s, %s, %s, %s) RETURNING id",
            (subject_type, subject, text, process_id))
        return str(rows[0][0])

    def find(self, subject_type="", subject="", limit=20) -> list[dict[str, Any]]:
        sql = f"SELECT {', '.join(COLUMNS)} FROM public.agent_notes WHERE TRUE"
        params: list[Any] = []
        if subject_type:
            sql += " AND subject_type = %s"
            params.append(subject_type)
        if subject:
            sql += " AND subject ILIKE %s"
            params.append(f"%{subject}%")
        sql += " ORDER BY created_at DESC LIMIT %s"
        params.append(limit)
        return [_row(r) for r in self._db().execute(sql, tuple(params)) or []]


class MemoryBackend:

    def __init__(self):
        self.rows: list[dict[str, Any]] = []
        self.lock = threading.Lock()

    def add(self, subject_type, subject, text, process_id):
        with self.lock:
            note_id = str(len(self.rows) + 1)
            self.rows.append({"id": note_id, "subject_type": subject_type, "subject": subject,
                              "text": text, "process_id": process_id,
                              "created_at": datetime.now(timezone.utc).isoformat()})
            return note_id

    def find(self, subject_type="", subject="", limit=20):
        found = [dict(r) for r in self.rows
                 if (not subject_type or r["subject_type"] == subject_type)
                 and (not subject or subject.lower() in r["subject"].lower())]
        return list(reversed(found))[:limit]


_backend = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend


def write(subject_type: str, subject: str, text: str, process_id: str | None = None) -> str:
    subject_type = (subject_type or "").strip().lower()
    if subject_type not in SUBJECT_TYPES:
        raise ValueError(f"subject_type must be one of {', '.join(SUBJECT_TYPES)}.")
    text = (text or "").strip()
    if not text:
        raise ValueError("text is empty.")
    if len(text) > MAX_TEXT:
        raise ValueError(f"text is longer than {MAX_TEXT} characters; keep notes short.")
    return get_backend().add(subject_type, (subject or "").strip(), text, process_id)


def read(subject_type: str = "", subject: str = "", limit: int = 20) -> list[dict[str, Any]]:
    subject_type = (subject_type or "").strip().lower()
    if subject_type and subject_type not in SUBJECT_TYPES:
        raise ValueError(f"subject_type must be one of {', '.join(SUBJECT_TYPES)} or empty.")
    return get_backend().find(subject_type, (subject or "").strip(), limit)
