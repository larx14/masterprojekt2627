"""Persistence of validated weekly demand forecasts."""

from datetime import date, datetime, timedelta
from typing import Any

from autonomy.forecast import ForecastValues


def week_start_for(as_of: date) -> date:
    """Return the Monday of the given business week."""

    return as_of - timedelta(
        days=as_of.weekday()
    )


def _get_db(db_client=None):
    """Reuse the shared database client."""

    if db_client is not None:
        return db_client

    from config.db_connection import db

    return db

def save_forecast(
    *,
    company: str,
    item_code: str,
    stock_uom: str,
    week_start: date,
    history_start: date,
    history_end_exclusive: date,
    values: ForecastValues,
    reason: str,
    calculated_at: datetime,
    db_client=None,
) -> None:
    """Insert or update one weekly forecast."""

    if week_start.weekday() != 0:
        raise ValueError(
            "Forecast week must start on Monday."
        )

    if not history_start < history_end_exclusive:
        raise ValueError(
            "Invalid consumption history period."
        )

    if history_end_exclusive > week_start:
        raise ValueError(
            "Consumption history overlaps the forecast week."
        )

    if not reason.strip():
        raise ValueError(
            "Forecast reason is required."
        )

    database = _get_db(db_client)

    database.execute(
        """
        INSERT INTO public.forecast (
            company,
            item_code,
            stock_uom,
            week_start,
            base_per_day,
            adjustment_factor,
            per_day,
            daily_standard_deviation,
            lead_time_days,
            safety_stock,
            reorder_point,
            history_start,
            history_end_exclusive,
            reason,
            calculated_at
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s,
            %s, %s, %s, %s, %s
        )
        ON CONFLICT (
            company,
            item_code,
            week_start
        )
        DO UPDATE SET
            stock_uom =
                EXCLUDED.stock_uom,
            base_per_day =
                EXCLUDED.base_per_day,
            adjustment_factor =
                EXCLUDED.adjustment_factor,
            per_day =
                EXCLUDED.per_day,
            daily_standard_deviation =
                EXCLUDED.daily_standard_deviation,
            lead_time_days =
                EXCLUDED.lead_time_days,
            safety_stock =
                EXCLUDED.safety_stock,
            reorder_point =
                EXCLUDED.reorder_point,
            history_start =
                EXCLUDED.history_start,
            history_end_exclusive =
                EXCLUDED.history_end_exclusive,
            reason =
                EXCLUDED.reason,
            calculated_at =
                EXCLUDED.calculated_at
        """,
        (
            company,
            item_code,
            stock_uom,
            week_start,
            values.base_per_day,
            values.adjustment_factor,
            values.per_day,
            values.daily_standard_deviation,
            values.lead_time_days,
            values.safety_stock,
            values.reorder_point,
            history_start,
            history_end_exclusive,
            reason,
            calculated_at,
        ),
    )

def load_weekly_forecasts(
    company: str,
    item_codes: list[str],
    as_of: date,
    *,
    db_client=None,
) -> dict[str, dict[str, Any]]:
    """Load valid forecasts for the requested business week."""

    if not item_codes:
        return {}

    week_start = week_start_for(as_of)

    columns = (
        "item_code",
        "stock_uom",
        "week_start",
        "base_per_day",
        "adjustment_factor",
        "per_day",
        "daily_standard_deviation",
        "lead_time_days",
        "safety_stock",
        "reorder_point",
        "reason",
        "calculated_at",
    )

    database = _get_db(db_client)

    rows = database.execute(
        f"""
        SELECT {", ".join(columns)}
        FROM public.forecast
        WHERE company = %s
          AND item_code = ANY(%s)
          AND week_start = %s
        """,
        (
            company,
            sorted(set(item_codes)),
            week_start,
        ),
    )

    result = {}

    for row in rows or []:

        forecast = dict(
            zip(columns, row, strict=True)
        )

        result[forecast["item_code"]] = forecast

    missing = set(item_codes) - set(result)

    if missing:
        raise LookupError(
            f"Missing weekly forecasts: {sorted(missing)}."
        )

    return result

