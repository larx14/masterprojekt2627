from datetime import date
from decimal import Decimal

import pytest

from Governance.rule_context import (
    StaticSource,
    _month_bounds,
    _revenue_period,
    load_business_facts,
    calculate_average_monthly_revenue,
    calculate_projected_liquidity,
    purchase_order_commitment,
    payment_liquidity_effect,
    load_procurement_budget_facts,
    load_liquidity_facts,
    sales_order_delivery_weights,
    calculate_projected_delivery_weights,
    load_delivery_capacity_facts,
    item_packaging_unit,
    load_packaging_facts,
    purchase_order_stock_quantities,
    calculate_projected_stock_coverage,
    load_stock_coverage_facts,
    rule_subject, 
   
    
)

from Governance.rules import (
    rule_liquidity_reserve,
    has_blocking_rule_hit,
    _flat,
    rule_daily_delivery_capacity,
    rule_packaging_unit,
    rule_max_stock_coverage,
    check_business_rules, 

)

@pytest.fixture
def source():

    return StaticSource(
        procurement_commitments=[
            {
                "name": "PO-001",
                "company": "Test Company",
                "transaction_date": "2026-12-01",
                "docstatus": 1,
                "base_grand_total": 2000,
            },
            {
                "name": "PO-002",
                "company": "Test Company",
                "transaction_date": "2026-12-10",
                "docstatus": 1,
                "base_grand_total": 2500,
            },
            {
                "name": "PO-003",
                "company": "Test Company",
                "transaction_date": "2026-12-11",
                "docstatus": 0,
                "base_grand_total": 500,
            },
            {
                "name": "PO-004",
                "company": "Test Company",
                "transaction_date": "2026-12-12",
                "docstatus": 2,
                "base_grand_total": 1000,
            },
            {
                "name": "PO-005",
                "company": "Test Company",
                "transaction_date": "2026-11-30",
                "docstatus": 1,
                "base_grand_total": 3000,
            },
            {
                "name": "PO-006",
                "company": "Other Company",
                "transaction_date": "2026-12-12",
                "docstatus": 1,
                "base_grand_total": 9000,
            },
        ]
    )

def test_month_bounds():

    assert _month_bounds(date(2026, 11, 15)) == (
        "2026-11-01",
        "2026-12-01",
    )

def test_month_bounds_year_transition():

    assert _month_bounds(date(2026, 12, 15)) == (
        "2026-12-01",
        "2027-01-01",
    )

def test_monthly_procurement_commitments(source):

    result = source.monthly_procurement_commitments(
        company="Test Company",
        month_start="2026-12-01",
        month_end="2027-01-01",
    )

    assert result == Decimal("4500")

def test_existing_order_is_not_counted_twice(source):

    result = source.monthly_procurement_commitments(
        company="Test Company",
        month_start="2026-12-01",
        month_end="2027-01-01",
        exclude_order="PO-002",
    )

    assert result == Decimal("2000")

def test_no_purchase_orders():

    source = StaticSource(
        procurement_commitments=[]
    )

    result = source.monthly_procurement_commitments(
        company="Test Company",
        month_start="2026-12-01",
        month_end="2027-01-01",
    )

    assert result == Decimal("0")

def test_missing_procurement_data():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.monthly_procurement_commitments(
            company="Test Company",
            month_start="2026-12-01",
            month_end="2027-01-01",
        )

def test_procurement_budget_facts_are_loaded(
    source,
    monkeypatch,
 ):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
            },
        },
    }

    facts = {}

    load_procurement_budget_facts(
        action=action,
        facts=facts,
        source=source,
        business_cfg={},
    )

    assert facts["monthly_committed_amount"] == (
        Decimal("4500")
    )

def test_sales_order_does_not_load_procurement_data(
    delivery_source,
    delivery_config,
    proposed_sales_order,
):
    facts = {}

    load_business_facts(
        action=proposed_sales_order,
        facts=facts,
        source=delivery_source,
        business_cfg=delivery_config,
        risk="draft",
    )

    assert facts[
        "projected_outbound_delivery_weights_kg"
    ] == {
        "2026-12-18": Decimal("1050")
    }

    assert "monthly_committed_amount" not in facts

    assert "monthly_procurement_commitments" not in (
        delivery_source.calls
    )

    assert "liquid_funds" not in delivery_source.calls
    assert "daily_consumption" not in delivery_source.calls

# --------------------------------------------------
# Revenue reference period
# --------------------------------------------------

def test_revenue_period():

    assert _revenue_period(
        date(2026, 12, 15), 3
    ) == (
        "2026-09-01",
        "2026-12-01",
    )

def test_revenue_period_year_transition():

    assert _revenue_period(
        date(2026, 2, 15), 3
    ) == (
        "2025-11-01",
        "2026-02-01",
    )

def test_invalid_revenue_reference_period():

    with pytest.raises(ValueError):
        _revenue_period(
            date(2026, 12, 15), 0
        )

# --------------------------------------------------
# Sales revenue
# --------------------------------------------------

