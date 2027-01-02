
from copy import deepcopy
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
    normalize_order_update,
    build,
    simple_purchase_order_total,
    prepare_purchase_order_update,
    exclude_existing_purchase_commitment,
    remaining_ordered_quantity,
    load_substitute_item_facts,


   
    
)

from Governance.rules import (
    rule_liquidity_reserve,
    has_blocking_rule_hit,
    _flat,
    rule_daily_delivery_capacity,
    rule_packaging_unit,
    rule_max_stock_coverage,
    check_business_rules, 
    rule_approved_substitute_items

)

from unittest.mock import Mock
from Agent.nodes import governance_gate_node as gate_node
from Agent.nodes import executor_node
from Governance import rule_context, decision_log
from Governance.config import get_config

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

    # Only the coverage rule has no data, the other facts are loaded.
    load_business_facts(
        action=stock_purchase_order,
        facts=facts,
        source=complete_business_source,
        business_cfg={},
        risk="draft",
    )

    assert "projected_stock_coverage_days" not in facts
    assert len(facts["rule_data_missing"]) == 1
    assert "projected_liquidity_after_action" in facts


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
            # only 5000 of it are covered by the invoice
            ["liquidity_reserve_violated", "payment_without_invoice"],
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

@pytest.fixture
def sales_order_modification_source(delivery_source):

    document = {
        "name": "SO-001",
        "company": "Test Company",
        "docstatus": 1,
        "status": "To Deliver and Bill",
        "delivery_date": "2026-12-18",
        "currency": "EUR",
        "grand_total": 1200,
        "base_grand_total": 1200,
        "items": [
            {
                "item_code": "FG-001",
                "qty": 600,
                "delivered_qty": 0,
                "conversion_factor": 1,
                "rate": 2,
            }
        ],
    }

    delivery_source.documents[
        ("Sales Order", "SO-001")
    ] = document

    return delivery_source


@pytest.fixture
def sales_order_modification():

    return {
        "tool": "erp_update_sales_order",
        "args": {
            "sales_order": "SO-001",
            "item_code": "FG-001",
            "qty": 800,
            "rate": 0,
        },
    }

def test_normalize_sales_order_modification(
    sales_order_modification_source,
    sales_order_modification,
):
    result = normalize_order_update(
        sales_order_modification,
        sales_order_modification_source,
    )

    assert result["args"]["doctype"] == "Sales Order"
    assert result["args"]["name"] == "SO-001"

    item = result["args"]["data"]["items"][0]

    assert item["qty"] == 800
    assert item["rate"] == 2

    assert (
        "grand_total"
        not in result["args"]["data"]
    )

def test_normalize_order_does_not_modify_original(
    sales_order_modification_source,
    sales_order_modification,
):
    original = sales_order_modification_source.documents[
        ("Sales Order", "SO-001")
    ]

    normalize_order_update(
        sales_order_modification,
        sales_order_modification_source,
    )

    assert original["items"][0]["qty"] == 600
    assert original["grand_total"] == 1200

def test_normalize_sales_order_rate_change(
    sales_order_modification_source,
    sales_order_modification,
):
    sales_order_modification["args"]["rate"] = 3

    result = normalize_order_update(
        sales_order_modification,
        sales_order_modification_source,
    )

    assert (
        result["args"]["data"]["items"][0]["rate"]
        == 3
    )

@pytest.mark.parametrize(
    "quantity",
    [0, -10, 99],
)
def test_normalize_order_invalid_quantity(
    sales_order_modification_source,
    sales_order_modification,
    quantity,
):
    document = sales_order_modification_source.documents[
        ("Sales Order", "SO-001")
    ]

    document["items"][0]["delivered_qty"] = 100

    sales_order_modification["args"]["qty"] = quantity

    with pytest.raises(ValueError):
        normalize_order_update(
            sales_order_modification,
            sales_order_modification_source,
        )


@pytest.mark.parametrize(
    "new_quantity, expected_weight, expected_hit",
    [
        (
            800,
            Decimal("900"),
            None,
        ),
        (
            1000,
            Decimal("1050"),
            "daily_delivery_capacity_exceeded",
        ),
    ],
)
def test_complete_sales_order_modification(
    sales_order_modification_source,
    sales_order_modification,
    delivery_config,
    new_quantity,
    expected_weight,
    expected_hit,
):
    sales_order_modification["args"]["qty"] = (
        new_quantity
    )

    ctx = build(
        action=sales_order_modification,
        risk="submit",
        state={},
        cfg={"rules": {}},
        source=sales_order_modification_source,
        business_cfg=delivery_config,
    )

    assert ctx.error is None

    assert ctx.facts[
        "projected_outbound_delivery_weights_kg"
    ] == {
        "2026-12-18": expected_weight,
    }

    hits = check_business_rules(
        action=ctx.action,
        risk="submit",
        facts=ctx.facts,
        cfg=delivery_config,
    )

    if expected_hit is None:
        assert hits == []
    else:
        assert expected_hit in hits
        assert has_blocking_rule_hit(hits)


