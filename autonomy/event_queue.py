"""Persistent event queue for autonomous agent triggers."""

import json

from dataclasses import dataclass
from typing import Literal

from config.db_connection import db
from services.trigger_context import TriggerContext


FinalStatus = Literal[
    "handed_over",
    "failed",
    "uncertain",
]


@dataclass(frozen=True)
class EnqueueResult:

    queue_id: str
    created: bool


@dataclass(frozen=True)
class QueuedEvent:

    queue_id: str
    process_id: str
    message: str
    trigger_context: TriggerContext
    attempts: int

def enqueue_event(
    process_id: str,
    message: str,
    trigger_context: TriggerContext,
    *,
    db_client=None,
) -> EnqueueResult:
    """Persist an event without creating duplicates."""

    database = db if db_client is None else db_client

    if not process_id or not process_id.strip():
        raise ValueError("Process ID must not be empty.")

    if not message or not message.strip():
        raise ValueError("Event message must not be empty.")

    if not trigger_context.event_id:
        raise ValueError(
            "Persistent events require an event ID."
        )

    context = trigger_context.model_dump(mode="json")

    rows = database.execute(
        """
        INSERT INTO public.agent_events (
            process_id,
            source,
            event_id,
            event_type,
            trigger_context,
            message
        )
        VALUES (%s, %s, %s, %s, %s::jsonb, %s)

        ON CONFLICT (source, event_id)
        DO NOTHING

        RETURNING id
        """,
        (
            process_id,
            trigger_context.source,
            trigger_context.event_id,
            trigger_context.event_type,
            json.dumps(context),
            message,
        ),
    )

    if rows:

        return EnqueueResult(
            queue_id=str(rows[0][0]),
            created=True,
        )

    existing = database.execute(
        """
        SELECT
            id,
            process_id,
            message,
            trigger_context
        FROM public.agent_events
        WHERE source = %s
          AND event_id = %s
        """,
        (
            trigger_context.source,
            trigger_context.event_id,
        ),
    )

    if not existing:
        raise RuntimeError(
            "Existing event could not be loaded."
        )

    queue_id, existing_process, existing_message, existing_context = (
        existing[0]
    )

    if (
        str(existing_process) != process_id
        or existing_message != message
        or existing_context != context
    ):
        raise ValueError(
            "Event ID already exists with different content."
        )

    return EnqueueResult(
        queue_id=str(queue_id),
        created=False,
    )

def claim_next_event(
    *,
    db_client=None,
) -> QueuedEvent | None:
    """Atomically claim the next available event."""

    database = db if db_client is None else db_client

    rows = database.execute(
        """
        WITH next_event AS (
            SELECT id
            FROM public.agent_events
            WHERE status = 'pending'
              AND available_at <= NOW()
            ORDER BY created_at, id
            FOR UPDATE SKIP LOCKED
            LIMIT 1
        )

        UPDATE public.agent_events AS event

        SET status = 'running',
            claimed_at = NOW(),
            attempts = event.attempts + 1

        FROM next_event

        WHERE event.id = next_event.id

        RETURNING
            event.id,
            event.process_id,
            event.message,
            event.trigger_context,
            event.attempts
        """
    )

    if not rows:
        return None

    queue_id, process_id, message, context, attempts = rows[0]

    return QueuedEvent(
        queue_id=str(queue_id),
        process_id=str(process_id),
        message=message,
        trigger_context=TriggerContext.model_validate(
            context
        ),
        attempts=attempts,
    )

def finish_event(
    event: QueuedEvent,
    status: FinalStatus,
    *,
    error: str | None = None,
    db_client=None,
) -> bool:
    """Record the outcome of an event handover."""

    database = db if db_client is None else db_client

    if status not in (
        "handed_over",
        "failed",
        "uncertain",
    ):
        raise ValueError("Invalid final event status.")

    rows = database.execute(
        """
        UPDATE public.agent_events

        SET status = %s,
            finished_at = NOW(),
            last_error = %s

        WHERE id = %s
          AND status = 'running'
          AND attempts = %s

        RETURNING id
        """,
        (
            status,
            error,
            event.queue_id,
            event.attempts,
        ),
    )

    return bool(rows)

def defer_event(
    event: QueuedEvent,
    reason: str,
    *,
    delay_seconds: int = 30,
    db_client=None,
) -> bool:
    """Return an event to the queue before agent execution."""

    database = db if db_client is None else db_client

    if delay_seconds <= 0:
        raise ValueError("Retry delay must be positive.")

    rows = database.execute(
        """
        UPDATE public.agent_events

        SET status = 'pending',
            available_at = NOW()
                + (%s * INTERVAL '1 second'),
            claimed_at = NULL,
            last_error = %s

        WHERE id = %s
          AND status = 'running'
          AND attempts = %s

        RETURNING id
        """,
        (
            delay_seconds,
            reason,
            event.queue_id,
            event.attempts,
        ),
    )

    return bool(rows)

