from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from simulation.scenario import (
    SimulationScenario,
    events_due,
    load_scenario,
)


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


def test_load_scenario(scenario):

    assert scenario.scenario_id == "P01"
    assert scenario.company == "Masterprojekt"
    assert len(scenario.events) == 1

    event = scenario.events[0]

    assert event.item_code == "RM-001"
    assert event.quantity == Decimal("500")
    assert event.stock_uom == "Kg"


def test_no_event_before_due_time(
    scenario,
    started_at,
):

    result = events_due(
        scenario,
        started_at=started_at,
        previous_at=started_at,
        current_at=started_at + timedelta(hours=12),
    )

    assert result == ()


def test_event_at_exact_due_time(
    scenario,
    started_at,
):

    result = events_due(
        scenario,
        started_at=started_at,
        previous_at=started_at,
        current_at=started_at + timedelta(hours=24),
    )

    assert len(result) == 1

    assert result[0].event_id == "consumption-001"
    assert result[0].quantity == Decimal("500")


def test_event_detected_after_large_time_jump(
    scenario,
    started_at,
):

    result = events_due(
        scenario,
        started_at=started_at,
        previous_at=started_at,
        current_at=started_at + timedelta(hours=48),
    )

    assert len(result) == 1


def test_event_not_returned_in_next_interval(
    scenario,
    started_at,
):

    result = events_due(
        scenario,
        started_at=started_at,
        previous_at=started_at + timedelta(hours=24),
        current_at=started_at + timedelta(hours=48),
    )

    assert result == ()


def test_backwards_time_rejected(
    scenario,
    started_at,
):

    with pytest.raises(
        ValueError,
        match="cannot move backwards",
    ):

        events_due(
            scenario,
            started_at=started_at,
            previous_at=started_at + timedelta(hours=48),
            current_at=started_at + timedelta(hours=24),
        )


def test_naive_timestamp_rejected(
    scenario,
    started_at,
):

    with pytest.raises(
        ValueError,
        match="time zone",
    ):

        events_due(
            scenario,
            started_at=started_at.replace(tzinfo=None),
            previous_at=started_at,
            current_at=started_at + timedelta(hours=24),
        )


def test_duplicate_event_ids_rejected(scenario):

    data = scenario.model_dump()

    data["events"] = [
        data["events"][0],
        data["events"][0],
    ]

    with pytest.raises(
        ValidationError,
        match="event IDs must be unique",
    ):

        SimulationScenario.model_validate(data)


@pytest.mark.parametrize(
    "quantity",
    [
        0,
        -500,
        "NaN",
        "Infinity",
    ],
)
def test_invalid_consumption_rejected(
    scenario,
    quantity,
):

    data = scenario.model_dump()

    data["events"][0]["quantity"] = quantity

    with pytest.raises(ValidationError):

        SimulationScenario.model_validate(data)


def test_unknown_event_type_rejected(scenario):

    data = scenario.model_dump()

    data["events"][0]["event_type"] = "unknown_event"

    with pytest.raises(ValidationError):

        SimulationScenario.model_validate(data)


def test_events_sorted_chronologically(
    scenario,
    started_at,
):

    data = scenario.model_dump()

    data["events"] = [
        {
            **data["events"][0],
            "event_id": "later-event",
            "after_hours": 48,
        },
        {
            **data["events"][0],
            "event_id": "earlier-event",
            "after_hours": 24,
        },
    ]

    modified_scenario = (
        SimulationScenario.model_validate(data)
    )

    result = events_due(
        modified_scenario,
        started_at=started_at,
        previous_at=started_at,
        current_at=started_at + timedelta(hours=72),
    )

    assert [
        event.event_id
        for event in result
    ] == [
        "earlier-event",
        "later-event",
    ]
    