@pytest.fixture
def submitted_purchase_order(monkeypatch):

    monkeypatch.setattr(
        "Governance.rule_context._today",
        lambda: date(2026, 12, 16),
    )

    return {
        "name": "PO-001",
        "doctype": "Purchase Order",
        "docstatus": 1,
        "company": "Test Company",
        "transaction_date": "2026-12-10",
        "currency": "EUR",
        "conversion_rate": 1,
        "status": "To Receive and Bill",
        "grand_total": 300,
        "base_grand_total": 300,
        "per_received": 0,
        "per_billed": 0,
        "advance_paid": 0,
        "discount_amount": 0,
        "additional_discount_percentage": 0,
        "taxes": [],
        "items": [
            {
                "item_code": "RM-001",
                "qty": 150,
                "rate": 2,
                "conversion_factor": 1,
                "received_qty": 0,
            }
        ],
    }

@pytest.mark.parametrize(
    "quantity, expected_total",
    [
        (250, Decimal("500")),
        (100, Decimal("200")),
        (150, Decimal("300")),
    ],
)
def test_prepare_purchase_order_update(
    submitted_purchase_order,
    quantity,
    expected_total,
):

    projected = deepcopy(submitted_purchase_order)
    projected["items"][0]["qty"] = quantity

    result = prepare_purchase_order_update(
        submitted_purchase_order,
        projected,
    )

    assert result["old_total"] == Decimal("300")

    assert result["new_total"] == expected_total

    assert result["old_stock_quantities"] == {
        "RM-001": Decimal("150"),
    }

@pytest.mark.parametrize(
    "field, value",
    [
        ("docstatus", 0),
        ("currency", "USD"),
        ("per_received", 20),
        ("per_billed", 50),
        ("advance_paid", 100),
        ("discount_amount", 10),
        ("transaction_date", "2026-11-15"),
        ("base_grand_total", 350),
        ("taxes", [{"rate": 19}]),
    ],
)
def test_purchase_order_update_unsupported(
    submitted_purchase_order,
    field,
    value,
):

    submitted_purchase_order[field] = value

    projected = deepcopy(submitted_purchase_order)

    with pytest.raises(ValueError):

        prepare_purchase_order_update(
            submitted_purchase_order,
            projected,
        )

def test_exclude_existing_purchase_commitment():

    action = {
        "tool": "erp_update_order",
        "args": {
            "doctype": "Purchase Order",
            "name": "PO-001",
        },
        "purchase_order_update": {
            "old_total": Decimal("300"),
        },
    }

    commitments = {
        "PO-001": Decimal("300"),
        "PO-002": Decimal("500"),
    }

    result = exclude_existing_purchase_commitment(
        action,
        commitments,
    )

    assert result == {
        "PO-002": Decimal("500"),
    }

    assert commitments == {
        "PO-001": Decimal("300"),
        "PO-002": Decimal("500"),
    }

@pytest.mark.parametrize(
    "commitments",
    [
        {},
        {"PO-001": Decimal("100")},
    ],
)
def test_inconsistent_purchase_commitment(commitments):

    action = {
        "tool": "erp_update_order",
        "args": {
            "name": "PO-001",
        },
        "purchase_order_update": {
            "old_total": Decimal("300"),
        },
    }

    with pytest.raises(ValueError):

        exclude_existing_purchase_commitment(
            action,
            commitments,
        )

def test_remaining_ordered_quantity():

    action = {
        "tool": "erp_update_order",
        "purchase_order_update": {
            "old_stock_quantities": {
                "RM-001": Decimal("150"),
            }
        },
    }

    result = remaining_ordered_quantity(
        action=action,
        item_code="RM-001",
        ordered_qty=Decimal("200"),
    )

    assert result == Decimal("50")

def test_inconsistent_remaining_ordered_quantity():

    action = {
        "tool": "erp_update_order",
        "purchase_order_update": {
            "old_stock_quantities": {
                "RM-001": Decimal("150"),
            }
        },
    }

    with pytest.raises(ValueError):

        remaining_ordered_quantity(
            action=action,
            item_code="RM-001",
            ordered_qty=Decimal("100"),
        )


