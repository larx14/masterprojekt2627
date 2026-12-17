"""Generate synthetic daily material consumption for forecast scenarios.

This script does not create stock transactions or modify inventory.
"""

import argparse
import hashlib
import random

from datetime import date, timedelta
from decimal import Decimal

from Agent.tools import erpnext_client
from config import clock


DOCTYPE = "Daily Material Consumption"

COMPANY = "Masterprojekt"

HISTORY_DAYS = 180

# Assumed daily consumption in the respective stock UOM.
BASE_CONSUMPTION = {
    "RM-001": Decimal("400"),
    "RM-002": Decimal("100"),
    "RM-004": Decimal("20"),
}


def seasonal_factor(day: date) -> Decimal:
    """Return a seasonal demand multiplier."""

    if day.month == 12:
        return Decimal("1.40")

    if day.month == 11:
        return Decimal("1.20")

    return Decimal("1.00")


def weekday_factor(day: date) -> Decimal:
    """Return a weekday-specific consumption multiplier."""

    if day.weekday() == 5:
        return Decimal("1.15")

    if day.weekday() == 6:
        return Decimal("0.80")

    return Decimal("1.00")


def generate_quantity(
    item_code: str,
    day: date,
    base_consumption: Decimal,
) -> Decimal:
    """Generate reproducible daily consumption."""

    rng = random.Random(
        f"{item_code}:{day.isoformat()}"
    )

    variation = Decimal(
        str(rng.uniform(0.85, 1.15))
    )

    quantity = (
        base_consumption
        * seasonal_factor(day)
        * weekday_factor(day)
        * variation
    )

    return quantity.quantize(Decimal("1"))


def history_key(
    company: str,
    item_code: str,
    day: date,
) -> str:
    """Return a stable unique key for a daily record."""

    value = f"{company}:{item_code}:{day.isoformat()}"

    digest = hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()

    return f"CONS-{digest[:32]}"


def generate_records(
    company: str,
    end_exclusive: date,
    history_days: int,
) -> list[dict]:
    """Build synthetic records using actual ERPNext item units."""

    if history_days <= 0:
        raise ValueError("History days must be positive.")

    if not erpnext_client.get_doc("Company", company):
        raise LookupError(f"Unknown company: {company}")

    start = end_exclusive - timedelta(days=history_days)

    records = []

    for item_code, base in BASE_CONSUMPTION.items():

        item = erpnext_client.get_doc(
            "Item",
            item_code,
        )

        if not item:
            raise LookupError(
                f"Unknown item: {item_code}"
            )

        stock_uom = item.get("stock_uom")

        if not stock_uom:
            raise ValueError(
                f"Missing stock UOM for {item_code}"
            )

        for offset in range(history_days):

            day = start + timedelta(days=offset)

            quantity = generate_quantity(
                item_code,
                day,
                base,
            )

            records.append({
                "history_key": history_key(
                    company,
                    item_code,
                    day,
                ),
                "company": company,
                "item_code": item_code,
                "usage_date": day.isoformat(),
                "consumed_qty": int(quantity),
                "stock_uom": stock_uom,
                "data_source": "Simulation",
            })

    return records


def upload_records(records: list[dict]) -> None:
    """Insert missing records without overwriting existing history."""

    created = 0
    skipped = 0

    for record in records:

        existing = erpnext_client.get_doc(
            DOCTYPE,
            record["history_key"],
        )

        if existing:

            fields = (
                "company",
                "item_code",
                "usage_date",
                "stock_uom",
                "data_source",
            )

            inconsistent = any(
                existing.get(field) != record[field]
                for field in fields
            )

            inconsistent = inconsistent or (
                Decimal(str(existing["consumed_qty"]))
                != Decimal(str(record["consumed_qty"]))
            )

            if inconsistent:
                raise ValueError(
                    "Existing consumption record differs: "
                    f"{record['history_key']}"
                )

            skipped += 1
            continue

        document = erpnext_client.create_doc(
            DOCTYPE,
            record,
        )

        if document.get("name") != record["history_key"]:
            raise ValueError(
                "Unexpected ERPNext document name. "
                "Check the DocType naming configuration."
            )

        created += 1

        if created % 25 == 0:
            print(f"Created {created} records.")

    print(f"Created: {created}")
    print(f"Skipped: {skipped}")


def main() -> None:

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--days",
        type=int,
        default=HISTORY_DAYS,
    )

    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write synthetic records to ERPNext.",
    )

    args = parser.parse_args()

    today = clock.local().date()

    records = generate_records(
        company=COMPANY,
        end_exclusive=today,
        history_days=args.days,
    )

    print(f"Company: {COMPANY}")
    print(f"Start date: {today - timedelta(days=args.days)}")
    print(f"End date: {today - timedelta(days=1)}")
    print(f"Generated records: {len(records)}")

    for item_code in BASE_CONSUMPTION:

        item_records = [
            record
            for record in records
            if record["item_code"] == item_code
        ]

        total = sum(
            record["consumed_qty"]
            for record in item_records
        )

        print(
            f"{item_code}: "
            f"{len(item_records)} days, "
            f"average consumption: "
            f"{total / len(item_records):.2f} "
            f"{item_records[0]['stock_uom']}/day"
        )

    if not args.apply:
        print("Dry run: no records written to ERPNext.")
        return

    upload_records(records)


if __name__ == "__main__":
    main()