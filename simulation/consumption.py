"""Prepare simulated material consumption for ERPNext."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from typing import Any

from config import clock
from simulation.shortage import (
    ConsumptionAllocation,
    allocate_consumption,
)


def _get_client(client=None):
    """Return the configured ERPNext client."""

    if client is not None:
        return client

    from Agent.tools import erpnext_client

    return erpnext_client


def _quantity(value: Any) -> Decimal:
    """Validate a finite quantity."""

    if value is None or isinstance(value, bool):
        raise ValueError("Invalid quantity.")

    try:

        quantity = Decimal(str(value))

    except (InvalidOperation, ValueError) as exc:

        raise ValueError(
            "Invalid quantity."
        ) from exc

    if not quantity.is_finite():

        raise ValueError(
            "Quantity must be finite."
        )

    return quantity

def simulation_reference(
    event: dict[str, Any],
) -> str:
    """Return the unique ERPNext reference for a simulation event."""

    return (
        f"simulation:{event['run_id']}:"
        f"{event['event_id']}"
    )


def prepare_consumption(
    event: dict[str, Any],
    *,
    warehouse: str,
    client=None,
    allow_partial: bool = False,
) -> tuple[dict[str, Any] | None, ConsumptionAllocation]:
    """Prepare a material issue and allocate available stock."""
    client = _get_client(client)

    if event.get("event_type") != "material_consumption":

        raise ValueError(
            "Unsupported simulation event type."
        )

    company = event["company"]
    item_code = event["item_code"]
    stock_uom = event["stock_uom"]

    quantity = _quantity(
        event["quantity"]
    )

    if quantity <= 0:

        raise ValueError(
            "Consumption quantity must be positive."
        )

    item = client.get_doc(
        "Item",
        item_code,
    )

    if not item:

        raise LookupError(
            f"Unknown item: {item_code}"
        )

    if item.get("disabled"):

        raise ValueError(
            f"Item {item_code} is disabled."
        )

    if item.get("is_stock_item") != 1:

        raise ValueError(
            f"Item {item_code} is not a stock item."
        )

    if (
        item.get("has_batch_no") != 0
        or item.get("has_serial_no") != 0
    ):

        raise ValueError(
            "Batch or serial number handling "
            "is not supported yet."
        )

    if item.get("stock_uom") != stock_uom:

        raise ValueError(
            f"Stock UOM mismatch for {item_code}."
        )

    warehouse_doc = client.get_doc(
        "Warehouse",
        warehouse,
    )

    if not warehouse_doc:

        raise LookupError(
            f"Unknown warehouse: {warehouse}"
        )

    if warehouse_doc.get("company") != company:

        raise ValueError(
            "Warehouse belongs to another company."
        )

    if warehouse_doc.get("is_group") != 0:

        raise ValueError(
            "Consumption requires a non-group warehouse."
        )

    if warehouse_doc.get("disabled"):

        raise ValueError(
            "Warehouse is disabled."
        )

    bins = client.get_list(
        "Bin",
        [
            ["item_code", "=", item_code],
            ["warehouse", "=", warehouse],
        ],
        [
            "item_code",
            "warehouse",
            "actual_qty",
        ],
        0,
    )

    if len(bins) != 1:

        raise ValueError(
            "Expected exactly one inventory record."
        )

    available_quantity = _quantity(
            bins[0].get("actual_qty")
        )

    allocation = allocate_consumption(
            requested_qty=quantity,
            available_qty=available_quantity,
        )

    if allocation.shortage and not allow_partial:

            raise ValueError(
                f"Insufficient stock for {item_code}: "
                f"{available_quantity} available, "
                f"{quantity} required."
            )

    quantity = allocation.consumed_qty

    due_at = event.get("due_at")

    if (
        not isinstance(due_at, datetime)
        or due_at.tzinfo is None
        or due_at.utcoffset() is None
    ):

        raise ValueError(
            "A timezone-aware event timestamp is required."
        )

        
    business_time = clock.local(due_at)

        # A stockout requires a history record,
        # but no stock movement.
    if quantity == 0:

            return None, allocation

    erp_quantity = float(quantity)

    if (
        not isfinite(erp_quantity)
        or Decimal(str(erp_quantity)) != quantity
    ):

        raise ValueError(
            "Quantity cannot be represented safely."
        )

    reference = simulation_reference(event)

    payload = {
       
        "stock_entry_type": "Material Issue",
        "purpose": "Material Issue",
        "company": company,

        "set_posting_time": 1,

        "posting_date": (
            business_time.date().isoformat()
        ),

        "posting_time": (
            business_time.strftime("%H:%M:%S")
        ),

        "remarks": reference,

        "items": [
            {
                "item_code": item_code,
                "s_warehouse": warehouse,
                "qty": erp_quantity,
                "uom": stock_uom,
                "stock_uom": stock_uom,
                "conversion_factor": 1,
            }
        ],
        
     
    }
    return payload, allocation

def prepare_material_issue(
    event: dict[str, Any],
    *,
    warehouse: str,
    client=None,
 ) -> dict[str, Any]:
    """Prepare a material issue requiring full consumption."""

    payload, _ = prepare_consumption(
        event,
        warehouse=warehouse,
        client=client,
        allow_partial=False,
    )

    if payload is None:

        raise ValueError(
            "Material issue requires positive consumption."
        )

    return payload