@pytest.fixture
def purchase_order_modification_source(
    submitted_purchase_order,
):

    return StaticSource(

        documents={
            ("Purchase Order", "PO-001"):
                submitted_purchase_order,
        },

        procurement_commitments=[
            submitted_purchase_order,
            {
                "name": "PO-002",
                "company": "Test Company",
                "docstatus": 1,
                "transaction_date": "2026-12-05",
                "base_grand_total": 2000,
            },
        ],

        sales_invoices=[
            {
                "company": "Test Company",
                "posting_date": f"2026-{month}-15",
                "docstatus": 1,
                "base_net_total": 90000,
            }
            for month in ("09", "10", "11")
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
                "PO-001": 300,
                "PO-002": 500,
            },
        },

        stock={
            "Test Company": {
                "RM-001": {
                    "actual_qty": 100,
                    "ordered_qty": 200,
                },
            },
        },

        consumption={
            "Test Company": {
                "RM-001": 20,
            },
        },

        packaging={
            "RM-001": 25,
        },
    )

def test_normalize_purchase_order_update(
    purchase_order_modification_source,
):

    action = {
        "tool": "erp_update_order",
        "args": {
            "purchase_order": "PO-001",
            "item_code": "RM-001",
            "qty": 250,
            "rate": 0,
        },
    }

    normalized = normalize_order_update(
        action,
        purchase_order_modification_source,
    )

    assert normalized["args"]["doctype"] == "Purchase Order"

    assert normalized["args"]["name"] == "PO-001"

    assert normalized["args"]["data"]["grand_total"] == 500

    assert normalized["args"]["data"]["base_grand_total"] == 500

    assert normalized["purchase_order_update"]["old_total"] == (
        Decimal("300")
    )

    assert normalized["purchase_order_update"]["new_total"] == (
        Decimal("500")
    )

    assert normalized["purchase_order_update"][
        "old_stock_quantities"
    ] == {
        "RM-001": Decimal("150"),
    }

@pytest.mark.parametrize(
    "quantity",
    [
        100,
        150,
        250,
        550,
    ],
)
def test_complete_purchase_order_update_context(
    purchase_order_modification_source,
    complete_business_config,
    quantity,
):

    action = {
        "tool": "erp_update_order",
        "args": {
            "purchase_order": "PO-001",
            "item_code": "RM-001",
            "qty": quantity,
            "rate": 0,
        },
    }

    normalized = normalize_order_update(
        action,
        purchase_order_modification_source,
    )

    facts = {}

    load_business_facts(
        action=normalized,
        facts=facts,
        source=purchase_order_modification_source,
        business_cfg=complete_business_config,
        risk="submit",
    )

    new_total = Decimal(str(quantity)) * Decimal("2")

    expected_liquidity = (
        Decimal("50000")
        - Decimal("15000")
        - Decimal("500")
        - new_total
    )

    expected_coverage = (
        Decimal("100")
        + Decimal("200")
        - Decimal("150")
        + Decimal(str(quantity))
    ) / Decimal("20")

    assert facts["monthly_committed_amount"] == (
        Decimal("2000")
    )

    assert facts["monthly_average_revenue"] == (
        Decimal("90000")
    )

    assert facts["projected_liquidity_after_action"] == (
        expected_liquidity
    )

    assert facts["projected_stock_coverage_days"]["RM-001"] == (
        expected_coverage
    )

    assert facts["packaging_units"]["RM-001"] == (
        Decimal("25")
    )

@pytest.fixture
def purchase_update_execution(
    purchase_order_modification_source,
    monkeypatch,
):

    cfg = get_config()
    cfg["business_policy_enabled"] = True

    # Isolate the business policies from legacy rules.
    cfg["rules"] = {}

    monkeypatch.setattr(
        rule_context,
        "_source",
        purchase_order_modification_source,
    )

    monkeypatch.setattr(
        decision_log,
        "write",
        lambda record: "test-log-id",
    )

    monkeypatch.setattr(
        executor_node,
        "get_config",
        lambda: cfg,
    )

    candidate = {
        "tool": "erp_update_order",
        "args": {
            "purchase_order": "PO-001",
            "item_code": "RM-001",
            "qty": 250,
            "rate": 0,
        },
        "confidence": 0.99,
    }

    state = {
        "autonomy_level": "L3",
        "candidates": [
            deepcopy(candidate) for _ in range(5)
        ],
        "current_step": 0,
        "plan_valid": True,
        "step_results": {},
        "plan": [
            {
                "id": "step_1",
                "tool": "erp_update_order",
                "description": "Modify a purchase order.",
                "status": "pending",
            }
        ],
        "available_tools": [
            {
                "name": "erp_update_order",
                "risk": "submit",
                "result_fields": {
                    "updated": "bool",
                    "name": "str",
                    "docstatus": "int",
                },
            }
        ],
    }

    tool = Mock()

    tool.invoke.return_value = {
        "updated": True,
        "name": "PO-001",
        "docstatus": 1,
    }

    registry = {
        "erp_update_order": tool,
    }

    return cfg, state, registry

