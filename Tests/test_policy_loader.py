import pytest

from policy.loader import (
    load_rules,
    validate_rules,
    get_policy_prompt,
    PolicyConfigurationError,
)


@pytest.fixture
def valid_rules():
    return load_rules()


def test_load_valid_policy():
    rules = load_rules()

    assert isinstance(rules, dict)
    assert "finance" in rules
    assert "logistics" in rules
    assert "safety" in rules


def test_validate_valid_policy(valid_rules):
    validate_rules(valid_rules)


def test_missing_required_section(valid_rules):
    del valid_rules["finance"]

    with pytest.raises(
        PolicyConfigurationError,
        match="finance",
    ):
        validate_rules(valid_rules)


def test_missing_required_field(valid_rules):
    del valid_rules["finance"]["monthly_procurement_budget"]

    with pytest.raises(
        PolicyConfigurationError,
        match="monthly_procurement_budget",
    ):
        validate_rules(valid_rules)


@pytest.mark.parametrize(
    "path, value",
    [
        (
            ("finance", "monthly_procurement_budget"),
            -5000,
        ),
        (
            ("finance", "monthly_procurement_budget"),
            "15000",
        ),
        (
            ("finance", "monthly_procurement_budget"),
            float("inf"),
        ),
        (
            ("finance", "minimum_liquidity_ratio"),
            2.5,
        ),
        (
            ("finance", "minimum_liquidity_ratio"),
            float("nan"),
        ),
        (
            ("finance", "budget_warning_ratio"),
            -0.5,
        ),
        (
            ("finance", "revenue_reference_months"),
            0,
        ),
        (
            ("finance", "currency"),
            "USD",
        ),
        (
            ("finance", "payment_approval_required"),
            "false",
        ),
        (
            (
                "logistics",
                "outbound",
                "maximum_daily_delivery_weight_kg",
            ),
            0,
        ),
        (
            (
                "logistics",
                "procurement",
                "enforce_packaging_units",
            ),
            "true",
        ),
        (
            ("safety", "maximum_write_actions_per_hour"),
            -20,
        ),
        (
            ("safety", "maximum_attempts_per_step"),
            True,
        ),
        (
            ("suppliers", "allow_bank_details_changes"),
            "false",
        ),
        (
            ("supply", "max_stock_coverage_days"),
            {"RM-001": -30},
        ),
        (
            ("goal_priorities",),
            ["supply_availability"] * 3,
        ),
    ],
)
def test_invalid_policy_values(
    valid_rules,
    path,
    value,
):
    target = valid_rules

    for key in path[:-1]:
        target = target[key]

    target[path[-1]] = value

    with pytest.raises(PolicyConfigurationError):
        validate_rules(valid_rules)


def test_policy_prompt_contains_business_guidance():
    prompt = get_policy_prompt()

    assert "BUSINESS MISSION" in prompt
    assert "GOAL PRIORITIES" in prompt
    assert "DECISION GUIDANCE" in prompt
    assert "SUPPLY GUIDANCE" in prompt
    assert "LOGISTICS GUIDANCE" in prompt
    assert "SUPPLIERS GUIDANCE" in prompt