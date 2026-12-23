"""Generate and schedule daily material consumption events."""

import argparse
import json
import os

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from uuid import NAMESPACE_URL, uuid5

from config import clock

from simulation.seed_consumption_history import (
    BASE_CONSUMPTION,
    generate_quantity,
)


SCENARIO_ID = "DAILY-CONSUMPTION"


@dataclass(frozen=True)
class DailyConsumptionPlan:
    """Material consumption events for one business day."""

    run_id: str
    company: str
    day: date
    started_at: datetime
    events: tuple[dict, ...]

def daily_run_id(
    company: str,
    day: date,
) -> str:
    """Return a stable run ID for a company and business day."""

    key = json.dumps([
        SCENARIO_ID,
        company,
        day.isoformat(),
    ])

    return str(uuid5(NAMESPACE_URL, key))

def build_daily_plan(
    company: str,
    day: date,
) -> DailyConsumptionPlan:
    """Build deterministic consumption events for one day."""

    if not company or not company.strip():
        raise ValueError("Company must not be empty.")

    started_at = datetime.combine(
        day,
        time.min,
        tzinfo=clock.TZ,
    ).astimezone(timezone.utc)

    due_at = datetime.combine(
        day,
        time(23, 59, 59),
        tzinfo=clock.TZ,
    ).astimezone(timezone.utc)

    events = []

    for item_code, base_consumption in sorted(
        BASE_CONSUMPTION.items()
    ):

        quantity = generate_quantity(
            item_code,
            day,
            base_consumption,
        )

        if not quantity.is_finite() or quantity <= 0:
            raise ValueError(
                f"Invalid daily demand for {item_code}."
            )

        events.append({
            "event_id": f"consumption-{item_code}",
            "event_type": "material_consumption",
            "due_at": due_at.isoformat(),
            "item_code": item_code,
            "quantity": str(quantity),
            "stock_uom": "Kg",
        })

    return DailyConsumptionPlan(
        run_id=daily_run_id(company, day),
        company=company,
        day=day,
        started_at=started_at,
        events=tuple(events),
    )

def plan_completed_days(
    company: str,
    start_date: date,
    current_at: datetime,
) -> tuple[DailyConsumptionPlan, ...]:
    """Build consumption plans for completed business days."""

    if (
        current_at.tzinfo is None
        or current_at.utcoffset() is None
    ):
        raise ValueError(
            "Current time must include a time zone."
        )

    current_day = clock.local(current_at).date()

    plans = []
    day = start_date

    while day < current_day:

        plans.append(
            build_daily_plan(company, day)
        )

        day += timedelta(days=1)

    return tuple(plans)

def schedule_daily_plan(
    plan: DailyConsumptionPlan,
    *,
    db_client=None,
) -> str:
    """Atomically persist one daily run and its events."""

    if db_client is None:
        from config.db_connection import db

        db_client = db

    rows = db_client.execute(
        """
        WITH inserted_run AS (
            INSERT INTO public.simulation_runs (
                id,
                scenario_id,
                scenario_name,
                company,
                started_at
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (id) DO NOTHING
            RETURNING id
        )
        INSERT INTO public.simulation_events (
            run_id,
            event_id,
            event_type,
            due_at,
            item_code,
            quantity,
            stock_uom,
            status
        )
        SELECT
            inserted_run.id,
            event.event_id,
            event.event_type,
            event.due_at,
            event.item_code,
            event.quantity,
            event.stock_uom,
            'pending'
        FROM inserted_run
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
        RETURNING event_id
        """,
        (
            plan.run_id,
            SCENARIO_ID,
            f"Daily consumption: {plan.day.isoformat()}",
            plan.company,
            plan.started_at,
            json.dumps(plan.events),
        ),
    )

    if not rows:
        return "existing"

    if len(rows) != len(plan.events):
        raise RuntimeError(
            "Unexpected number of scheduled events."
        )

    return "created"

def schedule_completed_days(
    company: str,
    start_date: date,
    current_at: datetime,
    *,
    db_client=None,
) -> dict[str, str]:
    """Schedule all completed business days."""

    plans = plan_completed_days(
        company=company,
        start_date=start_date,
        current_at=current_at,
    )

    results = {}

    for plan in plans:

        results[plan.day.isoformat()] = (
            schedule_daily_plan(
                plan,
                db_client=db_client,
            )
        )

    return results

def main() -> None:
    """Preview or schedule daily material consumption."""

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--company",
        default=os.getenv(
            "AUTONOMY_COMPANY",
            "Masterprojekt",
        ),
    )

    parser.add_argument(
        "--start-date",
        default=os.getenv("SIMULATION_START_DATE"),
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Persist consumption events.",
    )

    args = parser.parse_args()

    if not args.start_date:
        parser.error(
            "Provide --start-date or SIMULATION_START_DATE."
        )

    start_date = date.fromisoformat(args.start_date)

    clock_status = clock.status()

    if not (
        clock_status.get("enabled")
        and clock_status.get("available")
    ):
        raise RuntimeError(
            "Simulated clock is unavailable."
        )

    current_at = datetime.fromisoformat(
        clock_status["now"]
    )

    plans = plan_completed_days(
        company=args.company,
        start_date=start_date,
        current_at=current_at,
    )

    print(f"Company: {args.company}")
    print(f"Start date: {start_date}")
    print(f"Simulation time: {clock.local(current_at)}")
    print(f"Completed days: {len(plans)}")
    print(f"Consumption events: {sum(len(p.events) for p in plans)}")

    if args.apply:

        from autonomy import kill_switch

        if kill_switch.is_stopped():
            raise RuntimeError(
                "Emergency stop is active."
            )

        if not clock_status.get("paused"):
            raise RuntimeError(
                "Pause the simulated clock before manual scheduling."
            )

    for plan in plans:

        print(f"\nDate: {plan.day}")
        print(f"Run ID: {plan.run_id}")

        for event in plan.events:

            print(
                f"{event['item_code']}: "
                f"{event['quantity']} "
                f"{event['stock_uom']}"
            )

        if args.apply:

            result = schedule_daily_plan(plan)

            print(f"Status: {result}")

    if not args.apply:
        print("\nDry run. No events were persisted.")


if __name__ == "__main__":
    main()