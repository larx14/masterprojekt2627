import pytest

from Governance.policy import decide


@pytest.fixture
def scored_action():
    return {
        "conf_consistency": 1.0,
        "n": 5,
        "n_clusters": 1,
        "winner_key": "valid_action",
        "tie": False,
    }


@pytest.fixture
def governance_config():
    return {
        "thresholds": {
            "read": 0.0,
            "draft": 0.6,
            "submit": 0.8,
            "payment": 1.01,
        },
        "sampling": {
            "n_max": 10,
        },
        "payment": {
            "escalate_on_l3": False ,
        },
    }


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_hard_constraint_blocks_every_autonomy_level(
    scored_action,
    governance_config,
    level,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="draft",
        rule_hits=["daily_delivery_capacity_exceeded"],
        level=level,
        cfg=governance_config,
    )

    assert decision == "blocked"


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_budget_violation_requires_approval(
    scored_action,
    governance_config,
    level,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="draft",
        rule_hits=["procurement_budget_exceeded"],
        level=level,
        cfg=governance_config,
    )

    assert decision == "escalate"


def test_blocking_rule_overrides_approval_rule(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="draft",
        rule_hits=[
            "procurement_budget_exceeded",
            "liquidity_reserve_violated",
        ],
        level="L3",
        cfg=governance_config,
    )

    assert decision == "blocked"


def test_missing_business_data_blocks_action(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="draft",
        rule_hits=["delivery_capacity_data_unavailable"],
        level="L3",
        cfg=governance_config,
    )

    assert decision == "blocked"


def test_read_only_action_is_allowed(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="read",
        rule_hits=[],
        level="L1",
        cfg=governance_config,
    )

    assert decision == "auto"


def test_compliant_action_is_allowed_on_l3(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="draft",
        rule_hits=[],
        level="L3",
        cfg=governance_config,
    )

    assert decision == "auto"


def test_compliant_payment_is_allowed_on_l3(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="payment",
        rule_hits=[],
        level="L3",
        cfg=governance_config,
    )

    assert decision == "auto"


def test_payment_with_hard_rule_violation_is_blocked_on_l3(
    scored_action,
    governance_config,
):
    decision, reason, threshold = decide(
        scored=scored_action,
        risk="payment",
        rule_hits=["liquidity_reserve_violated"],
        level="L3",
        cfg=governance_config,
    )

    assert decision == "blocked"