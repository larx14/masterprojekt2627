"""Persistent simulation runs and event execution state."""

import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from simulation.scenario import (
    SimulationScenario,
    events_due,
)


EVENT_FIELDS = (
    "run_id",
    "event_id",
    "company",
    "event_type",
    "due_at",
    "item_code",
    "quantity",
    "stock_uom",
    "status",
)


def _get_db(db_client=None):
    """Return the configured database client."""

    if db_client is not None:
        return db_client

    from config.db_connection import db

    return db


def _utc(value: datetime) -> datetime:
    """Validate and normalize a simulation timestamp."""

    if (
        value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(
            "Simulation timestamps must include a time zone."
        )

    return value.astimezone(timezone.utc)


def create_run(
    scenario: SimulationScenario,
    *,
    started_at: datetime,
    db_client=None,
) -> str:
    """Create a simulation run and all scheduled events atomically."""

    db_client = _get_db(db_client)

    started_at = _utc(started_at)

    run_id = str(uuid4())

    last_event_at = started_at + timedelta(
        hours=max(
            event.after_hours
            for event in scenario.events
        )
    )

    scheduled_events = events_due(
        scenario,
        started_at=started_at,
        previous_at=started_at,
        current_at=last_event_at,
    )

    payload = [
        {
            "event_id": event.event_id,
            "event_type": event.event_type,
            "due_at": event.due_at.isoformat(),
            "item_code": event.item_code,
            "quantity": str(event.quantity),
            "stock_uom": event.stock_uom,
        }
        for event in scheduled_events
    ]

    db_client.execute(
        """
        WITH new_run AS (
            INSERT INTO public.simulation_runs (
                id,
                scenario_id,
                scenario_name,
                company,
                started_at
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING id
        )
        INSERT INTO public.simulation_events (
            run_id,
            event_id,
            event_type,
            due_at,
            item_code,
            quantity,
            stock_uom
        )
        SELECT
            new_run.id,
            event.event_id,
            event.event_type,
            event.due_at,
            event.item_code,
            event.quantity,
            event.stock_uom
        FROM new_run
        CROSS JOIN jsonb_to_recordset(
            %s::jsonb
        ) AS event (
            event_id TEXT,
            event_type TEXT,
            due_at TIMESTAMPTZ,
            item_code TEXT,
            quantity NUMERIC,
            stock_uom TEXT
        )
        """,
        (
            run_id,
            scenario.scenario_id,
            scenario.name,
            scenario.company,
            started_at,
            json.dumps(payload),
        ),
    )

    return run_id


def claim_next_event(
    run_id: str,
    *,
    current_at: datetime,
    db_client=None,
) -> dict[str, Any] | None:
    """Atomically claim the earliest unresolved due event."""

    db_client = _get_db(db_client)

    current_at = _utc(current_at)

    rows = db_client.execute(
        """
        WITH next_event AS (
            SELECT event_id
            FROM public.simulation_events
            WHERE run_id = %s
              AND status <> 'applied'
            ORDER BY due_at, event_id
            LIMIT 1
        )
        UPDATE public.simulation_events AS event
        SET
            status = 'running',
            claimed_at = NOW()
        FROM next_event,
             public.simulation_runs AS run
        WHERE event.run_id = %s
          AND event.event_id = next_event.event_id
          AND run.id = event.run_id
          AND event.status = 'pending'
          AND event.due_at <= %s
        RETURNING
            event.run_id::text,
            event.event_id,
            run.company,
            event.event_type,
            event.due_at,
            event.item_code,
            event.quantity,
            event.stock_uom,
            event.status
        """,
        (
            run_id,
            run_id,
            current_at,
        ),
    )

    if not rows:
        return None

    return dict(
        zip(EVENT_FIELDS, rows[0])
    )


def finish_event(
    run_id: str,
    event_id: str,
    *,
    status: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    db_client=None,
) -> bool:
    """Persist the outcome of a claimed simulation event."""

    if status not in (
        "applied",
        "failed",
        "uncertain",
    ):
        raise ValueError(
            f"Invalid final event status: {status}"
        )

    if status in ("failed", "uncertain") and not error:
        raise ValueError(
            "Failed or uncertain events require an error."
        )

    db_client = _get_db(db_client)

    rows = db_client.execute(
        """
        UPDATE public.simulation_events
        SET
            status = %s,
            result = %s::jsonb,
            error = %s,
            finished_at = NOW()
        WHERE run_id = %s
          AND event_id = %s
          AND status = 'running'
        RETURNING event_id
        """,
        (
            status,
            json.dumps(
                result,
                allow_nan=False,
            ) if result is not None else None,
            error,
            run_id,
            event_id,
        ),
    )

    return bool(rows)


def list_events(
    run_id: str,
    *,
    db_client=None,
) -> list[dict[str, Any]]:
    """Return all events belonging to a simulation run."""

    db_client = _get_db(db_client)

    rows = db_client.execute(
        """
        SELECT
            event.run_id::text,
            event.event_id,
            run.company,
            event.event_type,
            event.due_at,
            event.item_code,
            event.quantity,
            event.stock_uom,
            event.status,
            event.claimed_at,
            event.finished_at,
            event.result,
            event.error
        FROM public.simulation_events AS event
        JOIN public.simulation_runs AS run
          ON run.id = event.run_id
        WHERE event.run_id = %s
        ORDER BY event.due_at, event.event_id
        """,
        (run_id,),
    )

    fields = EVENT_FIELDS + (
        "claimed_at",
        "finished_at",
        "result",
        "error",
    )

    return [
        dict(zip(fields, row))
        for row in (rows or [])
    ]