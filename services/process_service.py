import uuid

from config.db_connection import db


VALID_STATUSES = {"ACTIVE", "INACTIVE"}
VALID_AUTONOMY_LEVELS = {"L1", "L2", "L3"}


class ProcessService:

    # Spaltenreihenfolge (wichtig für process_routes):
    # 0 id, 1 name, 2 description, 3 status, 4 created_at, 5 autonomy_level

    @staticmethod
    def create_process(process_name, description=None, autonomy_level="L1"):
        """Erstellt einen neuen Prozess."""

        if autonomy_level not in VALID_AUTONOMY_LEVELS:
            raise ValueError(f"Ungültige Autonomiestufe: {autonomy_level}")

        process_id = str(uuid.uuid4())

        db.execute(
            """
            INSERT INTO public.process_list (
                id,
                name,
                description,
                status,
                autonomy_level
            )
            VALUES (%s, %s, %s, %s, %s)
            """,
            (process_id, process_name, description, "ACTIVE", autonomy_level)
        )

        return process_id

    @staticmethod
    def get_all_processes():
        """Lädt alle Prozesse."""

        return db.execute(
            """
            SELECT id, name, description, status, created_at, autonomy_level
            FROM public.process_list
            ORDER BY created_at DESC
            """
        )

    @staticmethod
    def get_process(process_id):
        """Lädt einen einzelnen Prozess."""

        result = db.execute(
            """
            SELECT id, name, description, status, created_at, autonomy_level
            FROM public.process_list
            WHERE id = %s
            """,
            (process_id,)
        )

        return result[0] if result else None

    @staticmethod
    def delete_process(process_id):
        """
        Deletes the process with all its data in Supabase (see
        delete_process_data) and the agent state (LangGraph checkpoints).
        """

        deleted = delete_process_data(process_id)

        from config.db_connection import get_checkpointer
        get_checkpointer().delete_thread(str(process_id))
        deleted["checkpoints"] = 1
        return deleted

    @staticmethod
    def update_status(process_id, status):
        """Aktualisiert den Prozessstatus und gibt den neuen Status zurück."""

        status = (status or "").strip().upper()

        if status not in VALID_STATUSES:
            raise ValueError(f"Ungültiger Status: {status}")

        result = db.execute(
            """
            UPDATE public.process_list
            SET status = %s
            WHERE id = %s
            RETURNING status
            """,
            (status, process_id)
        )

        # result ist leer, wenn keine Zeile aktualisiert wurde
        return result[0][0] if result else None

# Tables with data of a process (column process_id). Missing tables (e.g.
# sql/004 not run yet) are skipped. public.process_list comes last.
PROCESS_TABLES = (
    "public.chat_messages",
    "public.decision_log",
    "public.process_documents",
    "public.inbound_invoices",
    "public.mail_messages",
    "public.agenda",
)


def delete_process_data(process_id: str) -> dict[str, int]:
    """
    Deletes a process and all its data in one transaction:
    chat messages, decision log, document registry, invoice e-mails,
    e-mails, follow-ups and the process itself (notes stay, unlinked). Returns the number of deleted rows per table.
    The agent state in the checkpointer is deleted separately
    (ProcessService.delete_process). ERPNext documents stay untouched.
    """

    from config.db_connection import get_pool

    deleted: dict[str, int] = {}
    with get_pool().connection() as conn:
        with conn.transaction():
            with conn.cursor() as cursor:
                for table in PROCESS_TABLES:
                    cursor.execute("SELECT to_regclass(%s) IS NOT NULL AS exists", (table,))
                    if not cursor.fetchone()["exists"]:
                        continue
                    cursor.execute(f"DELETE FROM {table} WHERE process_id = %s", (process_id,))
                    deleted[table] = cursor.rowcount

                # Notes are the agent's memory across processes: they stay,
                # only the link to the deleted process is removed.
                cursor.execute("SELECT to_regclass(%s) IS NOT NULL AS exists", ("public.agent_notes",))
                if cursor.fetchone()["exists"]:
                    cursor.execute("UPDATE public.agent_notes SET process_id = NULL WHERE process_id = %s",
                                   (process_id,))

                cursor.execute("DELETE FROM public.process_list WHERE id = %s", (process_id,))
                deleted["public.process_list"] = cursor.rowcount
    return deleted
