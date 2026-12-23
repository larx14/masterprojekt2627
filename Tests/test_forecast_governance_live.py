from decimal import Decimal, ROUND_CEILING

from Governance.rule_context import (
    ERPNextSource,
    load_stock_coverage_facts,
)
import pytest
from Governance.rules import rule_max_stock_coverage

pytestmark = pytest.mark.live


def test_live_forecast_stock_coverage():

    company = "Masterprojekt"
    item_code = "RM-001"

    maximum_coverage = Decimal("30")

    source = ERPNextSource()

    consumption = source.daily_consumption(
        company=company,
        item_codes=[item_code],
    )[item_code]

    stock = source.stock_quantities(
        company=company,
        item_codes=[item_code],
    )[item_code]

    maximum_stock = (
        consumption * maximum_coverage
    )

    committed_stock = (
        stock["actual_qty"]
        + stock["ordered_qty"]
    )

    # Construct a hypothetical order that exceeds
    # the maximum permitted stock coverage.
    proposed_quantity = max(
        Decimal("0"),
        maximum_stock - committed_stock,
    )

    proposed_quantity = (
        proposed_quantity.to_integral_value(
            rounding=ROUND_CEILING
        )
        + Decimal("1")
    )

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "company": company,
            "items": [
                {
                    "item_code": item_code,
                    "qty": int(proposed_quantity),
                    "rate": 1,
                    "conversion_factor": 1,
                    "uom": "Kg",
                    "stock_uom": "Kg",
                },
            ],
        },
    }

    cfg = {
        "supply": {
            "max_stock_coverage_days": {
                item_code: 30,
            },
        },
    }

    facts = {}

    load_stock_coverage_facts(
        action=action,
        facts=facts,
        source=source,
        business_cfg=cfg,
    )

    coverage = facts[
        "projected_stock_coverage_days"
    ][item_code]

    hit = rule_max_stock_coverage(
        action,
        "medium",
        facts,
        cfg,
    )

    print(f"\nItem: {item_code}")
    print(f"Daily consumption: {consumption:.2f} kg")
    print(f"Actual stock: {stock['actual_qty']:.2f} kg")
    print(f"Ordered quantity: {stock['ordered_qty']:.2f} kg")
    print(f"Maximum stock: {maximum_stock:.2f} kg")
    print(f"Proposed quantity: {proposed_quantity:.2f} kg")
    print(f"Maximum coverage: {maximum_coverage} days")
    print(f"Projected coverage: {coverage:.2f} days")
    print(f"Governance rule hit: {hit}")

    assert coverage > maximum_coverage

    assert hit == "maximum_stock_coverage_exceeded"