"""Calculate material consumption and unmet demand."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any


def _quantity(
    value: Any,
    *,
    field: str,
) -> Decimal:
    """Validate a finite, non-negative quantity."""

    if value is None or isinstance(value, bool):
        raise ValueError(f"Invalid {field}.")

    try:

        quantity = Decimal(str(value))

    except (InvalidOperation, ValueError) as exc:

        raise ValueError(
            f"Invalid {field}."
        ) from exc

    if not quantity.is_finite() or quantity < 0:

        raise ValueError(
            f"Invalid {field}."
        )

    return quantity


@dataclass(frozen=True)
class ConsumptionAllocation:
    """Allocation of available stock to material demand."""

    requested_qty: Decimal
    available_qty: Decimal
    consumed_qty: Decimal
    unmet_qty: Decimal

    @property
    def shortage(self) -> bool:
        return self.unmet_qty > 0

    @property
    def stockout(self) -> bool:
        return self.available_qty == 0

    @property
    def remaining_stock(self) -> Decimal:
        return self.available_qty - self.consumed_qty

    @property
    def fulfillment_ratio(self) -> Decimal:
        return self.consumed_qty / self.requested_qty

    def as_result(self) -> dict:
        """Return JSON-compatible allocation data."""

        return {
            "requested_qty": str(self.requested_qty),
            "available_qty": str(self.available_qty),
            "consumed_qty": str(self.consumed_qty),
            "unmet_qty": str(self.unmet_qty),
            "remaining_stock": str(self.remaining_stock),
            "shortage": self.shortage,
            "stockout": self.stockout,
            "fulfillment_ratio": float(
                self.fulfillment_ratio
            ),
        }


def allocate_consumption(
    requested_qty: Any,
    available_qty: Any,
) -> ConsumptionAllocation:
    """Allocate demand without exceeding available stock."""

    requested = _quantity(
        requested_qty,
        field="requested quantity",
    )

    available = _quantity(
        available_qty,
        field="available quantity",
    )

    if requested <= 0:
        raise ValueError(
            "Requested quantity must be positive."
        )

    consumed = min(requested, available)

    unmet = requested - consumed

    return ConsumptionAllocation(
        requested_qty=requested,
        available_qty=available,
        consumed_qty=consumed,
        unmet_qty=unmet,
    )