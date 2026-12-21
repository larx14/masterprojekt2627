"""Load and validate deterministic simulation scenarios."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)


class ConsumptionEvent(BaseModel):
    """A scheduled material consumption event."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    event_id: str = Field(min_length=1)
    after_hours: int = Field(gt=0)

    event_type: Literal["material_consumption"]

    item_code: str = Field(min_length=1)
    quantity: Decimal = Field(
        gt=0,
        allow_inf_nan=False,
    )
    stock_uom: str = Field(min_length=1)


class SimulationScenario(BaseModel):
    """A deterministic sequence of business events."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    scenario_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    company: str = Field(min_length=1)

    events: tuple[ConsumptionEvent, ...] = Field(
        min_length=1
    )

    @model_validator(mode="after")
    def validate_event_ids(self):
        event_ids = [
            event.event_id
            for event in self.events
        ]

        if len(event_ids) != len(set(event_ids)):
            raise ValueError(
                "Simulation event IDs must be unique."
            )

        return self


@dataclass(frozen=True)
class ScheduledConsumption:
    """A consumption event with an absolute due time."""

    scenario_id: str
    event_id: str
    company: str
    due_at: datetime
    event_type: str
    item_code: str
    quantity: Decimal
    stock_uom: str


def load_scenario(
    path: str | Path,
) -> SimulationScenario:
    """Load a scenario from a YAML file."""

    path = Path(path)

    with path.open(encoding="utf-8") as file:
        data = yaml.safe_load(file)

    return SimulationScenario.model_validate(data)


def _as_utc(value: datetime) -> datetime:
    """Normalize an aware timestamp to UTC."""

    if (
        value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(
            "Simulation timestamps must include a time zone."
        )

    return value.astimezone(timezone.utc)


def events_due(
    scenario: SimulationScenario,
    *,
    started_at: datetime,
    previous_at: datetime,
    current_at: datetime,
) -> tuple[ScheduledConsumption, ...]:
    """Return events due within the given time interval."""

    started_at = _as_utc(started_at)
    previous_at = _as_utc(previous_at)
    current_at = _as_utc(current_at)

    if current_at < previous_at:
        raise ValueError(
            "Simulation time cannot move backwards."
        )

    result = []

    for event in scenario.events:

        due_at = started_at + timedelta(
            hours=event.after_hours
        )

        if previous_at < due_at <= current_at:

            result.append(
                ScheduledConsumption(
                    scenario_id=scenario.scenario_id,
                    event_id=event.event_id,
                    company=scenario.company,
                    due_at=due_at,
                    event_type=event.event_type,
                    item_code=event.item_code,
                    quantity=event.quantity,
                    stock_uom=event.stock_uom,
                )
            )

    return tuple(
        sorted(
            result,
            key=lambda event: (
                event.due_at,
                event.event_id,
            ),
        )
    )