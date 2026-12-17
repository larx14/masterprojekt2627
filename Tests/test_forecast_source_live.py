from datetime import timedelta
from decimal import Decimal

import pytest

from config import clock

from autonomy.forecast_source import load_daily_consumption
from autonomy.forecast_repository import week_start_for
from autonomy.forecast import calculate_forecast
from autonomy.forecast_lead_time import resolve_lead_time


@pytest.mark.parametrize(
    "item_code",
    [
        "RM-001",
        "RM-002",
        "RM-004",
    ],
)
def test_live_consumption_forecast(item_code):

    today = clock.local().date()

    end_exclusive = week_start_for(today)

    start_date = end_exclusive - timedelta(days=56)

    consumption = load_daily_consumption(
        company="Masterprojekt",
        item_code=item_code,
        start_date=start_date,
        end_exclusive=end_exclusive,
        data_source="Simulation",
    )

    assert len(consumption) == 56

    average = sum(consumption) / Decimal(len(consumption))

    assert average > 0

    forecast = calculate_forecast(
        daily_usage=consumption,
        lead_time_days=3,
    )

    print(f"\nItem: {item_code}")
    print(f"History start: {start_date}")
    print(f"History end (exclusive): {end_exclusive}")
    print(f"History days: {len(consumption)}")
    print(f"Average daily consumption: {average:.2f}")
    print(f"Forecast per day: {forecast.per_day:.2f}")
    print(f"Safety stock: {forecast.safety_stock:.2f}")
    print(f"Reorder point: {forecast.reorder_point:.2f}")

    assert forecast.per_day > 0
    assert forecast.safety_stock >= 0
    assert forecast.reorder_point > 0

@pytest.mark.parametrize(
    "item_code",
    [
        "RM-001",
        "RM-002",
        "RM-016",
        "RM-004"
    ],
)
def test_live_lead_time(item_code):

    result = resolve_lead_time(
        company="Masterprojekt",
        item_code=item_code,
        as_of=week_start_for(
            clock.local().date()
        ),
    )

    print(f"\nItem: {item_code}")
    print(f"Lead time: {result.days} days")
    print(f"Source: {result.source}")
    print(f"Samples: {result.sample_count}")
    print(f"Reason: {result.reason}")

    assert result.days > 0

    assert result.source in (
        "item_master",
        "delivery_history",
    )

    if result.source == "delivery_history":
        assert result.sample_count >= 3