"""Deterministic demand forecast calculations."""

from dataclasses import dataclass
from decimal import Decimal
from collections.abc import Sequence


@dataclass(frozen=True)
class ForecastValues:
    """Calculated demand and inventory planning values."""

    base_per_day: Decimal
    adjustment_factor: Decimal
    per_day: Decimal
    daily_standard_deviation: Decimal
    lead_time_days: int
    safety_stock: Decimal
    reorder_point: Decimal


def calculate_forecast(
    daily_usage: Sequence[Decimal],
    lead_time_days: int,
    adjustment_factor: Decimal = Decimal("1"),
    safety_factor: Decimal = Decimal("1.65"),
    minimum_history_days: int = 28,
) -> ForecastValues:
    """Calculate demand, safety stock and reorder point."""

    if (
        type(minimum_history_days) is not int
        or minimum_history_days <= 0
    ):
        raise ValueError(
            "Minimum history must be a positive integer."
        )

    if len(daily_usage) < minimum_history_days:
        raise ValueError(
            "Insufficient consumption history."
        )

    if (
        type(lead_time_days) is not int
        or lead_time_days <= 0
    ):
        raise ValueError(
            "Lead time must be a positive integer."
        )

    if (
        not isinstance(adjustment_factor, Decimal)
        or not adjustment_factor.is_finite()
        or not Decimal("0.75") <= adjustment_factor <= Decimal("1.50")
    ):
        raise ValueError(
            "Invalid forecast adjustment factor."
        )

    if (
        not isinstance(safety_factor, Decimal)
        or not safety_factor.is_finite()
        or safety_factor <= 0
    ):
        raise ValueError(
            "Safety factor must be positive."
        )

    for usage in daily_usage:

        if (
            not isinstance(usage, Decimal)
            or not usage.is_finite()
            or usage < 0
        ):
            raise ValueError(
                "Invalid daily consumption value."
            )

    number_of_days = Decimal(len(daily_usage))

    base_per_day = (
        sum(daily_usage, Decimal("0"))
        / number_of_days
    )

    if base_per_day <= 0:
        raise ValueError(
            "Average daily consumption must be positive."
        )

    variance = (
        sum(
            (
                (usage - base_per_day) ** 2
                for usage in daily_usage
            ),
            Decimal("0"),
        )
        / number_of_days
    )

    standard_deviation = variance.sqrt()

    per_day = base_per_day * adjustment_factor

    safety_stock = (
        safety_factor
        * standard_deviation
        * Decimal(lead_time_days).sqrt()
    )

    reorder_point = (
        per_day * Decimal(lead_time_days)
        + safety_stock
    )

    return ForecastValues(
        base_per_day=base_per_day,
        adjustment_factor=adjustment_factor,
        per_day=per_day,
        daily_standard_deviation=standard_deviation,
        lead_time_days=lead_time_days,
        safety_stock=safety_stock,
        reorder_point=reorder_point,
    )