@pytest.fixture
def revenue_source():

    return StaticSource(
        sales_invoices=[
            {
                "company": "Test Company",
                "posting_date": "2026-09-15",
                "docstatus": 1,
                "base_net_total": 80000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-10-15",
                "docstatus": 1,
                "base_net_total": 90000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-11-15",
                "docstatus": 1,
                "base_net_total": 100000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-11-20",
                "docstatus": 0,
                "base_net_total": 5000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-11-22",
                "docstatus": 2,
                "base_net_total": 10000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-12-01",
                "docstatus": 1,
                "base_net_total": 20000,
            },
            {
                "company": "Other Company",
                "posting_date": "2026-11-15",
                "docstatus": 1,
                "base_net_total": 50000,
            },
        ]
    )

def test_sales_revenue(revenue_source):

    result = revenue_source.sales_revenue(
        company="Test Company",
        period_start="2026-09-01",
        period_end="2026-12-01",
    )

    assert result == Decimal("270000")

def test_average_monthly_revenue(revenue_source):

    result = calculate_average_monthly_revenue(
        source=revenue_source,
        company="Test Company",
        today=date(2026, 12, 15),
        reference_months=3,
    )

    assert result == Decimal("90000")

def test_sales_returns_reduce_revenue():

    source = StaticSource(
        sales_invoices=[
            {
                "company": "Test Company",
                "posting_date": "2026-11-10",
                "docstatus": 1,
                "base_net_total": 100000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-11-20",
                "docstatus": 1,
                "base_net_total": -10000,
            },
        ]
    )

    result = calculate_average_monthly_revenue(
        source=source,
        company="Test Company",
        today=date(2026, 12, 15),
        reference_months=3,
    )

    assert result == Decimal("30000")

def test_no_sales_invoices():

    source = StaticSource(
        sales_invoices=[]
    )

    result = calculate_average_monthly_revenue(
        source=source,
        company="Test Company",
        today=date(2026, 12, 15),
        reference_months=3,
    )

    assert result == Decimal("0")

def test_missing_sales_data():

    source = StaticSource()

    with pytest.raises(LookupError):
        calculate_average_monthly_revenue(
            source=source,
            company="Test Company",
            today=date(2026, 12, 15),
            reference_months=3,
        )

# --------------------------------------------------
# Liquid funds
# --------------------------------------------------

def test_liquid_funds():

    source = StaticSource(
        liquid_balances={
            "Test Company": 50000,
        }
    )

    result = source.liquid_funds(
        company="Test Company",
        as_of="2026-12-15",
    )

    assert result == Decimal("50000")

def test_negative_liquid_funds():

    source = StaticSource(
        liquid_balances={
            "Test Company": -5000,
        }
    )

    result = source.liquid_funds(
        company="Test Company",
        as_of="2026-12-15",
    )

    assert result == Decimal("-5000")

def test_missing_liquid_funds():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.liquid_funds(
            company="Test Company",
            as_of="2026-12-15",
        )


@pytest.fixture
def liquidity_source():

    return StaticSource(
        liquid_balances={
            "Test Company": 50000,
        },
        purchase_liabilities={
            "Test Company": {
                "PI-001": 5000,
                "PI-002": 10000,
            }
        },
        unbilled_commitments={
            "Test Company": {
                "PO-001": 4000,
                "PO-002": 6000,
            }
        },
    )

def test_open_purchase_liabilities(liquidity_source):

    liabilities = (
        liquidity_source.open_purchase_liabilities(
            company="Test Company",
            as_of="2026-12-15",
        )
    )

    assert sum(liabilities.values()) == Decimal("15000")


def test_unbilled_purchase_commitments(liquidity_source):

    commitments = (
        liquidity_source.unbilled_purchase_commitments(
            company="Test Company",
            as_of="2026-12-15",
        )
    )

    assert sum(commitments.values()) == Decimal("10000")


def test_missing_purchase_liabilities():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.open_purchase_liabilities(
            company="Test Company",
            as_of="2026-12-15",
        )


def test_missing_unbilled_commitments():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.unbilled_purchase_commitments(
            company="Test Company",
            as_of="2026-12-15",
        )


def test_projected_liquidity_without_new_action():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("50000"),
        liabilities={
            "PI-001": Decimal("15000"),
        },
        commitments={
            "PO-001": Decimal("10000"),
        },
    )

    assert result == Decimal("25000")


def test_projected_liquidity_after_purchase_order():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("50000"),
        liabilities={
            "PI-001": Decimal("15000"),
        },
        commitments={
            "PO-001": Decimal("10000"),
        },
        additional_commitment=Decimal("8000"),
    )

    assert result == Decimal("17000")


def test_projected_liquidity_after_invoice_payment():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("50000"),
        liabilities={
            "PI-001": Decimal("15000"),
        },
        commitments={
            "PO-001": Decimal("10000"),
        },
        outgoing_payment=Decimal("5000"),
        settled_liabilities=Decimal("5000"),
    )

    assert result == Decimal("25000")


