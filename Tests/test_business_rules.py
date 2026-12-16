import pytest

from Governance.rules import (
    rule_procurement_budget,
    rule_liquidity_reserve,
    rule_daily_delivery_capacity,
    rule_packaging_unit,
    rule_max_stock_coverage,
    rule_payment_approval,
    has_blocking_rule_hit,
    rule_document_deletion,
    rule_purchase_order_approval_threshold,
    get_business_warnings
)


# --------------------------------------------------
# Fixtures
# --------------------------------------------------

@pytest.fixture
def purchase_order():
    return {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "items": [
                {
                    "item_code": "RM-001",
                    "qty": 100,
                    "rate": 2,
                    "conversion_factor": 1,
                }
            ],
        },
    }


@pytest.fixture
def sales_order():
    return {
        "tool": "erp_create",
        "args": {
            "doctype": "Sales Order",
            "customer": "Test Customer",
            "delivery_date": "2026-12-18",
            "items": [
                {
                    "item_code": "FG-001",
                    "qty": 100,
                    "rate": 3,
                    "conversion_factor": 1,
                    "delivery_date": "2026-12-18",
                }
            ],
        },
    }


@pytest.fixture
def outbound_config():
    return {
        "logistics": {
            "outbound": {
                "vehicles": 1,
                "trips_per_vehicle_per_day": 1,
                "maximum_daily_delivery_weight_kg": 1000,
            }
        }
    }


# --------------------------------------------------
# Finance
# --------------------------------------------------

def test_procurement_budget_exceeded(purchase_order):

    facts = {
        "monthly_committed_amount": 4900,
    }

    cfg = {
        "finance": {
            "monthly_procurement_budget": 5000,
        }
    }

    result = rule_procurement_budget(
        purchase_order, "draft", facts, cfg
    )

    assert result == "procurement_budget_exceeded"


def test_liquidity_reserve_violated(purchase_order):

    facts = {
        "monthly_average_revenue": 100000,
        "projected_liquidity_after_action": 9000,
    }

    cfg = {
        "finance": {
            "minimum_liquidity_ratio": 0.1,
        }
    }

    result = rule_liquidity_reserve(
        purchase_order, "draft", facts, cfg
    )

    assert result == "liquidity_reserve_violated"


def test_payment_requires_approval():

    action = {
        "args": {
            "doctype": "Payment Entry",
        }
    }

    cfg = {
        "finance": {
            "payment_approval_required": True,
        }
    }

    result = rule_payment_approval(
        action, "payment", {}, cfg
    )

    assert result == "payment_approval_required"


# --------------------------------------------------
# Outbound logistics
# --------------------------------------------------

def test_daily_delivery_capacity_exceeded(
    sales_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 1200,
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, outbound_config
    )

    assert result == "daily_delivery_capacity_exceeded"


def test_daily_delivery_capacity_allowed(
    sales_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 800,
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, outbound_config
    )

    assert result is None


def test_daily_delivery_capacity_exact_limit(
    sales_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 1000,
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, outbound_config
    )

    assert result is None


def test_daily_delivery_capacity_multiple_days(
    sales_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 900,
            "2026-12-19": 950,
            "2026-12-20": 800,
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, outbound_config
    )

    assert result is None


def test_daily_delivery_capacity_one_day_exceeded(
    sales_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 900,
            "2026-12-19": 1100,
            "2026-12-20": 800,
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, outbound_config
    )

    assert result == "daily_delivery_capacity_exceeded"


def test_daily_delivery_capacity_ignores_purchase_order(
    purchase_order, outbound_config
):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 1500,
        }
    }

    result = rule_daily_delivery_capacity(
        purchase_order, "draft", facts, outbound_config
    )

    assert result is None


def test_daily_delivery_capacity_missing_data(
    sales_order, outbound_config
):

    result = rule_daily_delivery_capacity(
        sales_order, "draft", {}, outbound_config
    )

    assert result == "delivery_capacity_data_unavailable"


