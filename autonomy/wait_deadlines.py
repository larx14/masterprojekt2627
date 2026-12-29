"""Automatic follow-ups for interrupted agent runs."""

import os
import logging

from datetime import timedelta

from config import clock
from config.db_connection import db


logger = logging.getLogger(__name__)


WAIT_HOURS = {
    "goods_received": 24,
    "invoice_received": 48,
}


def enabled() -> bool:
    """Return whether automatic wait deadlines are enabled."""

    return os.getenv(
        "AUTO_WAIT_DEADLINES",
        "off",
    ).lower() == "on"


def extract_wait(snapshot) -> dict | None:
    """Extract the persisted identity of a waiting point."""

    if not snapshot.next:

        return None

    for task in snapshot.tasks or []:

        for interruption in task.interrupts:

            payload = interruption.value

            if not isinstance(payload, dict):
                continue

            key = (
                snapshot.config
                .get("configurable", {})
                .get("checkpoint_id")
            )

            if not key:

                raise ValueError(
                    "Missing waiting checkpoint ID."
                )

            return {
                "wait_key": str(key),
                "payload": payload,
            }

    return None


def deadline_hours(payload: dict) -> int:
    """Determine the review interval for a waiting point."""

    if payload.get("type") != "wait":

        return 24

    return WAIT_HOURS.get(
        payload.get("event"),
        24,
    )


def sync_wait_deadline(
    process_id: str,
    snapshot,
    *,
    db_client=None,
) -> None:
    """Synchronize automatic follow-ups with a graph checkpoint."""

    database = db if db_client is None else db_client

    wait = extract_wait(snapshot)

    if wait is None:

        database.execute(
            """
            UPDATE public.agenda

            SET status = 'cancelled',
                done_at = %s,
                result = 'Waiting point ended.'

            WHERE process_id = %s
              AND wait_key IS NOT NULL
              AND status = 'pending'
            """,
            (clock.now(), process_id),
        )

        return

    wait_key = wait["wait_key"]

    payload = wait["payload"]

    due_at = clock.now() + timedelta(
        hours=deadline_hours(payload)
    )

    event = payload.get("event") or "human_review"

    reason = (
        f"Waiting deadline reached for {event}. "
        "Review the current situation without assuming "
        "that the expected event has occurred."
    )

    database.execute(
        """
        WITH cancelled AS (

            UPDATE public.agenda

            SET status = 'cancelled',
                done_at = %s,
                result = 'Waiting point changed.'

            WHERE process_id = %s
              AND wait_key IS NOT NULL
              AND wait_key <> %s
              AND status = 'pending'
        )

        INSERT INTO public.agenda (
            process_id,
            due_at,
            reason,
            created_by,
            wait_key
        )

        VALUES (%s, %s, %s, 'system', %s)

        ON CONFLICT (process_id, wait_key)
        DO NOTHING
        """,
        (
            clock.now(),
            process_id,
            wait_key,
            process_id,
            due_at,
            reason,
            wait_key,
        ),
    )
