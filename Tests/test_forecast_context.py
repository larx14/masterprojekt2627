from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy.forecast_context import (
    BusinessObservation,
    summarize_weekly_consumption,
    load_calendar_context,
    build_business_evidence,
    build_forecast_context,
)


WEEK_START = date(2026, 12, 14)
AS_OF = date(2026, 12, 17)
HISTORY_START = WEEK_START - timedelta(days=56)


@pytest.fixture
def client():

    client = Mock()

    client.get_doc.return_value = {
        "name": "RM-001",
        "item_name": "Wheat Flour",
        "item_group": "Raw Material",
        "description": "Flour used for bakery products.",
        "stock_uom": "Kg",
    }

    client.get_list.return_value = [
        {
            "name": f"CONS-{offset}",
            "usage_date": (
                HISTORY_START + timedelta(days=offset)
            ).isoformat(),
            "consumed_qty": 100,
            "stock_uom": "Kg",
        }
        for offset in range(56)
    ]

    client.get_count.return_value = 56

    return client


@pytest.fixture
def observation():

    return BusinessObservation(
        observation_id="mail-125",
        source="customer_email",
        source_reference="MAIL-125",
        observed_on=AS_OF,
        description="Customer requests additional bread rolls.",
    )


def test_weekly_consumption_summary():

    result = summarize_weekly_consumption(
        daily_usage=[
            Decimal("100")
        ] * 7 + [
            Decimal("150")
        ] * 7,
        history_start=HISTORY_START,
    )

    assert len(result) == 2

    assert result[0]["average_daily_consumption"] == "100"
    assert result[1]["average_daily_consumption"] == "150"


def test_incomplete_week_rejected():

    with pytest.raises(ValueError):

        summarize_weekly_consumption(
            daily_usage=[Decimal("100")] * 8,
            history_start=HISTORY_START,
        )


def test_christmas_calendar():

    result = load_calendar_context(
        start_date=date(2026, 12, 14),
        end_exclusive=date(2027, 1, 10),
    )

    holiday_dates = {
        row["date"]
        for row in result
    }

    assert "2026-12-25" in holiday_dates
    assert "2026-12-26" in holiday_dates
    assert "2027-01-01" in holiday_dates


def test_calendar_excludes_outside_period():

    result = load_calendar_context(
        start_date=date(2026, 12, 20),
        end_exclusive=date(2026, 12, 25),
    )

    assert all(
        row["date"] < "2026-12-25"
        for row in result
    )


def test_business_observation(observation):

    result = build_business_evidence(
        [observation],
        AS_OF,
    )

    assert len(result) == 1

    assert result[0]["evidence_id"] == "business:mail-125"
    assert result[0]["source"] == "customer_email"


def test_future_observation_excluded(observation):

    future = observation.model_copy(
        update={
            "observed_on": date(2026, 12, 18)
        }
    )

    result = build_business_evidence(
        [future],
        AS_OF,
    )

    assert result == []


def test_duplicate_observation_rejected(observation):

    with pytest.raises(
        ValueError,
        match="Duplicate business observation",
    ):

        build_business_evidence(
            [observation, observation],
            AS_OF,
        )


def test_complete_forecast_context(client, observation):

    context = build_forecast_context(
        company="Masterprojekt",
        item_code="RM-001",
        week_start=WEEK_START,
        as_of=AS_OF,
        data_source="Simulation",
        observations=[observation],
        client=client,
    )

    assert context.item_name == "Wheat Flour"
    assert context.stock_uom == "Kg"
    assert len(context.daily_usage) == 56
    assert context.baseline_per_day == Decimal("100")

    evidence_ids = {
        row["evidence_id"]
        for row in context.evidence
    }

    assert "business:mail-125" in evidence_ids
    assert "calendar:2026-12-25" in evidence_ids
    assert "history:2026-12-07" in evidence_ids

    history = [
        row
        for row in context.evidence
        if row["source"] == "consumption_history"
    ]

    assert len(history) == 8

    payload = context.to_prompt_data()

    assert payload["statistical_daily_consumption"] == "100"
    assert payload["consumption_data_source"] == "Simulation"


def test_invalid_forecast_week(client):

    with pytest.raises(
        ValueError,
        match="Monday",
    ):

        build_forecast_context(
            company="Masterprojekt",
            item_code="RM-001",
            week_start=date(2026, 12, 15),
            as_of=AS_OF,
            data_source="Simulation",
            client=client,
        )
        