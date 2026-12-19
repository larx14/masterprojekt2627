from copy import deepcopy

import pytest

from unittest.mock import Mock
 
from Agent.nodes import governance_gate_node as gate_node
from Agent.nodes import executor_node
from Governance import rule_context, decision_log
from Governance.config import get_config
from Governance.rule_context import StaticSource
from policy.loader import PolicyConfigurationError
from Agent.nodes.human_review_node import validate_answer


@pytest.fixture
def governance_config():
    cfg = get_config()

    cfg["business_policy_enabled"] = True

    # Isolate the new business rules.
    cfg["rules"] = {}

    return cfg


@pytest.fixture
def sales_source(monkeypatch):

    source = StaticSource(
        sales_orders=[],
        weights={
            "FG-001": 1,
        },
    )

    monkeypatch.setattr(
        rule_context,
        "_source",
        source,
    )

    monkeypatch.setattr(
        decision_log,
        "write",
        lambda record: "test-log-id",
    )

    return source


@pytest.fixture
def sales_state():

    candidate = {
        "tool": "erp_create",
        "args": {
            "doctype": "Sales Order",
            "data": {
                "company": "Test Company",
                "delivery_date": "2026-12-18",
                "items": [
                    {
                        "item_code": "FG-001",
                        "qty": 801,
                        "conversion_factor": 1,
                        "rate": 2,
                    }
                ],
            },
        },
        "confidence": 0.99,
    }

    return {
        "candidates": [
            deepcopy(candidate) for _ in range(5)
        ],
        "autonomy_level": "L3",
        "available_tools": [
            {
                "name": "erp_create",
                "risk": "draft",
            }
        ],
        "current_step": 0,
        "plan": [
            {
                "id": "step_1",
                "description": "Create a sales order.",
            }
        ],
    }

@pytest.mark.parametrize(
    "level",
    ["L1", "L2", "L3"],
)
def test_business_gate_blocks_hard_rule_violation(
    governance_config,
    sales_source,
    sales_state,
    level,
):
    sales_state["autonomy_level"] = level

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "blocked"
    assert result["prepared_action"] == {}

    assert (
        "daily_delivery_capacity_exceeded"
        in result["governance"]["rule_hits"]
    )

    assert result["governance"]["options"] == []

    # Blocked on every level; on L3 the Replanner looks for a compliant
    # alternative (config.yaml replan_on_blocked), the rule still applies.
    assert (
        gate_node.route_after_governance(result)
        == ("replan" if level == "L3" else "stop")
    )


def test_business_gate_allows_compliant_action(
    governance_config,
    sales_source,
    sales_state,
):
    for candidate in sales_state["candidates"]:
        candidate["args"]["data"]["items"][0][
            "qty"
        ] = 800

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "auto"
    assert result["prepared_action"]

    assert result["governance"]["rule_hits"] == []

    assert (
        gate_node.route_after_governance(result)
        == "execute"
    )

def test_business_gate_blocks_missing_data(
    governance_config,
    sales_source,
    sales_state,
):
    sales_source.weights = {}

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "blocked"
    assert result["prepared_action"] == {}

    assert (
        "business_rule_data_unavailable"
        in result["governance"]["rule_hits"]
    )

def test_business_gate_blocks_invalid_policy(
    governance_config,
    sales_source,
    sales_state,
    monkeypatch,
):
    def invalid_policy():
        raise PolicyConfigurationError(
            "Invalid policy configuration."
        )

    monkeypatch.setattr(
        gate_node,
        "load_rules",
        invalid_policy,
    )

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "blocked"
    assert result["prepared_action"] == {}

    assert (
        "business_policy_unavailable"
        in result["governance"]["rule_hits"]
    )

def test_business_gate_preserves_legacy_behaviour(
    governance_config,
    sales_source,
    sales_state,
):
    governance_config["business_policy_enabled"] = False

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "auto"

    assert "item_weights" not in sales_source.calls

