from autonomy.forecast_service import refresh_forecasts
import os

import pytest

from autonomy.forecast_repository import (
    load_weekly_forecasts,
)

def test_live_forecast_service():

    result = refresh_forecasts(
        company="Masterprojekt",
        item_codes=[
            "RM-001",
            "RM-002",
            "RM-004",
        ],
        data_source="Simulation",
        persist=False,
    )

    print(f"\nCompany: {result.company}")
    print(f"Forecast week: {result.week_start}")

    for item_code, forecast in result.forecasts.items():

        print(f"\nItem: {item_code}")

        print(
            f"Baseline: "
            f"{forecast.values.base_per_day:.2f}"
        )

        print(
            f"Adjustment: "
            f"{forecast.adjustment.factor}"
        )

        print(
            f"Adjustment source: "
            f"{forecast.adjustment.source}"
        )

        print(
            f"Daily consumption: "
            f"{forecast.values.per_day:.2f}"
        )

        print(
            f"Lead time: "
            f"{forecast.values.lead_time_days}"
        )

        print(
            f"Safety stock: "
            f"{forecast.values.safety_stock:.2f}"
        )

        print(
            f"Reorder point: "
            f"{forecast.values.reorder_point:.2f}"
        )

        print(f"Reason: {forecast.adjustment.reason}")

        print(f"Follow-up: {forecast.adjustment.follow_up}")

    for item_code, error in result.errors.items():

        print(f"\nFailed item: {item_code}")
        print(f"Error: {error}")

    assert result.successful

    assert len(result.forecasts) == 3

    assert result.saved_items == ()

    assert all(
        forecast.adjustment.source == "llm"
        for forecast in result.forecasts.values()
    )

@pytest.mark.skipif(
    os.getenv("RUN_FORECAST_WRITE_TESTS") != "1",
    reason="Explicit permission for database writes required.",
)
def test_live_forecast_persistence():

    company = "Masterprojekt"

    item_codes = [
        "RM-001",
        "RM-002",
        "RM-004",
    ]

    result = refresh_forecasts(
        company=company,
        item_codes=item_codes,
        data_source="Simulation",
        persist=True,
    )

    assert result.successful, result.errors

    assert set(result.saved_items) == set(item_codes)

    stored = load_weekly_forecasts(
        company=company,
        item_codes=item_codes,
        as_of=result.week_start,
    )

    assert set(stored) == set(item_codes)

    for item_code in item_codes:

        expected = result.forecasts[item_code]
        actual = stored[item_code]

        assert actual["week_start"] == result.week_start

        assert actual["stock_uom"] == (
            expected.context.stock_uom
        )

        assert actual["base_per_day"] == (
            expected.values.base_per_day
        )

        assert actual["adjustment_factor"] == (
            expected.values.adjustment_factor
        )

        assert actual["per_day"] == (
            expected.values.per_day
        )

        assert actual["lead_time_days"] == (
            expected.values.lead_time_days
        )

        assert actual["safety_stock"] == (
            expected.values.safety_stock
        )

        assert actual["reorder_point"] == (
            expected.values.reorder_point
        )

        assert actual["reason"] == expected.reason

        print(f"\nStored forecast: {item_code}")
        print(f"Week: {actual['week_start']}")
        print(f"Daily consumption: {actual['per_day']:.2f}")
        print(f"Reorder point: {actual['reorder_point']:.2f}")

    print("\nAll forecasts successfully persisted and verified.")

