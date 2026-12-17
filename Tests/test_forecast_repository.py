from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import Mock

import pytest

from autonomy.forecast import calculate_forecast

from autonomy.forecast_repository import (
    week_start_for,
    save_forecast,
    load_weekly_forecasts,
)

@pytest.mark.parametrize(
    "business_date, expected_week_start",
    [
        (
            date(2026, 12, 14),
            date(2026, 12, 14),
        ),
        (
            date(2026, 12, 17),
            date(2026, 12, 14),
        ),
        (
            date(2027, 1, 1),
            date(2026, 12, 28),
        ),
    ],
)
def test_week_start_for(
    business_date,
    expected_week_start,
):

    assert (
        week_start_for(business_date)
        == expected_week_start
    )

def test_save_forecast():

    database = Mock()

    values = calculate_forecast(
        daily_usage=[Decimal("100")] * 56,
        lead_time_days=3,
    )

    save_forecast(
        company="Masterprojekt",
        item_code="RM-001",
        stock_uom="Kg",
        week_start=date(2026, 12, 14),
        history_start=date(2026, 10, 19),
        history_end_exclusive=date(2026, 12, 14),
        values=values,
        reason="Statistical baseline forecast.",
        calculated_at=datetime(
            2026, 12, 14,
            tzinfo=timezone.utc,
        ),
        db_client=database,
    )

    database.execute.assert_called_once()

    query, params = database.execute.call_args.args

    assert "INSERT INTO public.forecast" in query
    assert "ON CONFLICT" in query

    assert params[0] == "Masterprojekt"
    assert params[1] == "RM-001"
    assert params[6] == Decimal("100")
    assert params[10] == Decimal("300")

def test_load_weekly_forecasts():

    database = Mock()

    database.execute.return_value = [
        (
            "RM-001",
            "Kg",
            date(2026, 12, 14),
            Decimal("100"),
            Decimal("1.3"),
            Decimal("130"),
            Decimal("20"),
            3,
            Decimal("57"),
            Decimal("447"),
            "Christmas demand adjustment.",
            datetime(
                2026, 12, 14,
                tzinfo=timezone.utc,
            ),
        )
    ]

    result = load_weekly_forecasts(
        company="Masterprojekt",
        item_codes=["RM-001"],
        as_of=date(2026, 12, 17),
        db_client=database,
    )

    assert result["RM-001"]["per_day"] == Decimal("130")

    assert result["RM-001"]["safety_stock"] == Decimal("57")

    assert result["RM-001"]["reorder_point"] == Decimal("447")

    query, params = database.execute.call_args.args

    assert params == (
        "Masterprojekt",
        ["RM-001"],
        date(2026, 12, 14),
    )

def test_missing_weekly_forecast():

    database = Mock()
    database.execute.return_value = []

    with pytest.raises(
        LookupError,
        match="Missing weekly forecasts",
    ):

        load_weekly_forecasts(
            company="Masterprojekt",
            item_codes=["RM-001"],
            as_of=date(2026, 12, 17),
            db_client=database,
        )

def test_forecast_rejects_overlapping_history():

    database = Mock()

    values = calculate_forecast(
        daily_usage=[Decimal("100")] * 56,
        lead_time_days=3,
    )

    with pytest.raises(ValueError):

        save_forecast(
            company="Masterprojekt",
            item_code="RM-001",
            stock_uom="Kg",
            week_start=date(2026, 12, 14),
            history_start=date(2026, 10, 19),
            history_end_exclusive=date(2026, 12, 15),
            values=values,
            reason="Invalid history.",
            calculated_at=datetime(
                2026, 12, 14,
                tzinfo=timezone.utc,
            ),
            db_client=database,
        )

    database.execute.assert_not_called()

def test_empty_item_codes():

    database = Mock()

    result = load_weekly_forecasts(
        company="Masterprojekt",
        item_codes=[],
        as_of=date(2026, 12, 17),
        db_client=database,
    )

    assert result == {}

    database.execute.assert_not_called()

