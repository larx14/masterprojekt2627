"""Execute daily consumption as a scheduled simulation job."""

from datetime import (
    date,
    datetime,
    time,
    timedelta,
    timezone,
)

from config import clock

from simulation.daily_consumption import (
    SCENARIO_ID,
    plan_completed_days,
    schedule_daily_plan,
)

from simulation.consumption_runner import (
    ensure_writes_allowed,
    run_one_consumption,
)

from simulation.repository import list_events

def check_clock_not_rewound(
    company: str,
    current_day: date,
    *,
    db_client,
) -> None:
    """Reject clock rewinds across processed simulation events."""

    start_of_day = datetime.combine(
        current_day,
        time.min,
        tzinfo=clock.TZ,
    ).astimezone(timezone.utc)

    rows = db_client.execute(
        """
        SELECT e.event_id
        FROM public.simulation_events e
        JOIN public.simulation_runs r
            ON r.id = e.run_id
        WHERE r.company = %s
          AND r.scenario_id = %s
          AND e.due_at >= %s
          AND e.status IN (
              'applied',
              'running',
              'uncertain'
          )
        LIMIT 1
        """,
        (
            company,
            SCENARIO_ID,
            start_of_day,
        ),
    )

    if rows:

        raise RuntimeError(
            "Simulated clock was moved backwards "
            "across processed consumption events. "
            "Manual reconciliation required."
        )

def daily_event_statuses(
    plan,
    *,
    db_client,
) -> dict[str, str]:
    """Load and validate persisted daily event statuses."""

    rows = list_events(
        plan.run_id,
        db_client=db_client,
    )

    expected = {
        event["event_id"]
        for event in plan.events
    }

    statuses = {}

    for row in rows:

        event_id = row["event_id"]

        if event_id in statuses:

            raise RuntimeError(
                "Duplicate persisted simulation event."
            )

        statuses[event_id] = row["status"]

    if set(statuses) != expected:

        raise RuntimeError(
            "Persisted daily simulation events "
            "do not match the daily plan."
        )

    return statuses

def run_daily_simulation(
    company: str,
    start_date: date,
    warehouse: str,
    *,
    client=None,
    db_client=None,
) -> dict:
    """Process completed daily material consumption."""

    if db_client is None:

        from config.db_connection import db

        db_client = db

    current_at = ensure_writes_allowed(
        allow_running_clock=True
    )

    current_day = clock.local(current_at).date()

    previous_day = (
        current_day - timedelta(days=1)
    )

    check_clock_not_rewound(
        company,
        current_day,
        db_client=db_client,
    )

    plans = plan_completed_days(
        company=company,
        start_date=start_date,
        current_at=current_at,
    )

    pending_plans = []

    for plan in plans:

        schedule_daily_plan(
            plan,
            db_client=db_client,
        )

        statuses = daily_event_statuses(
            plan,
            db_client=db_client,
        )

        for event_id, status in statuses.items():

            if status not in ("pending", "applied"):

                raise RuntimeError(
                    f"Simulation event {event_id} "
                    f"on {plan.day} has status {status}. "
                    "Manual reconciliation required."
                )

        pending = {
            event_id
            for event_id, status in statuses.items()
            if status == "pending"
        }

        if pending:

            if plan.day != previous_day:

                raise RuntimeError(
                    f"Unprocessed historical consumption "
                    f"on {plan.day}. "
                    "Automatic backdated consumption "
                    "is not supported."
                )

            pending_plans.append(
                (plan, pending)
            )

    applied = 0

    for plan, pending in pending_plans:

        expected_events = set(pending)

        while expected_events:

            result = run_one_consumption(
                plan.run_id,
                warehouse=warehouse,
                client=client,
                db_client=db_client,
                allow_partial=True,
                automatic_day=current_day,
            )

            status = result.get("status")
            event_id = result.get("event_id")

            if status != "applied":

                raise RuntimeError(
                    f"Daily consumption failed for "
                    f"{event_id}: {status}. "
                    f"{result.get('error') or ''}"
                )

            if event_id not in expected_events:

                raise RuntimeError(
                    "Unexpected simulation event "
                    "was processed."
                )

            expected_events.remove(event_id)

            applied += 1

        final_statuses = daily_event_statuses(
            plan,
            db_client=db_client,
        )

        if any(
            status != "applied"
            for status in final_statuses.values()
        ):

            raise RuntimeError(
                "Daily consumption is incomplete."
            )

    finished_at = ensure_writes_allowed(
        allow_running_clock=True
    )

    if clock.local(finished_at).date() != current_day:

        raise RuntimeError(
            "Business day changed during "
            "daily simulation."
        )

    return {
        "status": (
            "applied" if applied else "idle"
        ),
        "business_day": current_day.isoformat(),
        "applied": applied,
    }