def test_projected_liquidity_after_unallocated_payment():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("50000"),
        liabilities={
            "PI-001": Decimal("15000"),
        },
        commitments={
            "PO-001": Decimal("10000"),
        },
        outgoing_payment=Decimal("5000"),
    )

    assert result == Decimal("20000")


def test_projected_liquidity_can_be_negative():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("20000"),
        liabilities={
            "PI-001": Decimal("15000"),
        },
        commitments={
            "PO-001": Decimal("10000"),
        },
    )

    assert result == Decimal("-5000")


def test_projected_liquidity_without_commitments():

    result = calculate_projected_liquidity(
        liquid_funds=Decimal("50000"),
        liabilities={},
        commitments={},
    )

    assert result == Decimal("50000")


def test_invalid_settled_liabilities():

    with pytest.raises(ValueError):

        calculate_projected_liquidity(
            liquid_funds=Decimal("50000"),
            liabilities={
                "PI-001": Decimal("5000"),
            },
            commitments={},
            outgoing_payment=Decimal("10000"),
            settled_liabilities=Decimal("10000"),
        )


def test_settled_liabilities_cannot_exceed_payment():

    with pytest.raises(ValueError):

        calculate_projected_liquidity(
            liquid_funds=Decimal("50000"),
            liabilities={
                "PI-001": Decimal("15000"),
            },
            commitments={},
            outgoing_payment=Decimal("5000"),
            settled_liabilities=Decimal("10000"),
        )

@pytest.fixture
def financial_source():

    return StaticSource(
        sales_invoices=[
            {
                "company": "Test Company",
                "posting_date": "2026-09-15",
                "docstatus": 1,
                "base_net_total": 90000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-10-15",
                "docstatus": 1,
                "base_net_total": 90000,
            },
            {
                "company": "Test Company",
                "posting_date": "2026-11-15",
                "docstatus": 1,
                "base_net_total": 90000,
            },
        ],
        liquid_balances={
            "Test Company": 50000,
        },
        purchase_liabilities={
            "Test Company": {
                "PI-001": 15000,
            },
        },
        unbilled_commitments={
            "Test Company": {
                "PO-001": 10000,
            },
        },
    )


@pytest.fixture
def financial_config():

    return {
        "finance": {
            "minimum_liquidity_ratio": 0.1,
            "revenue_reference_months": 3,
        }
    }


@pytest.fixture
def outgoing_payment_action():

    return {
        "tool": "erp_submit",
        "args": {
            "doctype": "Payment Entry",
            "name": "PE-001",
            "data": {
                "company": "Test Company",
                "payment_type": "Pay",
                "paid_amount": 5000,
                "paid_from_account_currency": "EUR",
                "paid_to_account_currency": "EUR",
                "references": [
                    {
                        "reference_doctype": "Purchase Invoice",
                        "reference_name": "PI-001",
                        "allocated_amount": 5000,
                    }
                ],
            },
        },
    }

def test_purchase_order_commitment():

    action = {
        "args": {
            "doctype": "Purchase Order",
            "currency": "EUR",
            "base_grand_total": 8000,
        }
    }

    result = purchase_order_commitment(action, {})

    assert result == Decimal("8000")


def test_purchase_order_missing_total():

    action = {
        "args": {
            "doctype": "Purchase Order",
            "currency": "EUR",
        }
    }

    with pytest.raises(ValueError):
        purchase_order_commitment(action, {})


def test_existing_purchase_commitment_requires_validation():

    action = {
        "args": {
            "doctype": "Purchase Order",
            "name": "PO-001",
            "currency": "EUR",
            "base_grand_total": 8000,
        }
    }

    commitments = {
        "PO-001": Decimal("5000"),
    }

    with pytest.raises(ValueError):
        purchase_order_commitment(
            action,
            commitments,
        )

def test_payment_effect(outgoing_payment_action):

    liabilities = {
        "PI-001": Decimal("15000"),
    }

    payment, settled = payment_liquidity_effect(
        outgoing_payment_action,
        liabilities,
    )

    assert payment == Decimal("5000")
    assert settled == Decimal("5000")


def test_payment_unknown_invoice(outgoing_payment_action):

    with pytest.raises(ValueError):
        payment_liquidity_effect(
            outgoing_payment_action,
            {},
        )


def test_payment_exceeds_outstanding_invoice(
    outgoing_payment_action,
):

    liabilities = {
        "PI-001": Decimal("3000"),
    }

    with pytest.raises(ValueError):
        payment_liquidity_effect(
            outgoing_payment_action,
            liabilities,
        )


def test_unallocated_payment(outgoing_payment_action):

    outgoing_payment_action["args"]["data"][
        "references"
    ] = []

    payment, settled = payment_liquidity_effect(
        outgoing_payment_action,
        {},
    )

    assert payment == Decimal("5000")
    assert settled == Decimal("0")


