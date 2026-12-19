"""Distributed scheduler lock using PostgreSQL advisory locks."""

from contextlib import contextmanager
from typing import Iterator

from psycopg.rows import tuple_row

from config.db_connection import get_pool


SCHEDULER_LOCK_ID = 26270001


@contextmanager
def scheduler_lock(
    *,
    pool=None,
    lock_id: int = SCHEDULER_LOCK_ID,
) -> Iterator[bool]:
    """Acquire a transaction-scoped scheduler lock."""

    connection_pool = (
        get_pool() if pool is None else pool
    )

    with connection_pool.connection() as conn:

        with conn.transaction():

            with conn.cursor(
                row_factory=tuple_row
            ) as cursor:

                cursor.execute(
                    """
                    SELECT pg_try_advisory_xact_lock(
                        %s::bigint
                    )
                    """,
                    (lock_id,),
                )

                row = cursor.fetchone()

            if not row or not isinstance(row[0], bool):

                raise RuntimeError(
                    "Invalid scheduler lock result."
                )

            yield row[0]