@pytest.mark.parametrize(
    "quantity, expected_status, expected_hit",
    [
        (100, "auto", None),
        (250, "auto", None),
        (
            251,
            "escalate",
            "invalid_packaging_quantity",
        ),
        (
            550,
            "escalate",
            "maximum_stock_coverage_exceeded",
        ),
    ],
)
def test_purchase_update_governance_gate(
    purchase_update_execution,
    quantity,
    expected_status,
    expected_hit,
):

    cfg, state, registry = purchase_update_execution

    # On L3 both are only logged (Tests/test_rule_modes.py).
    state["autonomy_level"] = "L2"

    for candidate in state["candidates"]:
        candidate["args"]["qty"] = quantity

    result = gate_node.governance_gate(
        state=state,
        cfg=cfg,
    )

    assert result["status"] == expected_status

    if expected_hit:

        assert expected_hit in result["governance"]["rule_hits"]

        assert result["prepared_action"] == {}

    else:

        assert result["prepared_action"]

        assert result["governance"]["rule_hits"] == []

@pytest.mark.parametrize(
    "scenario, expected_status, expected_hit",
    [
        (
            "budget",
            "escalate",
            "procurement_budget_exceeded",
        ),
        (
            "liquidity",
            "blocked",
            "liquidity_reserve_violated",
        ),
        (
            "missing_forecast",
            "escalate",
            "stock_coverage_data_unavailable",
        ),
    ],
)
def test_purchase_update_financial_governance(
    purchase_update_execution,
    purchase_order_modification_source,
    scenario,
    expected_status,
    expected_hit,
):

    cfg, state, registry = purchase_update_execution

    state["autonomy_level"] = "L2"

    source = purchase_order_modification_source

    if scenario == "budget":

        source.procurement_commitments[1][
            "base_grand_total"
        ] = 14500

    elif scenario == "liquidity":

        source.liquid_balances["Test Company"] = 33000

    elif scenario == "missing_forecast":

        source.consumption = None

    result = gate_node.governance_gate(
        state=state,
        cfg=cfg,
    )

    assert result["status"] == expected_status

    assert expected_hit in result["governance"]["rule_hits"]

    assert result["prepared_action"] == {}

@pytest.mark.parametrize(
    "stock_changed",
    [False, True],
)
def test_purchase_update_executor(
    purchase_update_execution,
    purchase_order_modification_source,
    stock_changed,
):

    cfg, state, registry = purchase_update_execution

    state["autonomy_level"] = "L2"

    governance_result = gate_node.governance_gate(
        state=state,
        cfg=cfg,
    )

    assert governance_result["status"] == "auto"

    state.update(governance_result)

    if stock_changed:

        # Another purchase order was registered.
        purchase_order_modification_source.stock[
            "Test Company"
        ]["RM-001"]["ordered_qty"] = 600

    result = executor_node.executor(
        state=state,
        registry=registry,
    )

    tool = registry["erp_update_order"]

    if stock_changed:

        assert result["status"] == "execution_blocked"

        assert (
            "maximum_stock_coverage_exceeded"
            in result["execution_error"]
        )

        tool.invoke.assert_not_called()

    else:

        assert result["status"] == "execution_succeeded"

        tool.invoke.assert_called_once_with(
            state["prepared_action"]["args"]
        )

@pytest.fixture
def substitute_item_source():

    return StaticSource(
        documents={
            ("Material Request", "MR-001"): {
                "name": "MR-001",
                "docstatus": 1,
                "company": "Test Company",
                "items": [
                    {
                        "name": "MR-ITEM-001",
                        "item_code": "RM-001",
                    }
                ],
            }
        },
    )