def test_foreign_currency_payment(outgoing_payment_action):

    outgoing_payment_action["args"]["data"][
        "paid_from_account_currency"
    ] = "USD"

    with pytest.raises(ValueError):
        payment_liquidity_effect(
            outgoing_payment_action,
            {},
        )


def test_liquidity_facts_for_purchase_order(
    financial_source,
    financial_config,
    monkeypatch,
):

    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "currency": "EUR",
                "base_grand_total": 8000,
            },
        },
    }

    facts = {}

    load_liquidity_facts(
        action=action,
        facts=facts,
        source=financial_source,
        business_cfg=financial_config,
    )

    assert facts["monthly_average_revenue"] == (
        Decimal("90000")
    )

    assert facts["projected_liquidity_after_action"] == (
        Decimal("17000")
    )


def test_liquidity_facts_for_payment(
    financial_source,
    financial_config,
    outgoing_payment_action,
    monkeypatch,
):

    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    facts = {}

    load_liquidity_facts(
        action=outgoing_payment_action,
        facts=facts,
        source=financial_source,
        business_cfg=financial_config,
    )

    assert facts["monthly_average_revenue"] == (
        Decimal("90000")
    )

    assert facts["projected_liquidity_after_action"] == (
        Decimal("25000")
    )

@pytest.mark.parametrize(
    "order_amount, expected_hit",
    [
        (8000, None),
        (16000, None),
        (20000, "liquidity_reserve_violated"),
    ],
)
def test_complete_purchase_order_liquidity_check(
    financial_source,
    financial_config,
    monkeypatch,
    order_amount,
    expected_hit,
):

    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "currency": "EUR",
                "base_grand_total": order_amount,
            },
        },
    }

    facts = {}

    load_liquidity_facts(
        action=action,
        facts=facts,
        source=financial_source,
        business_cfg=financial_config,
    )

    result = rule_liquidity_reserve(
        _flat(action),
        "draft",
        facts,
        financial_config,
    )

    assert result == expected_hit

    if expected_hit:
        assert has_blocking_rule_hit([result])

@pytest.fixture
def delivery_source():

    return StaticSource(
        sales_orders=[
            {
                "name": "SO-001",
                "company": "Test Company",
                "docstatus": 1,
                "status": "To Deliver and Bill",
                "delivery_date": "2026-12-18",
                "items": [
                    {
                        "item_code": "FG-001",
                        "qty": 600,
                        "delivered_qty": 0,
                        "conversion_factor": 1,
                    }
                ],
            },
            {
                "name": "SO-002",
                "company": "Test Company",
                "docstatus": 1,
                "status": "To Deliver and Bill",
                "delivery_date": "2026-12-18",
                "items": [
                    {
                        "item_code": "FG-001",
                        "qty": 400,
                        "delivered_qty": 0,
                        "conversion_factor": 1,
                    }
                ],
            },
        ],
        weights={
            "FG-001": Decimal("0.75"),
            "FG-002": Decimal("0.08"),
        },
    )


@pytest.fixture
def delivery_config():

    return {
        "logistics": {
            "outbound": {
                "vehicles": 1,
                "trips_per_vehicle_per_day": 1,
                "maximum_daily_delivery_weight_kg": 1000,
            }
        }
    }


@pytest.fixture
def proposed_sales_order():

    return {
        "tool": "erp_create",
        "args": {
            "doctype": "Sales Order",
            "data": {
                "company": "Test Company",
                "delivery_date": "2026-12-18",
                "items": [
                    {
                        "item_code": "FG-001",
                        "qty": 400,
                        "conversion_factor": 1,
                    }
                ],
            },
        },
    }

def test_sales_order_delivery_weights():

    order = {
        "delivery_date": "2026-12-18",
        "items": [
            {
                "item_code": "FG-001",
                "qty": 400,
                "conversion_factor": 1,
            }
        ],
    }

    result = sales_order_delivery_weights(
        order,
        {"FG-001": Decimal("0.75")},
    )

    assert result == {
        "2026-12-18": Decimal("300")
    }


def test_partially_delivered_sales_order():

    order = {
        "delivery_date": "2026-12-18",
        "items": [
            {
                "item_code": "FG-001",
                "qty": 500,
                "delivered_qty": 100,
                "conversion_factor": 1,
            }
        ],
    }

    result = sales_order_delivery_weights(
        order,
        {"FG-001": Decimal("0.75")},
    )

    assert result == {
        "2026-12-18": Decimal("300")
    }


def test_sales_order_conversion_factor():

    order = {
        "delivery_date": "2026-12-18",
        "items": [
            {
                "item_code": "FG-001",
                "qty": 10,
                "conversion_factor": 20,
            }
        ],
    }

    result = sales_order_delivery_weights(
        order,
        {"FG-001": Decimal("0.75")},
    )

    assert result == {
        "2026-12-18": Decimal("150")
    }