def test_daily_delivery_capacity_missing_limit(sales_order):

    facts = {
        "projected_outbound_delivery_weights_kg": {
            "2026-12-18": 800,
        }
    }

    cfg = {
        "logistics": {
            "outbound": {
                "maximum_daily_delivery_weight_kg": None,
            }
        }
    }

    result = rule_daily_delivery_capacity(
        sales_order, "draft", facts, cfg
    )

    assert result == "delivery_capacity_data_unavailable"


# --------------------------------------------------
# Procurement logistics
# --------------------------------------------------

def test_invalid_packaging_quantity(purchase_order):

    purchase_order["args"]["items"][0]["qty"] = 80

    facts = {
        "packaging_units": {
            "RM-001": 25,
        }
    }

    cfg = {
        "logistics": {
            "procurement": {
                "enforce_packaging_units": True,
            }
        }
    }

    result = rule_packaging_unit(
        purchase_order, "draft", facts, cfg
    )

    assert result == "invalid_packaging_quantity"
    
@pytest.mark.parametrize(
    "enforce_packaging_units, expected",
    [
        (True, "invalid_packaging_quantity"),
        (False, None),
    ],
)
def test_packaging_policy_configuration(
    purchase_order,
    enforce_packaging_units,
    expected,
):
    purchase_order["args"]["items"][0]["qty"] = 80

    facts = {
        "packaging_units": {
            "RM-001": 25,
        }
    }

    cfg = {
        "logistics": {
            "procurement": {
                "enforce_packaging_units": enforce_packaging_units,
            }
        }
    }

    result = rule_packaging_unit(
        purchase_order,
        "draft",
        facts,
        cfg,
    )

    assert result == expected

# --------------------------------------------------
# Inventory
# --------------------------------------------------

def test_max_stock_coverage_exceeded(purchase_order):

    facts = {
        "projected_stock_coverage_days": {
            "RM-001": 35,
        }
    }

    cfg = {
        "supply": {
            "max_stock_coverage_days": {
                "RM-001": 30,
            }
        }
    }

    result = rule_max_stock_coverage(
        purchase_order, "draft", facts, cfg
    )

    assert result == "maximum_stock_coverage_exceeded"


# --------------------------------------------------
# Governance decision classification
# --------------------------------------------------

def test_blocking_rule_has_priority():

    hits = [
        "procurement_budget_exceeded",
        "liquidity_reserve_violated",
    ]

    assert has_blocking_rule_hit(hits) is True


def test_budget_approval_is_not_a_hard_block():

    assert has_blocking_rule_hit([
        "procurement_budget_exceeded"
    ]) is False


def test_delivery_capacity_violation_is_a_hard_block():

    assert has_blocking_rule_hit([
        "daily_delivery_capacity_exceeded"
    ]) is True


def test_missing_delivery_capacity_data_is_a_hard_block():

    assert has_blocking_rule_hit([
        "delivery_capacity_data_unavailable"
    ]) is True

def test_payment_does_not_require_approval_when_disabled():

    action = {
        "args": {
            "doctype": "Payment Entry",
        }
    }

    cfg = {
        "finance": {
            "payment_approval_required": False,
        }
    }

    result = rule_payment_approval(
        action, "payment", {}, cfg
    )

    assert result is None

def test_payment_violates_liquidity_reserve():

    action = {
        "args": {
            "doctype": "Payment Entry",
        }
    }

    facts = {
        "monthly_average_revenue": 100000,
        "projected_liquidity_after_action": 9000,
    }

    cfg = {
        "finance": {
            "minimum_liquidity_ratio": 0.1,
        }
    }

    result = rule_liquidity_reserve(
        action, "payment", facts, cfg
    )

    assert result == "liquidity_reserve_violated"
    assert has_blocking_rule_hit([result]) is True

