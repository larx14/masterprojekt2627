"""Load and validate historical consumption data from ERPNext."""

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any


CONSUMPTION_DOCTYPE = "Daily Material Consumption"


def _get_client(client=None):

    if client is not None:
        return client

    from Agent.tools import erpnext_client

    return erpnext_client


def _required_quantity(value: Any) -> Decimal:
    """Return a finite, non-negative consumption quantity."""

    if value is None or isinstance(value, bool):
        raise ValueError("Missing or invalid consumption quantity.")

    try:
        quantity = Decimal(str(value))

    except (InvalidOperation, ValueError) as exc:
        raise ValueError(
            "Invalid consumption quantity."
        ) from exc

    if not quantity.is_finite() or quantity < 0:
        raise ValueError(
            "Consumption quantity must be finite and non-negative."
        )

    return quantity


def load_daily_consumption(
    company: str,
    item_code: str,
    start_date: date,
    end_exclusive: date,
    *,
    data_source: str,
    client=None,
) -> list[Decimal]:
    """Return complete daily consumption in chronological order."""

    if start_date >= end_exclusive:
        raise ValueError("Invalid consumption history period.")

    if data_source not in ("Simulation", "Actual"):
        raise ValueError("Unsupported consumption data source.")

    client = _get_client(client)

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

    filters = [
        ["company", "=", company],
        ["item_code", "=", item_code],
        ["usage_date", ">=", start_date.isoformat()],
        ["usage_date", "<", end_exclusive.isoformat()],
        ["data_source", "=", data_source],
    ]

    fields = [
        "name",
        "usage_date",
        "consumed_qty",
        "stock_uom",
    ]

    rows = client.get_list(
        CONSUMPTION_DOCTYPE,
        filters,
        fields,
        0,
    )

    expected_count = client.get_count(
        CONSUMPTION_DOCTYPE,
        filters,
    )

    if len(rows) != expected_count:
        raise ValueError(
            "Incomplete ERPNext consumption response."
        )

    daily_quantities = {}

    for row in rows:

        usage_date = date.fromisoformat(
            row["usage_date"]
        )

        if not start_date <= usage_date < end_exclusive:
            raise ValueError(
                f"Consumption date outside requested period: "
                f"{usage_date}"
            )

        if usage_date in daily_quantities:
            raise ValueError(
                f"Duplicate consumption record for "
                f"{item_code} on {usage_date}."
            )

        if row.get("stock_uom") != stock_uom:
            raise ValueError(
                f"Inconsistent stock UOM for {item_code}."
            )

        daily_quantities[usage_date] = _required_quantity(
            row.get("consumed_qty")
        )

    result = []

    for offset in range(
        (end_exclusive - start_date).days
    ):

        day = start_date + timedelta(days=offset)

        if day not in daily_quantities:
            raise LookupError(
                f"Missing consumption record for "
                f"{item_code} on {day}."
            )

        result.append(daily_quantities[day])

    return result

