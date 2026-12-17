from decimal import Decimal

import pytest

from autonomy.forecast import calculate_forecast

def test_constant_daily_consumption():

    result = calculate_forecast(
        daily_usage=[Decimal("100")] * 56,
        lead_time_days=3,
    )

    assert result.base_per_day == Decimal("100")
    assert result.per_day == Decimal("100")
    assert result.safety_stock == Decimal("0")
    assert result.reorder_point == Decimal("300")

def test_variable_daily_consumption():

    result = calculate_forecast(
        daily_usage=[
            Decimal("0"),
            Decimal("20"),
        ] * 28,
        lead_time_days=4,
    )

    assert result.base_per_day == Decimal("10")
    assert result.daily_standard_deviation == Decimal("10")

    assert result.safety_stock == Decimal("33")

    assert result.reorder_point == Decimal("73")

def test_seasonal_forecast_adjustment():

    result = calculate_forecast(
        daily_usage=[Decimal("100")] * 56,
        lead_time_days=3,
        adjustment_factor=Decimal("1.3"),
    )

    assert result.base_per_day == Decimal("100")
    assert result.per_day == Decimal("130")

    assert result.reorder_point == Decimal("390")

def test_insufficient_consumption_history():

    with pytest.raises(ValueError):

        calculate_forecast(
            daily_usage=[Decimal("100")] * 10,
            lead_time_days=3,
        )


@pytest.mark.parametrize(
    "lead_time",
    [0, -1],
)
def test_invalid_lead_time(lead_time):

    with pytest.raises(ValueError):

        calculate_forecast(
            daily_usage=[Decimal("100")] * 56,
            lead_time_days=lead_time,
        )


@pytest.mark.parametrize(
    "factor",
    [
        Decimal("0"),
        Decimal("0.5"),
        Decimal("2"),
        Decimal("NaN"),
    ],
)
def test_invalid_adjustment_factor(factor):

    with pytest.raises(ValueError):

        calculate_forecast(
            daily_usage=[Decimal("100")] * 56,
            lead_time_days=3,
            adjustment_factor=factor,
        )


@pytest.mark.parametrize(
    "usage",
    [
        Decimal("-1"),
        Decimal("NaN"),
        Decimal("Infinity"),
    ],
)
def test_invalid_consumption_data(usage):

    with pytest.raises(ValueError):

        calculate_forecast(
            daily_usage=[usage] * 56,
            lead_time_days=3,
        )

def test_zero_average_consumption():

    with pytest.raises(ValueError):

        calculate_forecast(
            daily_usage=[Decimal("0")] * 56,
            lead_time_days=3,
        )

