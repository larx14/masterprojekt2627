"""Load and validate historical consumption data from ERPNext."""

from datetime import  date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from typing import Sequence

from config import clock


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
    missing_estimates: dict[date, Decimal] | None = None,
    estimated_used: set[date] | None = None,
) -> list[Decimal]:
    """Return complete daily consumption in chronological order."""

    if start_date >= end_exclusive:
        raise ValueError("Invalid consumption history period.")

    if data_source not in ("Simulation", "Actual"):
        raise ValueError("Unsupported consumption data source.")

    if missing_estimates and data_source != "Simulation":
        raise ValueError(
            "Historical estimates are only allowed "
            "for simulation data."
        )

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

            if (
                data_source == "Simulation"
                and missing_estimates is not None
                and day in missing_estimates
            ):

                estimated_quantity = _required_quantity(
                    missing_estimates[day]
                )

                result.append(estimated_quantity)

                if estimated_used is not None:
                    estimated_used.add(day)

                continue

            raise LookupError(
                f"Missing consumption record for "
                f"{item_code} on {day}."
            )

        result.append(daily_quantities[day])

    return result

def adjust_history_for_unmet_demand(
    company: str,
    item_code: str,
    stock_uom: str,
    start_date: date,
    end_exclusive: date,
    daily_usage: Sequence[Decimal],
    *,
    expected_from: date | None = None,
    db_client=None,
    estimated_days: set[date] | None = None,
) -> list[Decimal]:
    """Reconstruct material demand from consumption and shortages."""

    days = (end_exclusive - start_date).days

    if days <= 0 or len(daily_usage) != days:

        raise ValueError(
            "Invalid daily consumption history."
        )

    adjusted = [
        _required_quantity(value)
        for value in daily_usage
    ]
    estimated_days = estimated_days or set()

    for day in estimated_days:

        if (
            expected_from is None
            or not start_date <= day < end_exclusive
            or day >= expected_from
        ):
            raise ValueError(
                "Invalid historical estimate date."
            )

    if db_client is None:

        from config.db_connection import db

        db_client = db

    start_at = datetime.combine(
        start_date,
        time.min,
        tzinfo=clock.TZ,
    ).astimezone(timezone.utc)

    end_at = datetime.combine(
        end_exclusive,
        time.min,
        tzinfo=clock.TZ,
    ).astimezone(timezone.utc)

    rows = db_client.execute(
        """
        SELECT
            e.due_at,
            e.quantity,
            e.stock_uom,
            e.status,
            e.result
        FROM public.simulation_events e
        JOIN public.simulation_runs r
            ON r.id = e.run_id
        WHERE r.company = %s
          AND r.scenario_id = 'DAILY-CONSUMPTION'
          AND e.event_type = 'material_consumption'
          AND e.item_code = %s
          AND e.due_at >= %s
          AND e.due_at < %s
        ORDER BY e.due_at
        """,
        (
            company,
            item_code,
            start_at,
            end_at,
        ),
    )

    seen_days = set()

    for due_at, quantity, uom, status, result in rows:

        if (
            not isinstance(due_at, datetime)
            or due_at.tzinfo is None
            or due_at.utcoffset() is None
        ):

            raise ValueError(
                "Invalid simulation event timestamp."
            )

        day = clock.local(due_at).date()

        if not start_date <= day < end_exclusive:

            raise ValueError(
                "Simulation event outside history period."
            )

        if day in seen_days:

            raise ValueError(
                f"Duplicate daily simulation event for "
                f"{item_code} on {day}."
            )

        seen_days.add(day)
        if day in estimated_days:

            if status != "pending" or result is not None:

                raise ValueError(
                    f"Historical estimate conflicts with "
                    f"simulation event for {item_code} "
                    f"on {day}: {status}."
                )

            if uom != stock_uom:
                raise ValueError(
                    "Historical estimate stock UOM mismatch."
                )

            offset = (day - start_date).days

            event_quantity = _required_quantity(quantity)

            if (
                event_quantity <= 0
                or adjusted[offset] != event_quantity
            ):
                raise ValueError(
                    "Historical estimate differs from "
                    "scheduled simulation demand."
                )

            continue

        if status != "applied":

            raise ValueError(
                f"Simulation event for {item_code} "
                f"on {day} is not applied: {status}."
            )

        if uom != stock_uom:

            raise ValueError(
                f"Simulation stock UOM mismatch for "
                f"{item_code}."
            )

        if not isinstance(result, dict):

            raise ValueError(
                "Missing simulation event result."
            )

        if result.get("history_verified") is not True:

            raise ValueError(
                "Simulation history was not verified."
            )

        allocation = result.get("allocation")

        if not isinstance(allocation, dict):

            raise ValueError(
                "Missing consumption allocation."
            )

        requested = _required_quantity(
            allocation.get("requested_qty")
        )

        consumed = _required_quantity(
            allocation.get("consumed_qty")
        )

        unmet = _required_quantity(
            allocation.get("unmet_qty")
        )

        event_quantity = _required_quantity(quantity)

        if requested <= 0 or requested != event_quantity:

            raise ValueError(
                "Requested quantity differs from "
                "simulation event."
            )

        if consumed + unmet != requested:

            raise ValueError(
                "Inconsistent consumption allocation."
            )

        if consumed > 0:

            if result.get("stock_entry_submitted") is not True:

                raise ValueError(
                    "Material consumption was not submitted."
                )

        elif result.get("stock_entry_skipped") is not True:

            raise ValueError(
                "Missing stockout confirmation."
            )

        offset = (day - start_date).days

        if adjusted[offset] != consumed:

            raise ValueError(
                f"ERPNext consumption differs from "
                f"simulation result for {item_code} "
                f"on {day}."
            )

        adjusted[offset] += unmet

    if expected_from is not None:

        day = max(start_date, expected_from)

        while day < end_exclusive:

            if day not in seen_days:

                raise LookupError(
                    f"Missing daily simulation event "
                    f"for {item_code} on {day}."
                )

            day += timedelta(days=1)

    return adjusted