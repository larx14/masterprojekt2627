"""
L3: a blocked action (non-overridable business policy, e.g. delivery
capacity) goes to the Replanner, which looks for a compliant alternative,
instead of ending the run. The policy itself still applies to the new plan.
"""

from Agent.graph import build_planning_graph
from Agent.models import Plan, PlanStep
from Agent.nodes import governance_gate_node, replanner_node
from Agent.nodes.governance_gate_node import replan_on_blocked, route_after_governance
from Agent.nodes.replanner_node import fallback_reasons
from Tests.mock_tools import MOCK_TOOLS

CFG = {"replan_on_blocked": ["L3"]}


def _blocked(level="L3", replan_count=0):
    return {
        "status": "blocked",
        "replan_count": replan_count,
        "autonomy_level": level,
        "governance": {
            "autonomy_level": level,
            "decision": "blocked",
            "rule_hits": ["daily_delivery_capacity_exceeded"],
            "reason": "Business constraints violated: daily_delivery_capacity_exceeded.",
            "rule_details": {"daily_delivery_capacity_exceeded": {"2026-12-30": 950, "maximum": 800}},
            "proposal": {"tool": "erp_create", "args": {"doctype": "Sales Order",
                                                       "data": {"delivery_date": "2026-12-30"}}},
        },
    }


def test_blocked_on_l3_goes_to_the_replanner(monkeypatch):
    monkeypatch.setattr("Governance.config.get_config", lambda *a, **k: CFG)
    assert replan_on_blocked(_blocked("L3"), CFG) is True
    assert route_after_governance(_blocked("L3")) == "replan"


def test_blocked_on_l1_l2_still_ends_the_run(monkeypatch):
    monkeypatch.setattr("Governance.config.get_config", lambda *a, **k: CFG)
    assert route_after_governance(_blocked("L2")) == "stop"
    assert route_after_governance(_blocked("L1")) == "stop"


def test_replan_limit_ends_the_run(monkeypatch):
    monkeypatch.setattr("Governance.config.get_config", lambda *a, **k: CFG)
    state = _blocked("L3", replan_count=replanner_node.MAX_REPLANS)
    assert route_after_governance(state) == "stop"


def test_configurable_levels():
    assert replan_on_blocked(_blocked("L3"), {"replan_on_blocked": []}) is False
    assert replan_on_blocked(_blocked("L2"), {"replan_on_blocked": True}) is True
    assert replan_on_blocked(_blocked("L3"), {}) is True            # default: L3
    assert replan_on_blocked({**_blocked("L3"), "status": "escalate"}, CFG) is False


def test_the_replanner_gets_the_policy_as_reason():
    reason = " ".join(fallback_reasons(_blocked()))
    assert "daily_delivery_capacity_exceeded" in reason
    assert "NOT executed" in reason and "compliant alternative" in reason
    assert "2026-12-30" in reason                                   # details and the blocked action
    assert fallback_reasons({**_blocked(), "status": "auto"}) == []


class CapturingLLM:
    """Replanner LLM: remembers the prompt, returns an alternative plan."""

    def __init__(self, plan):
        self.plan, self.prompts = plan, []

    def with_structured_output(self, *args, **kwargs):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return {"parsed": self.plan, "raw": None, "parsing_error": None}


def test_replanner_plans_a_compliant_alternative(monkeypatch):
    alternative = Plan(goal="Deliver the order of Grugapark Bistro", steps=[PlanStep(
        id="s1b", tool="erp_create", description="Create the Sales Order for 31.12. (free capacity)",
        reason="30.12. is full", depends_on=[], execution_condition=None)])
    llm = CapturingLLM(alternative)
    monkeypatch.setattr(replanner_node, "llm", llm)

    state = {
        **_blocked(),
        "instruction": "Order of Grugapark Bistro, delivery 30.12.",
        "plan": [{"id": "s1", "tool": "erp_create", "description": "Create the Sales Order for 30.12.",
                  "depends_on": [], "execution_condition": None, "status": "pending"}],
        "current_step": 0,
        "step_results": {},
        "available_tools": MOCK_TOOLS,
    }
    result = replanner_node.replanner(state)

    assert result["status"] == "planned" and result["replan_count"] == 1
    assert [s["tool"] for s in result["plan"]] == ["erp_create"]
    assert "daily_delivery_capacity_exceeded" in llm.prompts[0]


def test_graph_has_the_replan_edge():
    graph = build_planning_graph()
    edges = {(e.source, e.target) for e in graph.get_graph().edges}
    assert ("governance_gate", "replanner") in edges
    assert governance_gate_node.route_after_governance.__annotations__["return"]
