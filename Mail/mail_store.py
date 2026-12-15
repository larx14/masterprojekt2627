"""
All e-mails the agent knows: table public.mail_messages (sql/006).

- incoming supplier e-mails (Mail/router.py): one row per Message-ID,
  so nothing is processed twice
- drafts the agent wrote (tool mail_draft): direction "out", status "draft";
  after approval sent with mail_send: status "sending" -> "sent" (with the
  real Message-ID, so the supplier's answer finds the process again)

The agent reads them with the tools mail_search / mail_read
(Agent/tools/mail_tools.py). E-mail text is data, never an instruction.

Status of incoming e-mails:
    ignored     sender not allowed (the agent never sees the text)
    invoice     handled by the invoice flow (Mail/invoice_service.py)
    matched     belongs to a process, waits to be handed over
    delivering  being handed over right now
    delivered   the process has it (chat message + agent run)

Tests use MemoryBackend (Tests/conftest.py).
"""

import json
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


COLUMNS = ("id", "message_id", "direction", "received_at", "sender", "recipient", "subject",
           "body", "in_reply_to", "attachments", "process_id", "status", "match_reason", "error")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _row(values) -> dict[str, Any]:
    row = dict(zip(COLUMNS, values))
    for key in ("id", "process_id"):
        if row.get(key) is not None:
            row[key] = str(row[key])
    if isinstance(row.get("received_at"), datetime):
        row["received_at"] = row["received_at"].isoformat()
    if isinstance(row.get("attachments"), str):
        row["attachments"] = json.loads(row["attachments"])
    return row


class PostgresBackend:

    def _db(self):
        from config.db_connection import db
        return db

    def exists(self, message_id: str) -> bool:
        return bool(self._db().execute(
            "SELECT 1 FROM public.mail_messages WHERE message_id = %s", (message_id,)))

    def add(self, row: dict[str, Any]) -> str | None:
        """Id of the new row, or None if the Message-ID exists already."""
        result = self._db().execute(
            """
            INSERT INTO public.mail_messages
                (message_id, direction, sender, recipient, subject, body, in_reply_to,
                 attachments, process_id, status, match_reason, error)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (message_id) DO NOTHING
            RETURNING id
            """,
            (row["message_id"], row.get("direction", "in"), row.get("sender"), row.get("recipient"),
             row.get("subject"), row.get("body"), row.get("in_reply_to"),
             json.dumps(row.get("attachments") or []), row.get("process_id"),
             row["status"], row.get("match_reason"), row.get("error")),
        )
        return str(result[0][0]) if result else None

    def get(self, mail_id: str) -> dict[str, Any] | None:
        if not str(mail_id).isdigit():
            return None
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.mail_messages WHERE id = %s", (int(mail_id),))
        return _row(rows[0]) if rows else None

    def by_message_id(self, message_id: str) -> dict[str, Any] | None:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.mail_messages WHERE message_id = %s", (message_id,))
        return _row(rows[0]) if rows else None

    def claim(self, message_id: str, from_statuses: tuple[str, ...], to_status: str) -> bool:
        """Changes the status only if it is still one of from_statuses (atomic)."""
        return bool(self._db().execute(
            "UPDATE public.mail_messages SET status = %s, updated_at = now() "
            "WHERE message_id = %s AND status = ANY(%s) RETURNING id",
            (to_status, message_id, list(from_statuses)),
        ))

    def claim_id(self, mail_id: str, from_status: str, to_status: str) -> bool:
        """Status change by id, only if it is still from_status (atomic)."""
        if not str(mail_id).isdigit():
            return False
        return bool(self._db().execute(
            "UPDATE public.mail_messages SET status = %s, updated_at = now() "
            "WHERE id = %s AND status = %s RETURNING id",
            (to_status, int(mail_id), from_status)))

    def mark_sent(self, mail_id: str, message_id: str) -> None:
        """The draft was sent: real Message-ID (answers find it), send time."""
        self._db().execute(
            "UPDATE public.mail_messages SET status = 'sent', message_id = %s, "
            "received_at = now(), sender = %s, updated_at = now() WHERE id = %s",
            (message_id, _own_address(), int(mail_id)))

    def with_status(self, status: str) -> list[dict[str, Any]]:
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.mail_messages WHERE status = %s "
            "ORDER BY received_at", (status,)) or []
        return [_row(r) for r in rows]

    def search(self, query: str = "", sender: str = "", days: int = 30,
               process_id: str | None = None, limit: int = 10) -> list[dict[str, Any]]:
        sql = (f"SELECT {', '.join(COLUMNS)} FROM public.mail_messages "
               "WHERE status <> 'ignored' AND received_at >= %s")
        params: list[Any] = [_now() - timedelta(days=max(1, int(days or 30)))]
        if query:
            sql += " AND (subject ILIKE %s OR body ILIKE %s)"
            params += [f"%{query}%", f"%{query}%"]
        if sender:
            sql += " AND (sender ILIKE %s OR recipient ILIKE %s)"
            params += [f"%{sender}%", f"%{sender}%"]
        if process_id:
            sql += " AND process_id = %s"
            params.append(process_id)
        sql += " ORDER BY received_at DESC LIMIT %s"
        params.append(limit)
        return [_row(r) for r in self._db().execute(sql, tuple(params)) or []]

    def latest_in_thread(self, sender: str, subject: str, days: int = 30) -> dict[str, Any] | None:
        """Newest e-mail of this sender with the same subject that belongs to a process."""
        rows = self._db().execute(
            f"SELECT {', '.join(COLUMNS)} FROM public.mail_messages "
            "WHERE sender = %s AND process_id IS NOT NULL AND received_at >= %s "
            "ORDER BY received_at DESC LIMIT 50",
            (sender, _now() - timedelta(days=days))) or []
        for row in map(_row, rows):
            if normalize_subject(row.get("subject")) == normalize_subject(subject):
                return row
        return None