def test_business_gate_rechecks_unchanged_draft(
    governance_config,
    sales_source,
    sales_state,
):
    document = deepcopy(
        sales_state["candidates"][0]["args"]["data"]
    )

    document["name"] = "SO-TEST-001"
    document["docstatus"] = 0

    sales_source.documents[
        ("Sales Order", "SO-TEST-001")
    ] = document

    sales_state["step_results"] = {
        "previous_create": {
            "status": "completed",
            "result": {
                "created": True,
                "doctype": "Sales Order",
                "name": "SO-TEST-001",
                "data": deepcopy(document),
            },
        },
    }

    candidate = {
        "tool": "erp_submit",
        "args": {
            "doctype": "Sales Order",
            "name": "SO-TEST-001",
        },
        "confidence": 0.99,
    }

    sales_state["candidates"] = [
        deepcopy(candidate) for _ in range(5)
    ]

    sales_state["available_tools"] = [
        {
            "name": "erp_submit",
            "risk": "submit",
        },
    ]

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["governance"][
        "rules_checked_at_creation"
    ] is True

    assert result["status"] == "blocked"

    assert (
        "daily_delivery_capacity_exceeded"
        in result["governance"]["rule_hits"]
    )

    assert result["prepared_action"] == {}

@pytest.fixture
def execution_registry():

    tool = Mock()

    tool.invoke.return_value = {
        "name": "SO-TEST-001",
        "docstatus": 0,
    }

    return {
        "erp_create": tool,
    }

def make_execution_state(
    sales_state,
    quantity,
    authorization,
):
    state = deepcopy(sales_state)

    action = {
        "step_id": "step_1",
        "tool": "erp_create",
        "args": deepcopy(
            state["candidates"][0]["args"]
        ),
    }

    action["args"]["data"]["items"][0]["qty"] = quantity

    state["plan_valid"] = True
    state["plan"][0]["tool"] = "erp_create"
    state["plan"][0]["status"] = "pending"
    state["prepared_action"] = action
    state["step_results"] = {}

    state["available_tools"] = [
        {
            "name": "erp_create",
            "risk": "draft",
            "result_fields": {
                "name": "str",
                "docstatus": "int",
            },
        },
    ]

    state["status"] = (
        "auto" if authorization == "auto"
        else "approved"
    )

    state["governance"] = {
        "decision": (
            "auto" if authorization == "auto"
            else "escalate"
        ),
        "human_action": authorization,
        "proposal": deepcopy(action),
        "final_action": deepcopy(action),
        "rule_hits": [],
        "options": [
            {
                "executable": True,
                "action": deepcopy(action),
            }
        ],
    }

    return state

@pytest.mark.parametrize(
    "authorization",
    ["auto", "approve", "select", "edit"],
)
def test_executor_blocks_business_rule_violation(
    governance_config,
    sales_source,
    sales_state,
    execution_registry,
    monkeypatch,
    authorization,
):
    monkeypatch.setattr(
        executor_node,
        "get_config",
        lambda: governance_config,
    )

    state = make_execution_state(
        sales_state,
        quantity=801,
        authorization=authorization,
    )

    result = executor_node.executor(
        state,
        registry=execution_registry,
    )

    assert result["status"] == "execution_blocked"

    assert (
        "daily_delivery_capacity_exceeded"
        in result["execution_error"]
    )

    execution_registry[
        "erp_create"
    ].invoke.assert_not_called()

def test_executor_allows_compliant_business_action(
    governance_config,
    sales_source,
    sales_state,
    execution_registry,
    monkeypatch,
):
    monkeypatch.setattr(
        executor_node,
        "get_config",
        lambda: governance_config,
    )

    state = make_execution_state(
        sales_state,
        quantity=800,
        authorization="auto",
    )

    result = executor_node.executor(
        state,
        registry=execution_registry,
    )

    assert result["status"] == "execution_succeeded"

    execution_registry[
        "erp_create"
    ].invoke.assert_called_once()