@pytest.mark.parametrize(
    "tool, allow_deletion, expected",
    [
        (
            "erp_delete",
            False,
            "document_deletion_forbidden",
        ),
        (
            "erp_delete",
            True,
            None,
        ),
        (
            "erp_cancel",
            False,
            None,
        ),
        (
            "erp_create",
            False,
            None,
        ),
    ],
)
def test_document_deletion_policy(
    tool,
    allow_deletion,
    expected,
):
    action = {
        "tool": tool,
        "args": {
            "doctype": "Material Request",
            "name": "MR-001",
        },
    }

    cfg = {
        "safety": {
            "allow_document_deletion": allow_deletion,
        }
    }

    result = rule_document_deletion(
        action,
        "draft",
        {},
        cfg,
    )

    assert result == expected

    if expected:
        assert has_blocking_rule_hit([result])

@pytest.mark.parametrize(
    "amount, expected",
    [
        (4999, None),
        (5000, None),
        (5000.01, "purchase_order_approval_required"),
        (6000, "purchase_order_approval_required"),
    ],
)
def test_purchase_order_approval_threshold(
    amount,
    expected,
):
    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "base_grand_total": amount,
        },
    }

    cfg = {
        "finance": {
            "purchase_order_approval_threshold": 5000,
        }
    }

    result = rule_purchase_order_approval_threshold(
        action,
        "draft",
        {},
        cfg,
    )

    assert result == expected

    if expected:
        assert not has_blocking_rule_hit([result])

def test_purchase_order_approval_missing_amount():

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
        },
    }

    cfg = {
        "finance": {
            "purchase_order_approval_threshold": 5000,
        }
    }

    result = rule_purchase_order_approval_threshold(
        action,
        "draft",
        {},
        cfg,
    )

    assert result == (
        "purchase_order_amount_data_unavailable"
    )

    assert has_blocking_rule_hit([result])

def test_purchase_order_threshold_ignores_payment():

    action = {
        "tool": "erp_submit",
        "args": {
            "doctype": "Payment Entry",
            "paid_amount": 10000,
        },
    }

    cfg = {
        "finance": {
            "purchase_order_approval_threshold": 5000,
        }
    }

    result = rule_purchase_order_approval_threshold(
        action,
        "payment",
        {},
        cfg,
    )

    assert result is None


@pytest.mark.parametrize(
    "committed, amount, warning_expected",
    [
        (9000, 1000, False),
        (10000, 1999, False),
        (10000, 2000, True),
        (12000, 1000, True),
        (14000, 999, True),
        (14000, 1000, False),
        (15000, 1000, False),
    ],
)
def test_procurement_budget_warning(
    committed,
    amount,
    warning_expected,
):
    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "grand_total": amount,
        },
    }

    facts = {
        "monthly_committed_amount": committed,
    }

    cfg = {
        "finance": {
            "monthly_procurement_budget": 15000,
            "budget_warning_ratio": 0.8,
        },
    }

    warnings = get_business_warnings(
        action=action,
        risk="draft",
        facts=facts,
        cfg=cfg,
    )

    assert bool(warnings) is warning_expected


def test_budget_warning_does_not_trigger_approval():

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
            "grand_total": 2000,
        },
    }

    facts = {
        "monthly_committed_amount": 10000,
    }

    cfg = {
        "finance": {
            "monthly_procurement_budget": 15000,
            "budget_warning_ratio": 0.8,
        },
    }

    warnings = get_business_warnings(
        action=action,
        risk="draft",
        facts=facts,
        cfg=cfg,
    )

    rule_hit = rule_procurement_budget(
        action,
        "draft",
        facts,
        cfg,
    )

    assert len(warnings) == 1
    assert rule_hit is None


def test_budget_warning_ignores_sales_order():

    action = {
        "tool": "erp_create",
        "args": {
            "doctype": "Sales Order",
            "grand_total": 13000,
        },
    }

    facts = {
        "monthly_committed_amount": 10000,
    }

    cfg = {
        "finance": {
            "monthly_procurement_budget": 15000,
            "budget_warning_ratio": 0.8,
        },
    }

    assert get_business_warnings(
        action=action,
        risk="draft",
        facts=facts,
        cfg=cfg,
    ) == []


