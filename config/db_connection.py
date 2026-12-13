"""
Database connection (Supabase / Postgres).

The pool is opened on first use, not on import. So modules and tests
that never touch the database (most of the agent) can be imported
without a running database.

    from config.db_connection import db, get_checkpointer

    db.execute("SELECT ...", (param,))   # rows as tuples
    get_checkpointer()                   # LangGraph PostgresSaver
"""

import threading

from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row, tuple_row

from config.load_variables import DB_HOST, DB_NAME, DB_PASSWORD, DB_PORT, DB_USER


_lock = threading.Lock()
_pool = None
_checkpointer = None


def get_pool():
    """The shared connection pool (opened on first call)."""

    global _pool
    with _lock:
        if _pool is None:
            from psycopg_pool import ConnectionPool

            _pool = ConnectionPool(
                conninfo=make_conninfo(
                    host=DB_HOST, port=DB_PORT, dbname=DB_NAME,
                    user=DB_USER, password=DB_PASSWORD,
                ),
                min_size=1,
                max_size=10,
                open=True,
                kwargs={
                    "autocommit": True,
                    "row_factory": dict_row,     # required by PostgresSaver
                    "prepare_threshold": 0,      # required by the Supabase pooler
                },
            )
        return _pool


def get_checkpointer():
    """LangGraph checkpointer: stores the agent state per thread (= process)."""

    global _checkpointer
    if _checkpointer is None:
        from langgraph.checkpoint.postgres import PostgresSaver

        saver = PostgresSaver(get_pool())
        saver.setup()                            # creates the checkpoint tables once
        _checkpointer = saver
    return _checkpointer


class DatabaseClient:
    def execute(self, query, params=None):
        """Run one statement. Returns the rows as tuples, or None."""

        with get_pool().connection() as conn:
            with conn.cursor(row_factory=tuple_row) as cursor:
                cursor.execute(query, params)
                if cursor.description:
                    return cursor.fetchall()
                return None


db = DatabaseClient()
