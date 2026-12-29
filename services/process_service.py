import uuid

from config import clock
from config.business_time import column
from config.db_connection import db
from dataclasses import dataclass


VALID_STATUSES = {"ACTIVE", "INACTIVE"}
VALID_AUTONOMY_LEVELS = {"L1", "L2", "L3"}
VALID_ORIGINS = {
    "human",
    "goal",
    "mail",
    "web",
    "followup",
    "external",
}

# Who started a process (docs/autonomy_integration.md), for the UI and the
# evaluation (RQ2): the agent itself, an employee, or a request from outside.
STARTED_BY = {
    "goal": "agent",        # goal deviation (forecast / target state)
    "followup": "agent",    # follow-up the agent planned itself
    "human": "human",       # employee via the process page / chat
    "web": "request",       # customer / supplier portal
    "mail": "request",      # incoming e-mail
    "external": "request",  # other external event
}


def started_by(origin):
    """origin -> "agent" | "human" | "request" | "unknown" (old processes)."""
    return STARTED_BY.get(origin or "", "unknown")


@dataclass(frozen=True)
class GoalProcessClaim:
    """Result of reserving a business goal."""

    process_id: str
    created: bool


class ProcessService:

    # Spaltenreihenfolge (wichtig für process_routes):
    # 0 id, 1 name, 2 description, 3 status, 4 created_at, 5 autonomy_level, 6 origin

    """@staticmethod
    def create_process(process_name, description=None, autonomy_level="L1"):
      #Erstellt einen neuen Prozess.

        if autonomy_level not in VALID_AUTONOMY_LEVELS:
            raise ValueError(f"Ungültige Autonomiestufe: {autonomy_level}")

        process_id = str(uuid.uuid4())

        db.execute(
        #    
         #   INSERT INTO public.process_list (
        #        id,
         #       name,
          #      description,
           #     status,
           #     autonomy_level
           # )
          #  VALUES (%s, %s, %s, %s, %s)
        #    ,
            (process_id, process_name, description, "ACTIVE", autonomy_level)
        )

        return process_id""" 

    @staticmethod
    def create_process(
        process_name,
        description=None,
        autonomy_level="L1",
        *,
        origin="human",
     ):
        """Create a new process with its original trigger source."""

        if autonomy_level not in VALID_AUTONOMY_LEVELS:
            raise ValueError(
                f"Invalid autonomy level: {autonomy_level}"
            )

        if origin not in VALID_ORIGINS:
            raise ValueError(
                f"Invalid process origin: {origin}"
            )

        if origin == "goal":
            raise ValueError(
                "Goal processes must be created "
                "through create_goal_process."
            )

        process_id = str(uuid.uuid4())

        db.execute(
            """
            INSERT INTO public.process_list (
                id,
                name,
                description,
                status,
                autonomy_level,
                origin
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                process_id,
                process_name,
                description,
                "ACTIVE",
                autonomy_level,
                origin,
            ),
        )

        return process_id
        

    @staticmethod
    def get_all_processes():
        """Lädt alle Prozesse."""

        return db.execute(
            """
            SELECT id, name, description, status, {created}, autonomy_level, origin
            FROM public.process_list
            ORDER BY created_at DESC
            """.format(created=column("process_list"))
        )

    @staticmethod
    def get_process_ids() -> list[str]:
        """IDs of all processes, newest first (asked every 2 s by the chat page, so only the IDs)."""
        rows = db.execute("SELECT id FROM public.process_list ORDER BY created_at DESC") or []
        return [str(row[0]) for row in rows]

    @staticmethod
    def get_process(process_id):
        """Lädt einen einzelnen Prozess."""

        result = db.execute(
            """
            SELECT id, name, description, status, {created}, autonomy_level, origin
            FROM public.process_list
            WHERE id = %s
            """.format(created=column("process_list")),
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

    @staticmethod
    def get_open_goal_process(
        goal_key: str,
    ) -> str | None:
        """Return the process currently responsible for a goal."""

        rows = db.execute(
            """
            SELECT id
            FROM public.process_list
            WHERE goal_key = %s
            AND goal_resolved_at IS NULL
            """,
            (goal_key,),
        )

        if not rows:
            return None

        return str(rows[0][0])
    @staticmethod
    def create_goal_process(
        process_name: str,
        goal_key: str,
        description: str | None = None,
        autonomy_level: str = "L1",
    ) -> GoalProcessClaim:
        """Create a goal process or return the existing reservation."""

        if autonomy_level not in VALID_AUTONOMY_LEVELS:
            raise ValueError(
                f"Invalid autonomy level: {autonomy_level}"
            )

        goal_key = goal_key.strip()

        if not goal_key or len(goal_key) > 500:
            raise ValueError("Invalid goal key.")

        process_id = str(uuid.uuid4())

        rows = db.execute(
            """
            INSERT INTO public.process_list (
                id,
                name,
                description,
                status,
                autonomy_level,
                origin,
                goal_key
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)

            ON CONFLICT (goal_key)
            WHERE goal_key IS NOT NULL
            AND goal_resolved_at IS NULL
            DO NOTHING

            RETURNING id
            """,
            (
                process_id,
                process_name,
                description,
                "ACTIVE",
                autonomy_level,
                "goal",
                goal_key,
            ),
        )

        if rows:

            return GoalProcessClaim(
                process_id=str(rows[0][0]),
                created=True,
            )

        existing = ProcessService.get_open_goal_process(
            goal_key
        )

        if existing is None:
            raise RuntimeError(
                "Goal reservation changed during process creation."
            )

        return GoalProcessClaim(
            process_id=existing,
            created=False,
        )

    @staticmethod
    def open_goals(prefix: str) -> list[str]:
        """Processes of the unresolved goals whose key starts with prefix."""

        rows = db.execute(
            """
            SELECT id
            FROM public.process_list
            WHERE starts_with(goal_key, %s)
            AND goal_resolved_at IS NULL
            """,
            (prefix,),
        )

        return [str(row[0]) for row in rows or []]

    @staticmethod
    def close_goals(prefix: str) -> None:
        """The goals whose key starts with prefix are reached (the processes
        go on, e.g. a purchase whose goods have arrived up to the payment)."""

        db.execute(
            """
            UPDATE public.process_list
            SET goal_resolved_at = %s
            WHERE starts_with(goal_key, %s)
            AND goal_resolved_at IS NULL
            """,
            (clock.now(), prefix),
        )

    @staticmethod
    def get_process_metadata(
        process_id: str,
    ) -> dict | None:
        """Return additional process origin and goal metadata."""

        rows = db.execute(
            """
            SELECT
                origin,
                goal_key,
                goal_resolved_at
            FROM public.process_list
            WHERE id = %s
            """,
            (process_id,),
        )

        if not rows:
            return None

        row = rows[0]

        return {
            "origin": row[0],
            "goal_key": row[1],
            "goal_resolved_at": row[2],
        }

    @staticmethod
    def resolve_goal_process(process_id: str) -> bool:
        """Resolve a goal process without deleting its history."""

        rows = db.execute(
            """
            UPDATE public.process_list AS process

            SET goal_resolved_at = %s

            WHERE process.id = %s
            AND process.origin = 'goal'
            AND process.goal_key IS NOT NULL
            AND process.goal_resolved_at IS NULL

            AND EXISTS (
                SELECT 1
                FROM public.agent_events AS event
                WHERE event.process_id = process.id
                    AND event.source = 'goal'
                    AND event.status = 'handed_over'
            )

            AND NOT EXISTS (
                SELECT 1
                FROM public.agent_events AS event
                WHERE event.process_id = process.id
                    AND event.status IN (
                        'pending',
                        'running',
                        'uncertain',
                        'failed'
                    )
            )

            AND NOT EXISTS (
                SELECT 1
                FROM public.agenda AS followup
                WHERE followup.process_id = process.id
                    AND followup.status IN (
                        'pending',
                        'running'
                    )
            )

            RETURNING process.id
            """,
            (clock.now(), process_id),
        )

        return bool(rows)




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


# Waiting messages of a deleted process: kept as history, never delivered.
DISCARD_QUEUED = (
    ("public.portal_orders",
     "UPDATE public.portal_orders SET pending = '[]'::jsonb, updated_at = now() "
     "WHERE process_id = %s AND pending <> '[]'::jsonb"),
    ("public.portal_reports",
     "UPDATE public.portal_reports SET status = 'discarded' WHERE process_id = %s AND status = 'pending'"),
    ("public.warehouse_events",
     "UPDATE public.warehouse_events SET status = 'discarded' WHERE process_id = %s AND status = 'pending'"),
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

                # Messages still waiting for this process (order portal,
                # supplier reports, warehouse): discard them, otherwise the
                # scheduler tries to deliver them to a process that is gone.
                for table, query in DISCARD_QUEUED:
                    cursor.execute("SELECT to_regclass(%s) IS NOT NULL AS exists", (table,))
                    if cursor.fetchone()["exists"]:
                        cursor.execute(query, (process_id,))
                        deleted[f"{table} (discarded)"] = cursor.rowcount

                # Notes are the agent's memory across processes: they stay,
                # only the link to the deleted process is removed.
                cursor.execute("SELECT to_regclass(%s) IS NOT NULL AS exists", ("public.agent_notes",))
                if cursor.fetchone()["exists"]:
                    cursor.execute("UPDATE public.agent_notes SET process_id = NULL WHERE process_id = %s",
                                   (process_id,))

                cursor.execute("DELETE FROM public.process_list WHERE id = %s", (process_id,))
                deleted["public.process_list"] = cursor.rowcount
    return deleted
