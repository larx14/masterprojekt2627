import json

from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from simulation.daily_consumption import (
    daily_run_id,
    build_daily_plan,
    plan_completed_days,
    schedule_daily_plan,
    schedule_completed_days,
)


COMPANY = "Masterprojekt"
DAY = date(2026, 12, 23)

def test_daily_run_id_is_stable():

    assert daily_run_id(
        COMPANY, DAY
    ) == daily_run_id(
        COMPANY, DAY
    )


def test_different_days_have_different_run_ids():

    assert daily_run_id(
        COMPANY,
        date(2026, 12, 23),
    ) != daily_run_id(
        COMPANY,
        date(2026, 12, 24),
    )


def test_different_companies_have_different_run_ids():

    assert daily_run_id(
        "Company A", DAY
    ) != daily_run_id(
        "Company B", DAY
    )


def test_daily_plan_is_reproducible():

    first = build_daily_plan(COMPANY, DAY)
    second = build_daily_plan(COMPANY, DAY)

    assert first == second

def test_daily_plan_contains_all_materials():

    plan = build_daily_plan(COMPANY, DAY)

    assert len(plan.events) == 3

    assert {
        event["item_code"]
        for event in plan.events
    } == {
        "RM-001",
        "RM-002",
        "RM-004",
    }

    assert all(
        Decimal(event["quantity"]) > 0
        for event in plan.events
    )

    assert all(
        event["stock_uom"] == "Kg"
        for event in plan.events
    )

def test_christmas_consumption_is_reproducible():

    plan = build_daily_plan(
        COMPANY,
        date(2026, 12, 23),
    )

    quantities = {
        event["item_code"]: Decimal(
            event["quantity"]
        )
        for event in plan.events
    }

    assert quantities == {
        "RM-001": Decimal("624"),
        "RM-002": Decimal("161"),
        "RM-004": Decimal("26"),
    }

def test_daily_event_due_at_end_of_business_day():

    plan = build_daily_plan(COMPANY, DAY)

    assert all(
        event["due_at"]
        == "2026-12-23T22:59:59+00:00"
        for event in plan.events
    )


def test_daily_event_during_summer_time():

    plan = build_daily_plan(
        COMPANY,
        date(2027, 7, 15),
    )

    assert all(
        event["due_at"]
        == "2027-07-15T21:59:59+00:00"
        for event in plan.events
    )

def test_current_day_is_not_completed():

    plans = plan_completed_days(
        company=COMPANY,
        start_date=DAY,
        current_at=datetime(
            2026, 12, 23, 12,
            tzinfo=timezone.utc,
        ),
    )

    assert plans == ()

def test_multiple_completed_days():

    plans = plan_completed_days(
        company=COMPANY,
        start_date=DAY,
        current_at=datetime(
            2026, 12, 27, 8,
            tzinfo=timezone.utc,
        ),
    )

    assert [plan.day for plan in plans] == [
        date(2026, 12, 23),
        date(2026, 12, 24),
        date(2026, 12, 25),
        date(2026, 12, 26),
    ]

    assert sum(
        len(plan.events)
        for plan in plans
    ) == 12

def test_clock_before_simulation_start():

    plans = plan_completed_days(
        company=COMPANY,
        start_date=DAY,
        current_at=datetime(
            2026, 12, 22, 12,
            tzinfo=timezone.utc,
        ),
    )

    assert plans == ()

def test_naive_timestamp_rejected():

    with pytest.raises(ValueError):

        plan_completed_days(
            company=COMPANY,
            start_date=DAY,
            current_at=datetime(
                2026, 12, 24, 12
            ),
        )

def test_schedule_daily_plan():

    db_client = Mock()

    db_client.execute.return_value = [
        ("consumption-RM-001",),
        ("consumption-RM-002",),
        ("consumption-RM-004",),
    ]

    plan = build_daily_plan(COMPANY, DAY)

    result = schedule_daily_plan(
        plan,
        db_client=db_client,
    )

    assert result == "created"

    db_client.execute.assert_called_once()

    query, params = (
        db_client.execute.call_args.args
    )

    assert "ON CONFLICT (id) DO NOTHING" in query
    assert params[0] == plan.run_id

    events = json.loads(params[-1])

    assert len(events) == 3


def test_existing_daily_plan_is_not_recreated():

    db_client = Mock()
    db_client.execute.return_value = []

    plan = build_daily_plan(COMPANY, DAY)

    result = schedule_daily_plan(
        plan,
        db_client=db_client,
    )

    assert result == "existing"


def test_schedule_completed_days():

    db_client = Mock()

    db_client.execute.side_effect = [
        [],
        [
            ("consumption-RM-001",),
            ("consumption-RM-002",),
            ("consumption-RM-004",),
        ],
    ]

    results = schedule_completed_days(
        company=COMPANY,
        start_date=DAY,
        current_at=datetime(
            2026, 12, 25, 8,
            tzinfo=timezone.utc,
        ),
        db_client=db_client,
    )

    assert results == {
        "2026-12-23": "existing",
        "2026-12-24": "created",
    }

    assert db_client.execute.call_count == 2