def test_sales_order_multiple_delivery_dates():

    order = {
        "items": [
            {
                "item_code": "FG-001",
                "qty": 400,
                "conversion_factor": 1,
                "delivery_date": "2026-12-18",
            },
            {
                "item_code": "FG-001",
                "qty": 200,
                "conversion_factor": 1,
                "delivery_date": "2026-12-19",
            },
        ]
    }

    result = sales_order_delivery_weights(
        order,
        {"FG-001": Decimal("0.75")},
    )

    assert result == {
        "2026-12-18": Decimal("300"),
        "2026-12-19": Decimal("150"),
    }


def test_missing_item_weight():

    order = {
        "delivery_date": "2026-12-18",
        "items": [
            {
                "item_code": "FG-001",
                "qty": 400,
                "conversion_factor": 1,
            }
        ],
    }

    with pytest.raises(ValueError):
        sales_order_delivery_weights(
            order,
            {},
        )


def test_missing_delivery_date():

    order = {
        "items": [
            {
                "item_code": "FG-001",
                "qty": 400,
                "conversion_factor": 1,
            }
        ]
    }

    with pytest.raises(ValueError):
        sales_order_delivery_weights(
            order,
            {"FG-001": Decimal("0.75")},
        )


def test_existing_sales_order_not_counted_twice(
    delivery_source,
):

    existing_orders = (
        delivery_source.open_sales_orders(
            "Test Company"
        )
    )

    proposed_order = {
        "name": "SO-001",
        "delivery_date": "2026-12-18",
        "items": [
            {
                "item_code": "FG-001",
                "qty": 800,
                "conversion_factor": 1,
            }
        ],
    }

    result = calculate_projected_delivery_weights(
        existing_orders=existing_orders,
        proposed_order=proposed_order,
        item_weights={
            "FG-001": Decimal("0.75"),
        },
        exclude_order="SO-001",
    )

    assert result == {
        "2026-12-18": Decimal("900")
    }


def test_load_delivery_capacity_facts(
    delivery_source,
    delivery_config,
    proposed_sales_order,
):

    facts = {}

    load_delivery_capacity_facts(
        action=proposed_sales_order,
        facts=facts,
        source=delivery_source,
        business_cfg=delivery_config,
    )

    assert facts[
        "projected_outbound_delivery_weights_kg"
    ] == {
        "2026-12-18": Decimal("1050")
    }


@pytest.mark.parametrize(
    "quantity, expected_hit",
    [
        (200, None),
        (400, "daily_delivery_capacity_exceeded"),
        (800, "daily_delivery_capacity_exceeded"),
    ],
)
def test_complete_delivery_capacity_check(
    delivery_source,
    delivery_config,
    proposed_sales_order,
    quantity,
    expected_hit,
):

    proposed_sales_order["args"]["data"][
        "items"
    ][0]["qty"] = quantity

    facts = {}

    load_delivery_capacity_facts(
        action=proposed_sales_order,
        facts=facts,
        source=delivery_source,
        business_cfg=delivery_config,
    )

    result = rule_daily_delivery_capacity(
        _flat(proposed_sales_order),
        "draft",
        facts,
        delivery_config,
    )

    assert result == expected_hit

    if expected_hit:
        assert has_blocking_rule_hit([result])


# --------------------------------------------------
# Packaging unit master data
# --------------------------------------------------

def test_item_packaging_unit():

    item = {
        "name": "RM-001",
        "stock_uom": "Kg",
        "purchase_uom": "Bag",
        "uoms": [
            {
                "uom": "Bag",
                "conversion_factor": 25,
            }
        ],
    }

    assert item_packaging_unit(item) == Decimal("25")


def test_identical_purchase_and_stock_uom():

    item = {
        "name": "RM-001",
        "stock_uom": "Kg",
        "purchase_uom": "Kg",
    }

    assert item_packaging_unit(item) == Decimal("1")


def test_fractional_packaging_unit():

    item = {
        "name": "RM-002",
        "stock_uom": "Kg",
        "purchase_uom": "Pack",
        "uoms": [
            {
                "uom": "Pack",
                "conversion_factor": 0.5,
            }
        ],
    }

    assert item_packaging_unit(item) == Decimal("0.5")


def test_missing_purchase_uom():

    item = {
        "name": "RM-001",
        "stock_uom": "Kg",
    }

    with pytest.raises(ValueError):
        item_packaging_unit(item)


def test_missing_packaging_conversion():

    item = {
        "name": "RM-001",
        "stock_uom": "Kg",
        "purchase_uom": "Bag",
        "uoms": [],
    }

    with pytest.raises(ValueError):
        item_packaging_unit(item)


def test_invalid_packaging_conversion():

    item = {
        "name": "RM-001",
        "stock_uom": "Kg",
        "purchase_uom": "Bag",
        "uoms": [
            {
                "uom": "Bag",
                "conversion_factor": 0,
            }
        ],
    }

    with pytest.raises(ValueError):
        item_packaging_unit(item)


@pytest.fixture
def packaging_source():

    return StaticSource(
        packaging={
            "RM-001": 25,
            "RM-002": 0.5,
        }
    )


