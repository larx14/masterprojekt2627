"""Resolve procurement lead times for material forecasts."""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from collections import defaultdict


@dataclass(frozen=True)
class LeadTimeResult:

    days: int
    source: str
    sample_count: int
    reason: str


def _get_client(client=None):

    if client is not None:
        return client

    from Agent.tools import erpnext_client

    return erpnext_client


def configured_lead_time(item: dict) -> int | None:
    """Return a positive configured item lead time."""

    value = item.get("lead_time_days")

    if value is None or value == "":
        return None

    if isinstance(value, bool):
        raise ValueError("Invalid configured lead time.")

    days = Decimal(str(value))

    if (
        not days.is_finite()
        or days < 0
        or days != days.to_integral_value()
    ):
        raise ValueError("Invalid configured lead time.")

    if days == 0:
        return None

    return int(days)

def load_purchase_receipts(
    company: str,
    start_date: date,
    end_exclusive: date,
    *,
    client,
) -> list[dict]:
    """Load submitted purchase receipts within the history period."""

    filters = [
        ["company", "=", company],
        ["docstatus", "=", 1],
        ["is_return", "=", 0],
        ["posting_date", ">=", start_date.isoformat()],
        ["posting_date", "<", end_exclusive.isoformat()],
    ]

    rows = client.get_list(
        "Purchase Receipt",
        filters,
        ["name"],
        0,
    )

    count = client.get_count(
        "Purchase Receipt",
        filters,
    )

    if len(rows) != count:
        raise ValueError(
            "Incomplete purchase receipt response."
        )

    documents = []

    for row in rows:

        document = client.get_doc(
            "Purchase Receipt",
            row["name"],
        )

        if document is None:
            raise LookupError(
                f"Missing purchase receipt: {row['name']}"
            )

        if (
            document.get("docstatus") != 1
            or document.get("company") != company
            or document.get("is_return")
        ):
            raise ValueError(
                f"Invalid purchase receipt: {row['name']}"
            )

        documents.append(document)

    return documents

def historical_lead_times(
    receipts: list[dict],
    orders: dict[str, dict],
    item_code: str,
    stock_uom: str,
    end_exclusive: date,
) -> list[int]:
    """Measure time until the full ordered item quantity arrived."""

    deliveries = defaultdict(list)

    for receipt in receipts:

        receipt_date = date.fromisoformat(
            receipt["posting_date"]
        )

        if receipt_date >= end_exclusive:
            continue

        for item in receipt.get("items") or []:

            if item.get("item_code") != item_code:
                continue

            order_name = item.get("purchase_order")
            order_item = item.get("purchase_order_item")

            if not order_name or not order_item:
                continue

            if item.get("stock_uom") != stock_uom:
                raise ValueError(
                    "Inconsistent receipt stock UOM."
                )

            quantity = Decimal(str(item["stock_qty"]))

            if not quantity.is_finite() or quantity < 0:
                raise ValueError(
                    "Invalid received stock quantity."
                )

            deliveries[(order_name, order_item)].append(
                (receipt_date, quantity)
            )

    samples = []

    for order_name, order in orders.items():

        if order.get("docstatus") != 1:
            continue

        order_date = date.fromisoformat(
            order["transaction_date"]
        )

        order_items = [
            item
            for item in order.get("items") or []
            if item.get("item_code") == item_code
        ]

        if not order_items:
            continue

        completion_dates = []

        for item in order_items:

            if item.get("stock_uom") != stock_uom:
                raise ValueError(
                    "Inconsistent purchase order stock UOM."
                )

            ordered_quantity = Decimal(
                str(item["stock_qty"])
            )

            if (
                not ordered_quantity.is_finite()
                or ordered_quantity <= 0
            ):
                raise ValueError(
                    "Invalid ordered stock quantity."
                )

            receipts_for_item = deliveries.get(
                (order_name, item["name"]),
                [],
            )

            received_quantity = Decimal("0")

            for receipt_date, quantity in sorted(
                receipts_for_item
            ):

                if receipt_date < order_date:
                    raise ValueError(
                        "Receipt date precedes order date."
                    )

                received_quantity += quantity

                if received_quantity >= ordered_quantity:

                    completion_dates.append(receipt_date)
                    break

        if len(completion_dates) != len(order_items):
            continue

        completed_at = max(completion_dates)

        days = (completed_at - order_date).days

        samples.append(days)

    return samples

def resolve_lead_time(
    company: str,
    item_code: str,
    as_of: date,
    *,
    history_days: int = 180,
    minimum_samples: int = 3,
    buffer_days: int = 1,
    client=None,
) -> LeadTimeResult:
    """Resolve lead time from item master data or delivery history."""

    if history_days <= 0:
        raise ValueError("History days must be positive.")

    if minimum_samples <= 0:
        raise ValueError("Minimum samples must be positive.")

    if buffer_days < 0:
        raise ValueError("Buffer days cannot be negative.")

    client = _get_client(client)

    item = client.get_doc(
        "Item",
        item_code,
    )

    if not item:
        raise LookupError(f"Unknown item: {item_code}")

    fixed_days = configured_lead_time(item)

    if fixed_days is not None:

        return LeadTimeResult(
            days=fixed_days,
            source="item_master",
            sample_count=0,
            reason=(
                f"Configured item lead time: "
                f"{fixed_days} calendar days."
            ),
        )

    stock_uom = item.get("stock_uom")

    if not stock_uom:
        raise ValueError(
            f"Missing stock UOM for {item_code}."
        )

    receipts = load_purchase_receipts(
        company=company,
        start_date=as_of - timedelta(days=history_days),
        end_exclusive=as_of,
        client=client,
    )

    order_names = {
        row["purchase_order"]
        for receipt in receipts
        for row in receipt.get("items") or []
        if row.get("item_code") == item_code
        and row.get("purchase_order")
    }

    orders = {}

    for order_name in sorted(order_names):

        order = client.get_doc(
            "Purchase Order",
            order_name,
        )

        if not order:
            raise LookupError(
                f"Missing purchase order: {order_name}"
            )

        if order.get("company") != company:
            raise ValueError(
                "Purchase order belongs to another company."
            )

        orders[order_name] = order

    samples = historical_lead_times(
        receipts=receipts,
        orders=orders,
        item_code=item_code,
        stock_uom=stock_uom,
        end_exclusive=as_of,
    )

    if len(samples) < minimum_samples:
        raise LookupError(
            f"Insufficient delivery history for {item_code}: "
            f"{len(samples)} of {minimum_samples} "
            f"required samples."
        )

    days = max(
        1,
        max(samples) + buffer_days,
    )

    return LeadTimeResult(
        days=days,
        source="delivery_history",
        sample_count=len(samples),
        reason=(
            f"Based on {len(samples)} completed orders. "
            f"Maximum observed lead time: {max(samples)} days. "
            f"Safety buffer: {buffer_days} days."
        ),
    )

