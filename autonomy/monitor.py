"""Detect deviations from material availability goals."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Literal, Sequence

from config import clock

from autonomy.forecast_repository import (
    load_weekly_forecasts,
    week_start_for,
)


@dataclass(frozen=True)
class StockFinding:
    """An inventory situation requiring investigation."""

    company: str
    item_code: str
    stock_uom: str

    goal_key: str

    kind: Literal[
        "replenishment_required",
        "delivery_review_required",
    ]

    actual_qty: Decimal
    ordered_qty: Decimal
    inventory_position: Decimal

    per_day: Decimal
    safety_stock: Decimal
    reorder_point: Decimal

    reason: str

    lead_time_days: int | None = None
    forecast_week_start: str | None = None


@dataclass(frozen=True)
class MonitorResult:

    checked_at: datetime
    findings: tuple[StockFinding, ...]
    errors: dict[str, str]

    @property
    def successful(self) -> bool:

        return not self.errors


def _quantity(
    value,
    *,
    allow_negative: bool = False,
) -> Decimal:
    """Validate an inventory or forecast quantity."""

    if value is None or isinstance(value, bool):
        raise ValueError("Missing or invalid quantity.")

    try:
        quantity = Decimal(str(value))

    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Invalid quantity.") from exc

    if not quantity.is_finite():
        raise ValueError("Non-finite quantity.")

    if quantity < 0 and not allow_negative:
        raise ValueError("Negative quantity is not allowed.")

    return quantity

def evaluate_stock(
    company: str,
    item_code: str,
    stock_uom: str,
    stock: dict,
    forecast: dict,
) -> StockFinding | None:
    """Identify whether the inventory situation requires attention."""

    actual_qty = _quantity(
        stock.get("actual_qty"),
        allow_negative=True,
    )

    ordered_qty = _quantity(
        stock.get("ordered_qty")
    )

    per_day = _quantity(
        forecast.get("per_day")
    )

    safety_stock = _quantity(
        forecast.get("safety_stock")
    )

    reorder_point = _quantity(
        forecast.get("reorder_point")
    )

    if per_day <= 0 or reorder_point <= 0:
        raise ValueError("Invalid forecast values.")

    if reorder_point < safety_stock:
        raise ValueError(
            "Reorder point is below safety stock."
        )

    inventory_position = actual_qty + ordered_qty

    if inventory_position <= reorder_point:

        kind = "replenishment_required"

        reason = (
            f"Inventory position of {inventory_position} "
            f"{stock_uom} is at or below the reorder point "
            f"of {reorder_point} {stock_uom}. "
            "Investigate the replenishment requirement."
        )

    elif actual_qty <= safety_stock and ordered_qty > 0:

        kind = "delivery_review_required"

        reason = (
            f"Actual inventory of {actual_qty} "
            f"{stock_uom} is at or below safety stock "
            f"of {safety_stock} {stock_uom}. "
            f"Outstanding orders contain {ordered_qty} "
            f"{stock_uom}. "
            "Investigate whether existing deliveries "
            "will arrive in time."
        )

    else:

        return None

    return StockFinding(
        company=company,
        item_code=item_code,
        stock_uom=stock_uom,
        goal_key=f"stock:{company}:{item_code}",
        kind=kind,
        actual_qty=actual_qty,
        ordered_qty=ordered_qty,
        inventory_position=inventory_position,
        per_day=per_day,
        safety_stock=safety_stock,
        reorder_point=reorder_point,
        reason=reason,
        lead_time_days=forecast.get("lead_time_days"),
        forecast_week_start=(
            str(forecast["week_start"])
            if forecast.get("week_start") is not None
            else None
        ),
    )

def validate_forecast(
    forecast: dict,
    stock_uom: str,
    checked_at: datetime,
) -> None:
    """Reject outdated, future or incompatible forecasts."""

    today = clock.local(checked_at).date()

    week_start = week_start_for(today)

    if forecast.get("week_start") != week_start:

        raise ValueError("Outdated forecast.")

    calculated_at = forecast.get("calculated_at")

    if (
        not isinstance(calculated_at, datetime)
        or calculated_at.tzinfo is None
        or calculated_at.utcoffset() is None
    ):

        raise ValueError("Invalid forecast timestamp.")

    if calculated_at > checked_at:

        raise ValueError("Future forecast.")

    if clock.local(calculated_at).date() < week_start:

        raise ValueError("Outdated forecast timestamp.")

    if not stock_uom or forecast.get("stock_uom") != stock_uom:

        raise ValueError("Forecast stock UOM mismatch.")

def scan_inventory(
    company: str,
    item_codes: Sequence[str],
    *,
    source=None,
    forecast_loader=None,
) -> MonitorResult:
    """Read current inventory and detect material availability issues."""

    if source is None:

        from Governance.rule_context import ERPNextSource

        source = ERPNextSource()

    if forecast_loader is None:

        forecast_loader = load_weekly_forecasts

    checked_at = clock.now()

    today = clock.local(checked_at).date()

    codes = sorted(set(item_codes))

    findings = []
    errors = {}

    if not codes:

        return MonitorResult(
            checked_at=checked_at,
            findings=(),
            errors={},
        )

    try:

        stock_data = source.stock_quantities(
            company=company,
            item_codes=codes,
        )

    except Exception as exc:

        return MonitorResult(
            checked_at=checked_at,
            findings=(),
            errors={
                code: f"{type(exc).__name__}: {exc}"
                for code in codes
            },
        )

    for item_code in codes:

        try:

            forecasts = forecast_loader(
                company=company,
                item_codes=[item_code],
                as_of=today,
            )

            forecast = forecasts.get(item_code)

            if not forecast:

                raise LookupError(
                    f"Missing forecast for {item_code}."
                )

            if item_code not in stock_data:

                raise LookupError(
                    f"Missing inventory data for {item_code}."
                )

            item = source.get_doc(
                "Item",
                item_code,
            )

            if not item:

                raise LookupError(
                    f"Unknown item: {item_code}."
                )

            stock_uom = item.get("stock_uom")

            validate_forecast(
                forecast=forecast,
                stock_uom=stock_uom,
                checked_at=checked_at,
            )

            finding = evaluate_stock(
                company=company,
                item_code=item_code,
                stock_uom=stock_uom,
                stock=stock_data[item_code],
                forecast=forecast,
            )

            if finding is not None:

                findings.append(finding)

        except Exception as exc:

            errors[item_code] = (
                f"{type(exc).__name__}: {exc}"
            )

    return MonitorResult(
        checked_at=checked_at,
        findings=tuple(findings),
        errors=errors,
    )