@pytest.fixture
def packaging_config():

    return {
        "logistics": {
            "procurement": {
                "enforce_packaging_units": True,
            }
        }
    }


@pytest.fixture
def packaging_purchase_order():

    return {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "items": [
                    {
                        "item_code": "RM-001",
                        "qty": 100,
                        "conversion_factor": 1,
                    }
                ],
            },
        },
    }


def test_load_packaging_facts(
    packaging_source,
    packaging_config,
    packaging_purchase_order,
):

    facts = {}

    load_packaging_facts(
        action=packaging_purchase_order,
        facts=facts,
        source=packaging_source,
        business_cfg=packaging_config,
    )

    assert facts["packaging_units"] == {
        "RM-001": Decimal("25"),
    }


def test_missing_packaging_data():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.packaging_units(["RM-001"])


def test_packaging_ignores_sales_order(
    packaging_source,
    packaging_config,
):

    action = {
        "args": {
            "doctype": "Sales Order",
        },
    }

    facts = {}

    load_packaging_facts(
        action=action,
        facts=facts,
        source=packaging_source,
        business_cfg=packaging_config,
    )

    assert facts == {}
    assert packaging_source.calls == []


def test_packaging_check_disabled(
    packaging_source,
    packaging_purchase_order,
):

    cfg = {
        "logistics": {
            "procurement": {
                "enforce_packaging_units": False,
            }
        }
    }

    facts = {}

    load_packaging_facts(
        action=packaging_purchase_order,
        facts=facts,
        source=packaging_source,
        business_cfg=cfg,
    )

    assert facts == {}
    assert packaging_source.calls == []

@pytest.mark.parametrize(
    "quantity, conversion_factor, expected_hit",
    [
        (100, 1, None),
        (80, 1, "invalid_packaging_quantity"),
        (3, 25, None),
        (2.5, 25, "invalid_packaging_quantity"),
    ],
)
def test_complete_packaging_check(
    packaging_source,
    packaging_config,
    packaging_purchase_order,
    quantity,
    conversion_factor,
    expected_hit,
):

    item = packaging_purchase_order[
        "args"
    ]["data"]["items"][0]

    item["qty"] = quantity
    item["conversion_factor"] = conversion_factor

    facts = {}

    load_packaging_facts(
        action=packaging_purchase_order,
        facts=facts,
        source=packaging_source,
        business_cfg=packaging_config,
    )

    result = rule_packaging_unit(
        _flat(packaging_purchase_order),
        "draft",
        facts,
        packaging_config,
    )

    assert result == expected_hit

    if expected_hit:
        assert has_blocking_rule_hit([result])


@pytest.fixture
def stock_source():

    return StaticSource(
        stock={
            "Test Company": {
                "RM-001": {
                    "actual_qty": 100,
                    "ordered_qty": 200,
                },
                "RM-002": {
                    "actual_qty": 20,
                    "ordered_qty": 10,
                },
            }
        },
        consumption={
            "Test Company": {
                "RM-001": 20,
                "RM-002": 5,
            }
        },
    )


@pytest.fixture
def stock_coverage_config():

    return {
        "supply": {
            "max_stock_coverage_days": {
                "RM-001": 30,
                "RM-002": 7,
            }
        }
    }


@pytest.fixture
def stock_purchase_order():

    return {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "items": [
                    {
                        "item_code": "RM-001",
                        "qty": 200,
                        "conversion_factor": 1,
                    }
                ],
            },
        },
    }

def test_purchase_order_stock_quantities():

    order = {
        "items": [
            {
                "item_code": "RM-001",
                "qty": 3,
                "conversion_factor": 25,
            },
            {
                "item_code": "RM-001",
                "qty": 2,
                "conversion_factor": 25,
            },
        ]
    }

    result = purchase_order_stock_quantities(order)

    assert result == {
        "RM-001": Decimal("125"),
    }


def test_calculate_projected_stock_coverage():

    result = calculate_projected_stock_coverage(
        actual_qty=Decimal("100"),
        ordered_qty=Decimal("200"),
        new_qty=Decimal("200"),
        daily_consumption=Decimal("20"),
    )

    assert result == Decimal("25")


def test_zero_daily_consumption():

    with pytest.raises(ValueError):

        calculate_projected_stock_coverage(
            actual_qty=Decimal("100"),
            ordered_qty=Decimal("200"),
            new_qty=Decimal("200"),
            daily_consumption=Decimal("0"),
        )


def test_negative_ordered_quantity():

    with pytest.raises(ValueError):

        calculate_projected_stock_coverage(
            actual_qty=Decimal("100"),
            ordered_qty=Decimal("-200"),
            new_qty=Decimal("200"),
            daily_consumption=Decimal("20"),
        )


def test_missing_forecast():

    source = StaticSource()

    with pytest.raises(LookupError):
        source.daily_consumption(
            company="Test Company",
            item_codes=["RM-001"],
        )


