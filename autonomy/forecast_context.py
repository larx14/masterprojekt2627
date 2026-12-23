"""Collect dynamic business context for demand forecasting."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Sequence
import os
import holidays

from pydantic import BaseModel, ConfigDict, Field

from autonomy.forecast_source import load_daily_consumption, adjust_history_for_unmet_demand 
from config import clock


class BusinessObservation(BaseModel):
    """A business observation provided by another component."""

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        frozen=True,
    )

    observation_id: str = Field(min_length=1)

    source: str = Field(min_length=1)

    source_reference: str = Field(min_length=1)

    observed_on: date

    description: str = Field(
        min_length=1,
        max_length=2000,
    )


@dataclass(frozen=True)
class ForecastContext:

    company: str
    item_code: str
    item_name: str
    item_group: str
    item_description: str
    stock_uom: str

    as_of: date
    week_start: date
    history_start: date

    data_source: str

    daily_usage: tuple[Decimal, ...]

    evidence: tuple[dict, ...]
    includes_unmet_demand: bool = False
    estimated_history_dates: tuple[date, ...] = ()

    @property
    def baseline_per_day(self) -> Decimal:

        return (
            sum(self.daily_usage, Decimal("0"))
            / Decimal(len(self.daily_usage))
        )

    def to_prompt_data(self) -> dict:
        """Return JSON-compatible context for the LLM."""

        return {
            "company": self.company,
            "item_code": self.item_code,
            "item_name": self.item_name,
            "item_group": self.item_group,
            "item_description": self.item_description,
            "stock_uom": self.stock_uom,
            "as_of": self.as_of.isoformat(),
            "forecast_week_start": self.week_start.isoformat(),
            "forecast_week_end_exclusive": (
                self.week_start + timedelta(days=7)
            ).isoformat(),
            "history_start": self.history_start.isoformat(),
            "history_end_exclusive": self.week_start.isoformat(),
            "consumption_data_source": self.data_source,
            "historical_quantity_basis": (
            "material_demand_including_unmet_demand"
                if self.includes_unmet_demand
                else "actual_consumption"
            ),
            "statistical_daily_consumption": str(
                self.baseline_per_day
            ),
            **(
    {
        "estimated_history_dates": [
                        day.isoformat()
                        for day in self.estimated_history_dates
                    ],
                }
                if self.estimated_history_dates
                else {}
            ),
            "evidence": list(self.evidence),
        }

def summarize_weekly_consumption(
    daily_usage: Sequence[Decimal],
    history_start: date,
) -> list[dict]:
    """Summarize historical consumption in weekly blocks."""

    if not daily_usage or len(daily_usage) % 7 != 0:
        raise ValueError(
            "Consumption history must contain complete weeks."
        )

    if any(
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value < 0
        for value in daily_usage
    ):
        raise ValueError("Invalid consumption history.")

    evidence = []

    for offset in range(0, len(daily_usage), 7):

        block = daily_usage[offset:offset + 7]

        start = history_start + timedelta(days=offset)
        end = start + timedelta(days=7)

        total = sum(block, Decimal("0"))
        average = total / Decimal("7")

        evidence.append({
            "evidence_id": f"history:{start.isoformat()}",
            "source": "consumption_history",
            "start_date": start.isoformat(),
            "end_exclusive": end.isoformat(),
            "total_consumption": str(total),
            "average_daily_consumption": str(average),
        })

    return evidence

def load_calendar_context(
    start_date: date,
    end_exclusive: date,
    *,
    country: str = "DE",
    subdivision: str = "NW",
) -> list[dict]:
    """Return public holidays without interpreting their impact."""

    if start_date >= end_exclusive:
        raise ValueError("Invalid calendar period.")

    years = range(
        start_date.year,
        (end_exclusive - timedelta(days=1)).year + 1,
    )

    calendar = holidays.country_holidays(
        country,
        subdiv=subdivision,
        years=years,
        language="en_US",
    )

    evidence = []

    for day, name in sorted(calendar.items()):

        if start_date <= day < end_exclusive:

            evidence.append({
                "evidence_id": f"calendar:{day.isoformat()}",
                "source": "public_holiday_calendar",
                "date": day.isoformat(),
                "name": name,
                "country": country,
                "subdivision": subdivision,
            })

    return evidence

def build_business_evidence(
    observations: Sequence[BusinessObservation],
    as_of: date,
) -> list[dict]:
    """Convert available business observations into evidence."""

    evidence = []
    seen_ids = set()

    for observation in observations:

        if observation.observed_on > as_of:
            continue

        if observation.observation_id in seen_ids:
            raise ValueError(
                "Duplicate business observation ID."
            )

        seen_ids.add(observation.observation_id)

        evidence.append({
            "evidence_id": (
                f"business:{observation.observation_id}"
            ),
            "source": observation.source,
            "source_reference": observation.source_reference,
            "observed_on": observation.observed_on.isoformat(),
            "description": observation.description,
        })

    return evidence

def build_historical_gap_estimates(
    item_code: str,
    start_date: date,
    end_exclusive: date,
    simulation_start: date,
) -> dict[date, Decimal]:
    """Generate estimates for explicitly documented gaps."""

    from simulation.seed_consumption_history import (
        BASE_CONSUMPTION,
        generate_quantity,
    )

    configured_dates = os.getenv(
        "FORECAST_ESTIMATED_GAP_DATES",
        "",
    )

    dates = {
        date.fromisoformat(value.strip())
        for value in configured_dates.split(",")
        if value.strip()
    }

    if any(day >= simulation_start for day in dates):

        raise ValueError(
            "Historical gap estimates must precede "
            "the active simulation start."
        )

    if item_code not in BASE_CONSUMPTION:
        return {}

    return {
        day: generate_quantity(
            item_code,
            day,
            BASE_CONSUMPTION[item_code],
        )
        for day in sorted(dates)
        if start_date <= day < end_exclusive
    }

def build_forecast_context(
    company: str,
    item_code: str,
    week_start: date,
    *,
    data_source: str,
    as_of: date | None = None,
    history_days: int = 56,
    calendar_days: int = 28,
    country: str = "DE",
    subdivision: str = "NW",
    observations: Sequence[BusinessObservation] = (),
    client=None,
) -> ForecastContext:
    """Collect all available context for an item forecast."""

    as_of = as_of or clock.local().date()

    if week_start.weekday() != 0:
        raise ValueError("Forecast week must start on Monday.")

    if not week_start <= as_of < week_start + timedelta(days=7):
        raise ValueError(
            "Forecast week must contain the evaluation date."
        )

    if history_days < 28 or history_days % 7 != 0:
        raise ValueError(
            "History must contain at least four complete weeks."
        )

    if calendar_days < 7:
        raise ValueError(
            "Calendar horizon must cover the forecast week."
        )

    if client is None:

        from Agent.tools import erpnext_client

        client = erpnext_client

    item = client.get_doc(
        "Item",
        item_code,
    )

    if not item:
        raise LookupError(f"Unknown item: {item_code}")

    stock_uom = item.get("stock_uom")

    if not stock_uom:
        raise ValueError(
            f"Missing stock UOM for {item_code}."
        )

    history_start = week_start - timedelta(
        days=history_days
    )

    includes_unmet_demand = False

    simulation_start = None
    missing_estimates = {}
    estimated_days = set()

    if (
        data_source == "Simulation"
        and os.getenv(
            "FORECAST_INCLUDE_UNMET_DEMAND",
            "off",
        ).lower() == "on"
    ):

        from simulation.seed_consumption_history import (
            BASE_CONSUMPTION,
        )

        if item_code in BASE_CONSUMPTION:

            configured_start = os.getenv(
                "SIMULATION_START_DATE"
            )

            if not configured_start:
                raise ValueError(
                    "SIMULATION_START_DATE must be configured "
                    "when forecasting unmet demand."
                )

            simulation_start = date.fromisoformat(
                configured_start
            )

            missing_estimates = build_historical_gap_estimates(
                item_code=item_code,
                start_date=history_start,
                end_exclusive=week_start,
                simulation_start=simulation_start,
            )

            if missing_estimates and stock_uom != "Kg":
                raise ValueError(
                    "Historical demand estimates require "
                    "the configured stock UOM Kg."
                )

            includes_unmet_demand = True


    history_options = {}

    if missing_estimates:

        history_options = {
            "missing_estimates": missing_estimates,
            "estimated_used": estimated_days,
        }


    daily_usage = load_daily_consumption(
        company=company,
        item_code=item_code,
        start_date=history_start,
        end_exclusive=week_start,
        data_source=data_source,
        client=client,
        **history_options,
    )


    if includes_unmet_demand:

        adjustment_options = {}

        if estimated_days:
            adjustment_options["estimated_days"] = (
                estimated_days
            )

        daily_usage = adjust_history_for_unmet_demand(
            company=company,
            item_code=item_code,
            stock_uom=stock_uom,
            start_date=history_start,
            end_exclusive=week_start,
            daily_usage=daily_usage,
            expected_from=simulation_start,
            **adjustment_options,
        )

    if sum(daily_usage, Decimal("0")) <= 0:
        raise ValueError(
            "Baseline consumption must be positive."
        )

    evidence = []

    weekly_evidence = summarize_weekly_consumption(
        daily_usage=daily_usage,
        history_start=history_start,
    )

    if includes_unmet_demand:

        for entry in weekly_evidence:

            entry["quantity_basis"] = (
                "material_demand_including_unmet_demand"
            )

    evidence.extend(weekly_evidence)
    evidence.extend(
            load_calendar_context(
                start_date=week_start,
                end_exclusive=week_start + timedelta(
                    days=calendar_days
                ),
                country=country,
                subdivision=subdivision,
            )
        )

    evidence.extend(
        build_business_evidence(
            observations=observations,
            as_of=as_of,
        )
    )

    return ForecastContext(
        company=company,
        item_code=item_code,
        item_name=item.get("item_name") or item_code,
        item_group=item.get("item_group") or "",
        item_description=(item.get("description") or "")[:1000],
        stock_uom=stock_uom,
        as_of=as_of,
        week_start=week_start,
        history_start=history_start,
        data_source=data_source,
        daily_usage=tuple(daily_usage),
        evidence=tuple(evidence),
        includes_unmet_demand=includes_unmet_demand,
        estimated_history_dates=tuple(
            sorted(estimated_days)
        ),
    )

