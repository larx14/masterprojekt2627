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
    load_liquidity_facts,
    
)

from Governance.rules import (
    rule_liquidity_reserve,
    has_blocking_rule_hit,
    _flat,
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

def test_business_facts_are_loaded(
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

    load_business_facts(
        action=action,
        facts=facts,
        source=source,
        business_cfg={},
    )

    assert facts["monthly_committed_amount"] == (
        Decimal("4500")
    )

def test_sales_order_does_not_load_procurement_data(
    source,
):

    action = {
        "args": {
            "doctype": "Sales Order",
        },
    }

    facts = {}

    load_business_facts(
        action=action,
        facts=facts,
        source=source,
        business_cfg={},
    )

    assert facts == {}
    assert source.calls == []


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