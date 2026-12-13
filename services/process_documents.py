"""
Which chat (process) created which ERPNext document.

    register("3f2a…", "Purchase Order", "PUR-ORD-2026-00117")    # evaluator
    find_process("Purchase Order", "PUR-ORD-2026-00117")  -> "3f2a…"
    documents_of("3f2a…")  -> {"Purchase Order": "PUR-ORD-…", ...}

Needed to assign an incoming invoice (it names the Purchase Order) to
the chat that waits for it (Email/). The agent state in the checkpointer
holds the same information, but per chat only, not searchable.

Table public.process_documents (sql/004). Tests use MemoryBackend
(Tests/conftest.py).
"""

from typing import Any


class PostgresBackend:

    def register(self, process_id: str, doctype: str, docname: str) -> None:
        from config.db_connection import db
        db.execute(
            """
            INSERT INTO public.process_documents (process_id, doctype, docname)
            VALUES (%s, %s, %s)
            ON CONFLICT (doctype, docname) DO NOTHING
            """,
            (process_id, doctype, docname),
        )

    def find_process(self, doctype: str, docname: str) -> str | None:
        from config.db_connection import db
        rows = db.execute(
            "SELECT process_id FROM public.process_documents WHERE doctype = %s AND docname = %s",
            (doctype, docname),
        ) or []
        return str(rows[0][0]) if rows else None

    def documents_of(self, process_id: str) -> dict[str, str]:
        from config.db_connection import db
        rows = db.execute(
            "SELECT doctype, docname FROM public.process_documents "
            "WHERE process_id = %s ORDER BY created_at",
            (process_id,),
        ) or []
        return {doctype: docname for doctype, docname in rows}


class MemoryBackend:

    def __init__(self):
        self.rows: list[tuple[str, str, str]] = []

    def register(self, process_id, doctype, docname):
        if not any(r[1] == doctype and r[2] == docname for r in self.rows):
            self.rows.append((str(process_id), doctype, docname))

    def find_process(self, doctype, docname):
        return next((r[0] for r in self.rows if r[1] == doctype and r[2] == docname), None)

    def documents_of(self, process_id):
        return {r[1]: r[2] for r in self.rows if r[0] == str(process_id)}


_backend: Any = PostgresBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend


def register(process_id: str, doctype: str, docname: str) -> None:
    _backend.register(process_id, doctype, docname)


def find_process(doctype: str, docname: str) -> str | None:
    return _backend.find_process(doctype, docname)


def documents_of(process_id: str) -> dict[str, str]:
    return _backend.documents_of(process_id)