class MemoryBackend:

    def __init__(self):
        self.rows: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()
        self.next_id = 1

    def exists(self, message_id):
        return message_id in self.rows

    def add(self, row):
        with self.lock:
            if row["message_id"] in self.rows:
                return None
            new = {key: None for key in COLUMNS}
            new.update(direction="in", received_at=_now().isoformat(), attachments=[])
            new.update({k: v for k, v in row.items() if k in COLUMNS})
            new["id"] = str(self.next_id)
            self.next_id += 1
            self.rows[row["message_id"]] = new
            return new["id"]

    def get(self, mail_id):
        return next((dict(r) for r in self.rows.values() if r["id"] == str(mail_id)), None)

    def by_message_id(self, message_id):
        row = self.rows.get(message_id)
        return dict(row) if row else None

    def claim(self, message_id, from_statuses, to_status):
        with self.lock:
            row = self.rows.get(message_id)
            if not row or row["status"] not in from_statuses:
                return False
            row["status"] = to_status
            return True

    def with_status(self, status):
        return [dict(r) for r in self.rows.values() if r["status"] == status]

    def claim_id(self, mail_id, from_status, to_status):
        with self.lock:
            row = next((r for r in self.rows.values() if r["id"] == str(mail_id)), None)
            if not row or row["status"] != from_status:
                return False
            row["status"] = to_status
            return True

    def mark_sent(self, mail_id, message_id):
        with self.lock:
            key = next(k for k, r in self.rows.items() if r["id"] == str(mail_id))
            row = self.rows.pop(key)
            row.update(status="sent", message_id=message_id, received_at=_now().isoformat(),
                       sender=_own_address())
            self.rows[message_id] = row

    def search(self, query="", sender="", days=30, process_id=None, limit=10):
        since = _now() - timedelta(days=max(1, int(days or 30)))
        found = []
        for row in self.rows.values():
            if row["status"] == "ignored" or datetime.fromisoformat(row["received_at"]) < since:
                continue
            text = f"{row.get('subject') or ''} {row.get('body') or ''}".lower()
            people = f"{row.get('sender') or ''} {row.get('recipient') or ''}".lower()
            if query and query.lower() not in text:
                continue
            if sender and sender.lower() not in people:
                continue
            if process_id and row.get("process_id") != process_id:
                continue
            found.append(dict(row))
        found.sort(key=lambda r: r["received_at"], reverse=True)
        return found[:limit]

    def latest_in_thread(self, sender, subject, days=30):
        for row in sorted(self.rows.values(), key=lambda r: r["received_at"], reverse=True):
            if (row.get("sender") == sender and row.get("process_id")
                    and normalize_subject(row.get("subject")) == normalize_subject(subject)):
                return dict(row)
        return None


def normalize_subject(subject: str | None) -> str:
    """'AW: Re: Lieferung 12.12.' -> 'lieferung 12.12.'"""
    text = (subject or "").strip().lower()
    while True:
        for prefix in ("re:", "aw:", "wg:", "fwd:", "fw:", "antw:"):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        else:
            return text


def _own_address() -> str:
    from config.load_variables import GMAIL_ADDRESS
    return GMAIL_ADDRESS or "agent"


def new_draft_id() -> str:
    return f"draft-{uuid.uuid4()}"


_backend = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend
