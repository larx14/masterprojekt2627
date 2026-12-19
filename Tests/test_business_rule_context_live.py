import os
from decimal import Decimal

import pytest

from Governance.rule_context import (
    ERPNextSource,
    _today,
    _month_bounds,
    _revenue_period,
)


# Live tests must be explicitly enabled.
pytestmark = pytest.mark.skipif(
    os.getenv("RUN_ERPNEXT_LIVE_TESTS") != "1",
    reason="ERPNext live tests are disabled.",
)


# --------------------------------------------------
# Fixtures
# --------------------------------------------------

@pytest.fixture
def source():
    """Use the actual ERPNext data source."""

    return ERPNextSource()


@pytest.fixture
def company():
    """Return the configured ERPNext company."""

    value = os.getenv("ERP_TEST_COMPANY")

    assert value, "ERP_TEST_COMPANY must be configured."

    return value


# --------------------------------------------------
# Procurement budget
# --------------------------------------------------

def test_live_monthly_procurement_commitments(
    source,
    company,
):
    month_start, month_end = _month_bounds(_today())

    result = source.monthly_procurement_commitments(
        company=company,
        month_start=month_start,
        month_end=month_end,
    )

    print(f"\nCompany: {company}")
    print(f"Period: {month_start} to {month_end} (exclusive)")
    print(f"Monthly procurement commitments: {result} EUR")

    assert isinstance(result, Decimal)
    assert result.is_finite()
    assert result >= 0


# --------------------------------------------------
# Sales revenue
# --------------------------------------------------

def test_live_sales_revenue(source, company):

    period_start, period_end = _revenue_period(
        today=_today(),
        months=3,
    )

    result = source.sales_revenue(
        company=company,
        period_start=period_start,
        period_end=period_end,
    )

    average_revenue = result / Decimal("3")

    print(f"\nCompany: {company}")
    print(f"Period: {period_start} to {period_end} (exclusive)")
    print(f"Total sales revenue: {result} EUR")
    print(f"Average monthly revenue: {average_revenue:.2f} EUR")

    assert isinstance(result, Decimal)
    assert result.is_finite()


# --------------------------------------------------
# Liquid funds
# --------------------------------------------------

def test_live_liquid_funds(source, company):

    today = _today().isoformat()

    result = source.liquid_funds(
        company=company,
        as_of=today,
    )

    print(f"\nCompany: {company}")
    print(f"Date: {today}")
    print(f"Available liquid funds: {result} EUR")

    assert isinstance(result, Decimal)
    assert result.is_finite()


def test_live_open_purchase_liabilities(
    source,
    company,
):
    result = source.open_purchase_liabilities(
        company=company,
        as_of=_today().isoformat(),
    )

    assert isinstance(result, dict)

    for invoice, amount in result.items():
        assert isinstance(invoice, str)
        assert isinstance(amount, Decimal)
        assert amount.is_finite()
        assert amount >= 0

    total = sum(result.values(), Decimal("0"))

    print(f"\nOpen purchase invoices: {len(result)}")
    print(f"Total outstanding liabilities: {total} EUR")


def test_live_unbilled_purchase_commitments(
    source,
    company,
):
    result = source.unbilled_purchase_commitments(
        company=company,
        as_of=_today().isoformat(),
    )

    assert isinstance(result, dict)

    for order, amount in result.items():
        assert isinstance(order, str)
        assert isinstance(amount, Decimal)
        assert amount.is_finite()
        assert amount >= 0

    total = sum(result.values(), Decimal("0"))

    print(f"\nUnbilled purchase orders: {len(result)}")
    print(f"Unbilled purchase commitments: {total} EUR")

def test_live_open_sales_orders(
    source,
    company,
):
    result = source.open_sales_orders(
        company=company,
    )

    assert isinstance(result, list)

    print(f"\nOpen sales orders: {len(result)}")

    for order in result:
        assert isinstance(order, dict)
        assert order.get("name")
        assert isinstance(order.get("items"), list)
        assert order["items"]

        print(
            f"Order: {order['name']}, "
            f"Delivery date: {order.get('delivery_date')}, "
            f"Items: {len(order['items'])}"
        )


@pytest.fixture
def raw_material_codes():
    """Return configured raw material item codes."""

    value = os.getenv("ERP_TEST_RAW_MATERIALS", "")

    codes = [
        code.strip()
        for code in value.split(",")
        if code.strip()
    ]

    assert codes, "ERP_TEST_RAW_MATERIALS must be configured."

    return codes


@pytest.fixture
def finished_item_codes():
    """Return configured finished goods item codes."""

    value = os.getenv("ERP_TEST_FINISHED_ITEMS", "")

    codes = [
        code.strip()
        for code in value.split(",")
        if code.strip()
    ]

    assert codes, "ERP_TEST_FINISHED_ITEMS must be configured."

    return codes


def test_live_item_weights(
    source,
    finished_item_codes,
):
    result = source.item_weights(
        item_codes=finished_item_codes,
    )

    assert isinstance(result, dict)

    for code in finished_item_codes:
        assert code in result

        weight = result[code]

        assert isinstance(weight, Decimal)
        assert weight.is_finite()
        assert weight > 0

        print(f"\nItem: {code}")
        print(f"Weight per stock unit: {weight} kg")


def test_live_packaging_units(
    source,
    raw_material_codes,
):
    result = source.packaging_units(
        item_codes=raw_material_codes,
    )

    assert isinstance(result, dict)

    for code in raw_material_codes:
        assert code in result

        packaging_unit = result[code]

        assert isinstance(packaging_unit, Decimal)
        assert packaging_unit.is_finite()
        assert packaging_unit > 0

        print(f"\nItem: {code}")
        print(
            f"Packaging size in stock units: {packaging_unit}"
        )


def test_live_stock_quantities(
    source,
    company,
    raw_material_codes,
):
    result = source.stock_quantities(
        company=company,
        item_codes=raw_material_codes,
    )

    assert isinstance(result, dict)

    for code in raw_material_codes:
        assert code in result

        stock = result[code]

        assert "actual_qty" in stock
        assert "ordered_qty" in stock

        actual_qty = stock["actual_qty"]
        ordered_qty = stock["ordered_qty"]

        assert isinstance(actual_qty, Decimal)
        assert isinstance(ordered_qty, Decimal)

        assert actual_qty.is_finite()
        assert ordered_qty.is_finite()
        assert ordered_qty >= 0

        print(f"\nItem: {code}")
        print(f"Actual stock quantity: {actual_qty}")
        print(f"Ordered quantity: {ordered_qty}")


