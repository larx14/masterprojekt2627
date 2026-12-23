import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID

import pytest

from simulation.repository import (
    claim_next_event,
    create_run,
    finish_event,
    list_events,
)
from simulation.scenario import load_scenario


SCENARIO_PATH = (
    Path(__file__).resolve().parents[1]
    / "simulation"
    / "scenarios"
    / "P01_material_replenishment.yaml"
)


@pytest.fixture
def scenario():

    return load_scenario(SCENARIO_PATH)


@pytest.fixture
def started_at():

    return datetime.fromisoformat(
        "2026-12-21T08:00:00+01:00"
    )


@pytest.fixture
def db_client():

    return Mock()


@pytest.fixture
def run_id():

    return "00000000-0000-0000-0000-000000000001"


@pytest.fixture
def event_row(run_id, started_at):

    return (
        run_id,
        "consumption-001",
        "Masterprojekt",
        "material_consumption",
        started_at + timedelta(hours=24),
        "RM-001",
        Decimal("500"),
        "Kg",
        "running",
    )


def test_create_run(
    scenario,
    started_at,
    db_client,
):

    run_id = create_run(
        scenario,
        started_at=started_at,
        db_client=db_client,
    )

    assert UUID(run_id)

    db_client.execute.assert_called_once()

    query, params = (
        db_client.execute.call_args.args
    )

    assert "simulation_runs" in query
    assert "simulation_events" in query

    assert params[0] == run_id
    assert params[1] == "P01"
    assert params[3] == "Masterprojekt"

    events = json.loads(params[5])

    assert len(events) == 1
    assert events[0]["event_id"] == "consumption-001"
    assert events[0]["item_code"] == "RM-001"
    assert events[0]["quantity"] == "500"


def test_repeated_scenario_creates_separate_runs(
    scenario,
    started_at,
    db_client,
):

    first = create_run(
        scenario,
        started_at=started_at,
        db_client=db_client,
    )

    second = create_run(
        scenario,
        started_at=started_at,
        db_client=db_client,
    )

    assert first != second
    assert db_client.execute.call_count == 2


def test_claim_due_event(
    run_id,
    started_at,
    event_row,
    db_client,
):

    db_client.execute.return_value = [event_row]

    event = claim_next_event(
        run_id,
        current_at=started_at + timedelta(hours=24),
        db_client=db_client,
    )

    assert event["event_id"] == "consumption-001"
    assert event["company"] == "Masterprojekt"
    assert event["item_code"] == "RM-001"
    assert event["quantity"] == Decimal("500")
    assert event["status"] == "running"


def test_no_claimable_event(
    run_id,
    started_at,
    db_client,
):

    db_client.execute.return_value = []

    result = claim_next_event(
        run_id,
        current_at=started_at,
        db_client=db_client,
    )

    assert result is None


def test_finish_applied_event(
    run_id,
    db_client,
):

    db_client.execute.return_value = [
        ("consumption-001",)
    ]

    result = finish_event(
        run_id,
        "consumption-001",
        status="applied",
        result={
            "stock_entry": "TEST-STOCK-ENTRY",
        },
        db_client=db_client,
    )

    assert result is True

    query, params = (
        db_client.execute.call_args.args
    )

    assert params[0] == "applied"

    assert json.loads(params[1]) == {
        "stock_entry": "TEST-STOCK-ENTRY"
    }


def test_finish_unclaimed_event(
    run_id,
    db_client,
):

    db_client.execute.return_value = []

    result = finish_event(
        run_id,
        "consumption-001",
        status="applied",
        db_client=db_client,
    )

    assert result is False


@pytest.mark.parametrize(
    "status",
    [
        "pending",
        "running",
        "unknown",
    ],
)
def test_invalid_final_status(
    run_id,
    status,
    db_client,
):

    with pytest.raises(ValueError):

        finish_event(
            run_id,
            "consumption-001",
            status=status,
            db_client=db_client,
        )

    db_client.execute.assert_not_called()


@pytest.mark.parametrize(
    "status",
    [
        "failed",
        "uncertain",
    ],
)
def test_error_required_for_unsuccessful_event(
    run_id,
    status,
    db_client,
):

    with pytest.raises(
        ValueError,
        match="require an error",
    ):

        finish_event(
            run_id,
            "consumption-001",
            status=status,
            db_client=db_client,
        )

    db_client.execute.assert_not_called()


def test_finish_uncertain_event(
    run_id,
    db_client,
):

    db_client.execute.return_value = [
        ("consumption-001",)
    ]

    result = finish_event(
        run_id,
        "consumption-001",
        status="uncertain",
        error="ERPNext request timed out.",
        db_client=db_client,
    )

    assert result is True


def test_list_events(
    run_id,
    event_row,
    db_client,
):

    db_client.execute.return_value = [
        event_row + (
            None,
            None,
            None,
            None,
        )
    ]

    events = list_events(
        run_id,
        db_client=db_client,
    )

    assert len(events) == 1
    assert events[0]["event_id"] == "consumption-001"
    assert events[0]["status"] == "running"


def test_list_empty_run(
    run_id,
    db_client,
):

    db_client.execute.return_value = []

    assert list_events(
        run_id,
        db_client=db_client,
    ) == []
    