"""Coordinate weekly material demand forecasts."""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Sequence, Callable

from config import clock

from autonomy.forecast import (
    ForecastValues,
    calculate_forecast,
)

from autonomy.forecast_context import (
    BusinessObservation,
    ForecastContext,
    build_forecast_context,
)

from autonomy.forecast_lead_time import (
    LeadTimeResult,
    resolve_lead_time,
)

from autonomy.forecast_llm import (
    ForecastAdjustment,
    suggest_adjustment,
)

from autonomy.forecast_repository import (
    save_forecast,
    week_start_for,
)


@dataclass(frozen=True)
class ItemForecast:

    context: ForecastContext
    lead_time: LeadTimeResult
    adjustment: ForecastAdjustment
    values: ForecastValues
    reason: str


@dataclass(frozen=True)
class ForecastRunResult:

    company: str
    week_start: date
    calculated_at: datetime

    forecasts: dict[str, ItemForecast]
    errors: dict[str, str]

    saved_items: tuple[str, ...]

    @property
    def successful(self) -> bool:

        return not self.errors

def build_forecast_reason(
    context: ForecastContext,
    lead_time: LeadTimeResult,
    adjustment: ForecastAdjustment,
) -> str:
    """Combine the statistical and contextual forecast explanation."""

    parts = [
        f"Consumption data source: {context.data_source}.",

        f"Historical period: "
        f"{context.history_start} to "
        f"{context.week_start} (exclusive).",

        f"Statistical daily consumption: "
        f"{context.baseline_per_day:.2f} "
        f"{context.stock_uom}.",

        f"Lead time: {lead_time.reason}",

        f"Adjustment source: {adjustment.source}.",

        f"Adjustment factor: {adjustment.factor}.",

        f"Adjustment reason: {adjustment.reason}",
    ]

    if adjustment.evidence_ids:

        parts.append(
            "Referenced evidence: "
            + ", ".join(adjustment.evidence_ids)
            + "."
        )

    if adjustment.follow_up:

        parts.append(
            f"Additional investigation required: "
            f"{adjustment.follow_up}"
        )

    if context.includes_unmet_demand:

        parts.append(
            "Historical demand includes verified "
            "unmet material demand from simulation events. "
            "Stockouts do not reduce the historical "
            "demand baseline."
        )
    estimated_dates = getattr(
    context,
    "estimated_history_dates",
    (),
)

    if estimated_dates:

        parts.append(
            "Synthetic demand estimates were used for "
            "documented historical simulation gaps: "
            + ", ".join(
                day.isoformat()
                for day in estimated_dates
            )
            + ". These estimates do not represent verified "
            "material consumption or stock movements."
        )

    return "\n".join(parts)

def prepare_item_forecast(
    company: str,
    item_code: str,
    week_start: date,
    as_of: date,
    *,
    data_source: str,
    observations: Sequence[BusinessObservation] = (),
    client=None,
    model=None,
) -> ItemForecast:
    """Calculate an item forecast without persisting it."""

    context = build_forecast_context(
        company=company,
        item_code=item_code,
        week_start=week_start,
        as_of=as_of,
        data_source=data_source,
        observations=observations,
        client=client,
    )

    lead_time = resolve_lead_time(
        company=company,
        item_code=item_code,
        as_of=week_start,
        client=client,
    )

    adjustment = suggest_adjustment(
        context,
        model=model,
    )

    values = calculate_forecast(
        daily_usage=context.daily_usage,
        lead_time_days=lead_time.days,
        adjustment_factor=adjustment.factor,
    )

    reason = build_forecast_reason(
        context=context,
        lead_time=lead_time,
        adjustment=adjustment,
    )

    return ItemForecast(
        context=context,
        lead_time=lead_time,
        adjustment=adjustment,
        values=values,
        reason=reason,
    )

def refresh_forecasts(
    company: str,
    item_codes: Sequence[str],
    *,
    data_source: str,
    observations: Sequence[BusinessObservation] = (),
    persist: bool = False,
    client=None,
    model=None,
    db_client=None,
    should_stop: Callable[[], bool] | None = None,
) -> ForecastRunResult:
    """Refresh weekly forecasts for the requested items."""

    if data_source not in ("Simulation", "Actual"):
        raise ValueError("Unsupported forecast data source.")

    if persist and data_source != "Simulation":
        raise ValueError(
            "Only simulation forecasts can be persisted "
            "by the current prototype."
        )

    calculated_at = clock.now()

    today = clock.local(calculated_at).date()

    week_start = week_start_for(today)

    forecasts = {}
    errors = {}
    saved_items = []

    for item_code in sorted(set(item_codes)):

        try:

            forecast = prepare_item_forecast(
                company=company,
                item_code=item_code,
                week_start=week_start,
                as_of=today,
                data_source=data_source,
                observations=observations,
                client=client,
                model=model,
            )

            if persist:

                if should_stop is not None and should_stop():

                    raise RuntimeError(
                        "Forecast persistence stopped by emergency stop."
                    )

                save_forecast(
                    company=company,
                    item_code=item_code,
                    stock_uom=forecast.context.stock_uom,
                    week_start=week_start,
                    history_start=forecast.context.history_start,
                    history_end_exclusive=week_start,
                    values=forecast.values,
                    reason=forecast.reason,
                    calculated_at=calculated_at,
                    db_client=db_client,
                )

                saved_items.append(item_code)

            forecasts[item_code] = forecast

        except Exception as exc:

            errors[item_code] = (
                f"{type(exc).__name__}: {exc}"
            )

    return ForecastRunResult(
        company=company,
        week_start=week_start,
        calculated_at=calculated_at,
        forecasts=forecasts,
        errors=errors,
        saved_items=tuple(saved_items),
    )