@pytest.mark.parametrize(
    "item_code, expected_hit",
    [
        ("RM-001", None),
        ("RM-002", None),
        ("RM-003", "substitute_item_not_approved"),
    ],
)
def test_substitute_item_validation(
    substitute_item_source,
    item_code,
    expected_hit,
):

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "items": [
                    {
                        "item_code": item_code,
                        "material_request": "MR-001",
                        "material_request_item": "MR-ITEM-001",
                    }
                ],
            },
        },
    }

    cfg = {
        "suppliers": {
            "approved_substitute_items_only": True,
            "approved_substitute_items": {
                "RM-001": ["RM-002"],
            },
        },
    }

    facts = {}

    load_substitute_item_facts(
        action,
        facts,
        substitute_item_source,
        cfg,
    )

    result = rule_approved_substitute_items(
        _flat(action),
        "draft",
        facts,
        cfg,
    )

    assert result == expected_hit

@pytest.mark.parametrize(
    "request_name, request_item",
    [
        ("MR-UNKNOWN", "MR-ITEM-001"),
        ("MR-001", "ITEM-UNKNOWN"),
        ("MR-001", None),
    ],
)
def test_invalid_substitution_reference(
    substitute_item_source,
    request_name,
    request_item,
):

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "company": "Test Company",
                "items": [
                    {
                        "item_code": "RM-002",
                        "material_request": request_name,
                        "material_request_item": request_item,
                    }
                ],
            },
        },
    }

    cfg = {
        "suppliers": {
            "approved_substitute_items_only": True,
            "approved_substitute_items": {},
        },
    }

    with pytest.raises(ValueError):

        load_substitute_item_facts(
            action,
            {},
            substitute_item_source,
            cfg,
        )


def test_missing_substitution_data_blocks_order():

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
        },
    }

    cfg = {
        "suppliers": {
            "approved_substitute_items_only": True,
            "approved_substitute_items": {},
        },
    }

    result = rule_approved_substitute_items(
        action,
        "draft",
        {},
        cfg,
    )

    assert result == "substitute_item_data_unavailable"

    assert has_blocking_rule_hit([result]) is True


# --------------------------------------------------
# What the agent really sends (without the fields ERPNext adds on save)
# --------------------------------------------------

def test_new_order_without_currency_and_total():

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "data": {
                "supplier": "S",
                "items": [
                    {"item_code": "RM-004", "qty": 7.5, "rate": 3.5},
                ],
            },
        },
    }

    assert purchase_order_commitment(action, {}) == Decimal("26.25")

    action["args"]["data"]["currency"] = "USD"

    with pytest.raises(ValueError):
        purchase_order_commitment(action, {})


def test_only_items_with_a_maximum_need_a_forecast(
    stock_coverage_config,
    stock_purchase_order,
):
    """Salt has neither a maximum in policy/rules.yaml nor a forecast."""

    stock_purchase_order["args"]["data"]["items"][0]["item_code"] = "RM-005"

    facts = {}

    load_stock_coverage_facts(
        action=stock_purchase_order,
        facts=facts,
        source=StaticSource(),
        business_cfg=stock_coverage_config,
    )

    assert facts["projected_stock_coverage_days"] == {}

    assert rule_max_stock_coverage(
        _flat(stock_purchase_order), "draft", facts, stock_coverage_config,
    ) is None


@pytest.mark.parametrize(
    "doctype, row, expected",
    [
        ("Sales Order", {}, 1),                       # stock unit
        ("Sales Order", {"uom": "Bag"}, 25),
        ("Purchase Order", {"uom": "Kg"}, 1),
        ("Purchase Order", {}, None),                 # stock unit, no lookup needed
        ("Purchase Order", {"uom": "Box"}, None),     # unknown unit: the rule stops it
        ("Sales Order", {"conversion_factor": 5}, 5),
    ],
)
def test_conversion_factor_of_a_new_order(doctype, row, expected):

    source = StaticSource(documents={
        ("Item", "X"): {
            "name": "X",
            "stock_uom": "Kg",
            "uoms": [{"uom": "Bag", "conversion_factor": 25}],
        },
    })

    action = {
        "args": {
            "doctype": doctype,
            "data": {"items": [{"item_code": "X", "qty": 1, **row}]},
        },
    }

    result = rule_context.with_conversion_factors(action, source)

    assert result["args"]["data"]["items"][0].get("conversion_factor") == expected


def test_payment_of_a_customer_needs_no_liquidity_check():

    action = {
        "args": {
            "doctype": "Payment Entry",
            "data": {
                "company": "Test Company",
                "payment_type": "Receive",
                "paid_amount": 45.5,
            },
        },
    }

    facts = {}

    load_liquidity_facts(
        action=action,
        facts=facts,
        source=StaticSource(),
        business_cfg={},
    )

    assert facts == {}

    assert rule_liquidity_reserve(
        _flat(action), "payment", facts, {},
    ) is None