def test_executor_rechecks_changed_business_facts(
    governance_config,
    sales_source,
    sales_state,
    execution_registry,
    monkeypatch,
):
    monkeypatch.setattr(
        executor_node,
        "get_config",
        lambda: governance_config,
    )

    state = make_execution_state(
        sales_state,
        quantity=800,
        authorization="auto",
    )

    # Another sales order was registered in the meantime.
    sales_source.sales_orders = [
        {
            "name": "SO-OTHER",
            "company": "Test Company",
            "docstatus": 1,
            "status": "To Deliver and Bill",
            "delivery_date": "2026-12-18",
            "items": [
                {
                    "item_code": "FG-001",
                    "qty": 1,
                    "delivered_qty": 0,
                    "conversion_factor": 1,
                }
            ],
        }
    ]

    result = executor_node.executor(
        state,
        registry=execution_registry,
    )

    assert result["status"] == "execution_blocked"

    execution_registry[
        "erp_create"
    ].invoke.assert_not_called()

@pytest.mark.parametrize(
    "answer",
    [
        {"action": "approve"},
        {"action": "select", "index": 0},
        {"action": "edit", "args": {}},
    ],
)
def test_human_review_cannot_override_hard_rule(
    answer,
):
    governance = {
        "decision": "blocked",
        "rule_hits": [
            "daily_delivery_capacity_exceeded",
        ],
    }

    error = validate_answer(
        answer,
        governance,
    )

    assert error is not None

@pytest.mark.parametrize(
    "doctype",
    [
        "Purchase Order",
        "Sales Order",
    ],
)
def test_order_cancellation_gate(
    governance_config,
    sales_source,
    sales_state,
    doctype,
):

    candidate = {
        "tool": "erp_cancel",
        "args": {
            "doctype": doctype,
            "name": "ORDER-001",
            "reason": "Order is no longer required.",
        },
        "confidence": 0.99,
    }

    sales_state["candidates"] = [
        deepcopy(candidate) for _ in range(5)
    ]

    sales_state["available_tools"] = [
        {
            "name": "erp_cancel",
            "risk": "submit",
        }
    ]

    sales_state["autonomy_level"] = "L3"

    result = gate_node.governance_gate(
        state=sales_state,
        cfg=governance_config,
    )

    assert result["status"] == "escalate"

    assert result["governance"]["rule_hits"] == [
        "cancel_document",
    ]

    assert result["prepared_action"] == {}

    assert (
        gate_node.route_after_governance(result)
        == "review"
    )

@pytest.mark.parametrize(
    "approved",
    [False, True],
)
def test_order_cancellation_executor(
    governance_config,
    sales_source,
    sales_state,
    monkeypatch,
    approved,
):

    monkeypatch.setattr(
        executor_node,
        "get_config",
        lambda: governance_config,
    )

    action = {
        "step_id": "step_1",
        "tool": "erp_cancel",
        "args": {
            "doctype": "Purchase Order",
            "name": "PO-001",
            "reason": "Order is no longer required.",
        },
    }

    state = deepcopy(sales_state)

    state["plan_valid"] = True
    state["step_results"] = {}
    state["prepared_action"] = action

    state["plan"][0]["tool"] = "erp_cancel"
    state["plan"][0]["status"] = "pending"

    state["available_tools"] = [
        {
            "name": "erp_cancel",
            "risk": "submit",
            "result_fields": {
                "cancelled": "bool",
                "name": "str",
                "docstatus": "int",
            },
        }
    ]

    state["status"] = (
        "approved" if approved else "auto"
    )

    state["governance"] = {
        "decision": "escalate" if approved else "auto",
        "human_action": "approve" if approved else None,
        "proposal": deepcopy(action),
        "final_action": deepcopy(action),
        "rule_hits": (
            ["cancel_document"] if approved else []
        ),
    }

    tool = Mock()

    tool.invoke.return_value = {
        "cancelled": True,
        "name": "PO-001",
        "docstatus": 2,
    }

    registry = {
        "erp_cancel": tool,
    }

    result = executor_node.executor(
        state,
        registry=registry,
    )

    if approved:

        assert result["status"] == "execution_succeeded"

        tool.invoke.assert_called_once_with(
            action["args"]
        )

    else:

        assert result["status"] == "execution_blocked"

        tool.invoke.assert_not_called()