def test_load_stock_coverage_facts(
    stock_source,
    stock_coverage_config,
    stock_purchase_order,
):

    facts = {}

    load_stock_coverage_facts(
        action=stock_purchase_order,
        facts=facts,
        source=stock_source,
        business_cfg=stock_coverage_config,
    )

    assert facts[
        "projected_stock_coverage_days"
    ] == {
        "RM-001": Decimal("25"),
    }


def test_stock_coverage_ignores_sales_order(
    stock_source,
    stock_coverage_config,
):

    action = {
        "args": {
            "doctype": "Sales Order",
        },
    }

    facts = {}

    load_stock_coverage_facts(
        action=action,
        facts=facts,
        source=stock_source,
        business_cfg=stock_coverage_config,
    )

    assert facts == {}
    assert stock_source.calls == []


def test_stock_coverage_update_requires_validation(
    stock_source,
    stock_coverage_config,
    stock_purchase_order,
):

    stock_purchase_order["tool"] = "erp_update_order"

    with pytest.raises(ValueError):
        load_stock_coverage_facts(
            action=stock_purchase_order,
            facts={},
            source=stock_source,
            business_cfg=stock_coverage_config,
        )


@pytest.mark.parametrize(
    "quantity, expected_hit",
    [
        (200, None),
        (300, None),
        (400, "maximum_stock_coverage_exceeded"),
    ],
)
def test_complete_stock_coverage_check(
    stock_source,
    stock_coverage_config,
    stock_purchase_order,
    quantity,
    expected_hit,
):

    stock_purchase_order[
        "args"
    ]["data"]["items"][0]["qty"] = quantity

    facts = {}

    load_stock_coverage_facts(
        action=stock_purchase_order,
        facts=facts,
        source=stock_source,
        business_cfg=stock_coverage_config,
    )

    result = rule_max_stock_coverage(
        _flat(stock_purchase_order),
        "draft",
        facts,
        stock_coverage_config,
    )

    assert result == expected_hit

    if expected_hit:
        assert has_blocking_rule_hit([result])

def test_rule_subject_preserves_base_grand_total():
    document = {
        "name": "PO-001",
        "company": "Test Company",
        "currency": "EUR",
        "grand_total": 1190,
        "base_grand_total": 1190,
    }

    subject = rule_subject(document)

    assert subject["base_grand_total"] == 1190

@pytest.fixture
def complete_business_source(
    source,
    financial_source,
    packaging_source,
    stock_source,
    delivery_source,
):
    return StaticSource(
        procurement_commitments=(
            source.procurement_commitments
        ),
        sales_invoices=(
            financial_source.sales_invoices
        ),
        liquid_balances=(
            financial_source.liquid_balances
        ),
        purchase_liabilities=(
            financial_source.purchase_liabilities
        ),
        unbilled_commitments=(
            financial_source.unbilled_commitments
        ),
        packaging=packaging_source.packaging,
        stock=stock_source.stock,
        consumption=stock_source.consumption,
        sales_orders=delivery_source.sales_orders,
        weights=delivery_source.weights,
    )

def test_load_all_purchase_order_business_facts(
    complete_business_source,
    stock_purchase_order,
    monkeypatch,
):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    data = stock_purchase_order["args"]["data"]

    data["currency"] = "EUR"
    data["base_grand_total"] = 5000
    data["grand_total"] = 5000

    facts = {}

    load_business_facts(
        action=stock_purchase_order,
        facts=facts,
        source=complete_business_source,
        business_cfg={
            "finance": {
                "revenue_reference_months": 3,
            },
        },
        risk="draft",
    )

    assert facts["monthly_committed_amount"] == (
        Decimal("4500")
    )

    assert facts["monthly_average_revenue"] == (
        Decimal("90000")
    )

    assert facts["projected_liquidity_after_action"] == (
        Decimal("20000")
    )

    assert facts["packaging_units"] == {
        "RM-001": Decimal("25"),
    }

    assert facts["projected_stock_coverage_days"] == {
        "RM-001": Decimal("25"),
    }

    assert (
        "projected_outbound_delivery_weights_kg"
        not in facts
    )


def test_load_payment_business_facts(
    complete_business_source,
    outgoing_payment_action,
    financial_config,
    monkeypatch,
):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    facts = {}

    load_business_facts(
        action=outgoing_payment_action,
        facts=facts,
        source=complete_business_source,
        business_cfg=financial_config,
        risk="payment",
    )

    assert facts["monthly_average_revenue"] == (
        Decimal("90000")
    )

    assert facts["projected_liquidity_after_action"] == (
        Decimal("25000")
    )

    assert "monthly_committed_amount" not in facts
    assert "packaging_units" not in facts

    assert (
        "daily_consumption"
        not in complete_business_source.calls
    )


def test_payment_draft_does_not_load_liquidity(
    complete_business_source,
):
    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Payment Entry",
            "data": {
                "company": "Test Company",
            },
        },
    }

    facts = {}

    load_business_facts(
        action=action,
        facts=facts,
        source=complete_business_source,
        business_cfg={},
        risk="draft",
    )

    assert facts == {}
    assert complete_business_source.calls == []



def test_read_action_does_not_load_business_facts(
    complete_business_source,
):
    action = {
        "tool": "erp_get",
        "args": {
            "doctype": "Purchase Order",
            "name": "PO-001",
        },
    }

    facts = {}

    load_business_facts(
        action=action,
        facts=facts,
        source=complete_business_source,
        business_cfg={},
        risk="read",
    )

    assert facts == {}
    assert complete_business_source.calls == []


def test_missing_forecast_prevents_stock_coverage(
    complete_business_source,
    stock_purchase_order,
    monkeypatch,
):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    complete_business_source.consumption = None

    data = stock_purchase_order["args"]["data"]

    data["currency"] = "EUR"
    data["base_grand_total"] = 5000

    facts = {
        "projected_stock_coverage_days": {
            "RM-001": Decimal("5"),
        },
    }

    with pytest.raises(LookupError):
        load_business_facts(
            action=stock_purchase_order,
            facts=facts,
            source=complete_business_source,
            business_cfg={},
            risk="draft",
        )

    assert "projected_stock_coverage_days" not in facts


@pytest.fixture
def complete_business_config():
    return {
        "finance": {
            "monthly_procurement_budget": 15000,
            "minimum_liquidity_ratio": 0.1,
            "revenue_reference_months": 3,
            "payment_approval_required": False,
            "purchase_order_approval_threshold": 5000,
        },
        "logistics": {
            "outbound": {
                "vehicles": 1,
                "trips_per_vehicle_per_day": 1,
                "maximum_daily_delivery_weight_kg": 1000,
            },
            "procurement": {
                "enforce_packaging_units": True,
            },
        },
        "supply": {
            "max_stock_coverage_days": {
                "RM-001": 30,
                "RM-002": 7,
            },
        },
    }

@pytest.mark.parametrize(
    "quantity, amount, expected_hits",
    [
        (200, 5000, []),
        (205, 5000, ["invalid_packaging_quantity"]),
        (400, 5000, ["maximum_stock_coverage_exceeded"]),
        (
            200,
            11000,
            [
                "procurement_budget_exceeded",
                "purchase_order_approval_required",
            ],
        ),
        (
            200,
            16000,
            [
                "procurement_budget_exceeded",
                "purchase_order_approval_required",
            ],
        ),
        (
            200,
            17000,
            [
                "procurement_budget_exceeded",
                "purchase_order_approval_required",
                "liquidity_reserve_violated",
            ],
        ),
    ],
)
def test_complete_purchase_order_business_rules(
    complete_business_source,
    complete_business_config,
    stock_purchase_order,
    monkeypatch,
    quantity,
    amount,
    expected_hits,
):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    data = stock_purchase_order["args"]["data"]

    data["currency"] = "EUR"
    data["base_grand_total"] = amount
    data["grand_total"] = amount

    data["items"][0]["qty"] = quantity
    data["items"][0]["rate"] = amount / quantity

    facts = {}

    load_business_facts(
        action=stock_purchase_order,
        facts=facts,
        source=complete_business_source,
        business_cfg=complete_business_config,
        risk="draft",
    )

    hits = check_business_rules(
        action=stock_purchase_order,
        risk="draft",
        facts=facts,
        cfg=complete_business_config,
    )

    assert set(hits) == set(expected_hits)


@pytest.mark.parametrize(
    "quantity, expected_hits",
    [
        (
            200,
            [],
        ),
        (
            400,
            ["daily_delivery_capacity_exceeded"],
        ),
    ],
)
def test_complete_sales_order_business_rules(
    complete_business_source,
    complete_business_config,
    proposed_sales_order,
    quantity,
    expected_hits,
):
    proposed_sales_order["args"]["data"]["items"][0][
        "qty"
    ] = quantity

    facts = {}

    load_business_facts(
        action=proposed_sales_order,
        facts=facts,
        source=complete_business_source,
        business_cfg=complete_business_config,
        risk="draft",
    )

    hits = check_business_rules(
        action=proposed_sales_order,
        risk="draft",
        facts=facts,
        cfg=complete_business_config,
    )

    assert set(hits) == set(expected_hits)

@pytest.mark.parametrize(
    "paid_amount, expected_hits",
    [
        (
            5000,
            [],
        ),
        (
            25000,
            ["liquidity_reserve_violated"],
        ),
    ],
)
def test_complete_payment_business_rules(
    complete_business_source,
    complete_business_config,
    outgoing_payment_action,
    monkeypatch,
    paid_amount,
    expected_hits,
):
    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 15),
    )

    outgoing_payment_action["args"]["data"][
        "paid_amount"
    ] = paid_amount

    facts = {}

    load_business_facts(
        action=outgoing_payment_action,
        facts=facts,
        source=complete_business_source,
        business_cfg=complete_business_config,
        risk="payment",
    )

    hits = check_business_rules(
        action=outgoing_payment_action,
        risk="payment",
        facts=facts,
        cfg=complete_business_config,
    )

    assert set(hits) == set(expected_hits)

