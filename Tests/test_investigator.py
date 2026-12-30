"""
Investigator (first understand the situation, then plan) and the
playbook deviation (Planner/Replanner field, Governance rule off_playbook).
"""

from copy import deepcopy

import pytest

from Agent.models import InvestigationStep, Plan, PlanStep, Situation
from Agent.nodes import investigator_node
from Agent.nodes.governance_gate_node import governance_gate
from Agent.nodes.planner_node import playbook_fit_of
from Agent.tools.register_tools import create_tool_registry
from Mail import mail_store

pytestmark = pytest.mark.usefixtures(
    "legacy_workflow_config"
)


class ScriptedLLM:
    """Returns the prepared answers one after another and keeps the prompts."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    def with_structured_output(self, model, method=None, include_raw=False):
        return self

    def invoke(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {"parsed": answer, "parsing_error": None}


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setenv("INVESTIGATOR", "on")


def _state():
    registry = create_tool_registry()
    return {
        "instruction": "📩 Neue E-Mail von info@mill.de (Mail-ID 1): „Teillieferung“",
        "process_id": "p-1",
        "available_tools": registry.get_specs(),
    }, registry.get_executors()


def finish(summary="Teillieferung: nur 300 von 500 kg", exception=True):
    return InvestigationStep(thought="enough", action="finish", situation=Situation(
        summary=summary, findings=["Mail 1: nur 300 kg"], is_exception=exception,
        options=["Rest bei Lieferant B bestellen", "auf Restmenge warten"]))


def test_off_switch_returns_no_situation():
    state, registry = _state()
    assert investigator_node.investigator(state, registry=registry) == {"situation": {}}   # conftest: off


def test_reads_with_tools_then_finishes(on, monkeypatch):
    mail_store.get_backend().add({"message_id": "<m1>", "sender": "info@mill.de", "subject": "Teillieferung",
                                  "body": "Wir liefern nur 300 kg.", "status": "delivered", "process_id": "p-1"})
    llm = ScriptedLLM([
        InvestigationStep(thought="read the mail", action="tool", tool="mail_read", args={"mail_id": "1"}),
        finish(),
    ])
    monkeypatch.setattr(investigator_node, "llm", llm)
    state, registry = _state()

    result = investigator_node.investigator(state, registry=registry)

    assert result["situation"]["is_exception"] is True
    event = result["history"][0]
    assert event["event"] == "investigation"
    assert event["steps"][0]["tool"] == "mail_read" and event["steps"][0]["ok"] is True
    assert "Wir liefern nur 300 kg." in llm.prompts[1]                 # the result was observed

    # only read-only tools are offered: no drafts, notes, follow-ups, no ERPNext writes
    offered = llm.prompts[0]
    for name in ("mail_draft", "note_write", "followup_create", "erp_create", "erp_update_order"):
        assert f'"name": "{name}"' not in offered
    assert '"name": "mail_search"' in offered


def test_write_tools_and_bad_arguments_are_refused(on, monkeypatch):
    llm = ScriptedLLM([
        InvestigationStep(thought="order now", action="tool", tool="erp_create", args={"doctype": "x"}),
        InvestigationStep(thought="search", action="tool", tool="mail_search", args={"query": "Mehl"}),
        finish(exception=False),
    ])
    monkeypatch.setattr(investigator_node, "llm", llm)
    state, registry = _state()

    steps = investigator_node.investigator(state, registry=registry)["history"][0]["steps"]
    assert [s["ok"] for s in steps] == [False, False]
    assert "not one of the read-only tools" in llm.prompts[1]
    assert "Missing required argument 'sender'" in llm.prompts[2]


def test_step_limit_forces_a_finish(on, monkeypatch):
    monkeypatch.setenv("INVESTIGATOR_MAX_STEPS", "2")
    search = InvestigationStep(thought="search", action="tool", tool="mail_search",
                               args={"query": "", "sender": "", "days": 30})
    llm = ScriptedLLM([search, search, search])            # never finishes by itself
    monkeypatch.setattr(investigator_node, "llm", llm)
    state, registry = _state()

    result = investigator_node.investigator(state, registry=registry)
    assert len(llm.prompts) == 3 and "LAST step" in llm.prompts[2]
    assert (
        result["situation"]["summary"]
        == "Incomplete investigation: search"
    )
    assert result["situation"]["open_questions"]

    assert any(
        "did not produce a structured situation" in question
        for question in result["situation"]["open_questions"]
    )

def test_llm_failure_plans_without_situation(on, monkeypatch):
    monkeypatch.setattr(investigator_node, "llm", ScriptedLLM([RuntimeError("timeout")]))
    state, registry = _state()
    result = investigator_node.investigator(state, registry=registry)
    assert result["situation"] == {} and result["history"][0]["event"] == "investigation_failed"


# ------------------------------------------------------------ playbook deviation

def _plan(fit="standard", off=False, reason=""):
    step = PlanStep(id="s1", tool="erp_create", description="Order the rest at supplier B",
                    reason="partial delivery", off_playbook=off)
    return Plan(goal="g", steps=[step], playbook_fit=fit, deviation_reason=reason)


def test_marked_step_makes_the_plan_a_deviation():
    assert playbook_fit_of(_plan()) == ("standard", "")
    assert playbook_fit_of(_plan(off=True)) == ("deviation", "Steps outside the playbook.")
    assert playbook_fit_of(_plan("deviation", True, "Teillieferung")) == ("deviation", "Teillieferung")


TOOLS = [{"name": "erp_create", "risk": "draft", "parameters": {"doctype": "str", "data": "dict"},
          "result_fields": {"name": "str"}}]
CANDIDATE = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {"supplier": "B"}},
             "missing_info": [], "valid": True, "errors": [], "reason": "", "confidence": 0.9,
             "model": "deepseek"}


def _gate_state(off_playbook, level="L3"):
    return {
        "instruction": "x", "available_tools": TOOLS, "plan_valid": True, "current_step": 0,
        "autonomy_level": level, "step_results": {}, "playbook_fit": "deviation" if off_playbook else "standard",
        "plan": [{"id": "s1", "tool": "erp_create", "description": "Order the rest at supplier B",
                  "status": "pending", "off_playbook": off_playbook}],
        "candidates": [deepcopy(CANDIDATE) for _ in range(5)],
    }


def test_step_outside_the_playbook_needs_approval_on_l2():
    gated = governance_gate(_gate_state(off_playbook=True, level="L2"))
    assert gated["governance"]["decision"] == "escalate", {
    "rule_hits": gated["governance"].get("rule_hits"),
    "rule_details": gated["governance"].get("rule_details"),
    "rule_data_error": gated["governance"].get("rule_data_error"),
    "reason": gated["governance"].get("reason"),
}
    assert "off_playbook" in gated["governance"]["rule_hits"]
    assert gated["governance"]["off_playbook"] is True and gated["governance"]["playbook_fit"] == "deviation"

    normal = governance_gate(_gate_state(off_playbook=False, level="L2"))
    assert normal["governance"]["decision"] == "auto"


def test_l3_solves_exceptions_itself():
    """config: escalate_off_playbook [L1, L2] -> on L3 the step runs by confidence."""
    gated = governance_gate(_gate_state(off_playbook=True, level="L3"))
    assert gated["governance"]["decision"] == "auto"
    assert "off_playbook" not in gated["governance"]["rule_hits"]
    assert gated["governance"]["off_playbook"] is True        # still logged for the evaluation


def test_off_playbook_rule_can_be_switched_off(monkeypatch):
    import Agent.nodes.governance_gate_node as gate_node
    from Governance.config import get_config
    cfg = deepcopy(get_config())
    cfg["rules"]["escalate_off_playbook"] = False
    monkeypatch.setattr(gate_node, "get_config", lambda: cfg)
    assert governance_gate(_gate_state(off_playbook=True))["governance"]["decision"] == "auto"


# ------------------------------------------------------------ whole graph

def test_graph_investigates_plans_a_deviation_and_asks_for_approval(on, monkeypatch):
    """E-mail about a partial delivery -> investigator reads it -> the planner
    sees the Lagebild and marks its own step -> on L2 a human approves it."""

    from langgraph.checkpoint.memory import MemorySaver
    from Agent.graph import build_planning_graph
    from Agent.models import PreparedAction
    from Agent.nodes import action_preparer_node, planner_node, responder_node

    mail_store.get_backend().add({"message_id": "<m1>", "sender": "info@mill.de", "subject": "Teillieferung",
                                  "body": "Wir liefern nur 300 von 500 kg.", "status": "delivered"})
    monkeypatch.setattr(investigator_node, "llm", ScriptedLLM([
        InvestigationStep(thought="read", action="tool", tool="mail_read", args={"mail_id": "1"}),
        finish(),
    ]))

    planner_prompts = []

    class Planner:
        def with_structured_output(self, *a, **k):
            return self

        def invoke(self, prompt):
            planner_prompts.append(prompt)
            step = PlanStep(id="s1", tool="erp_create", description="Order the remaining 200 kg at supplier B",
                            reason="partial delivery", off_playbook=True)
            return {"parsed": Plan(goal="Bakery keeps producing", steps=[step], playbook_fit="deviation",
                                   deviation_reason="Partial delivery, the playbook has no rule for it"),
                    "parsing_error": None}

    class Preparer:
        def with_structured_output(self, *a, **k):
            return self

        def batch(self, prompts, return_exceptions=False):
            action = PreparedAction(tool="erp_create", args={"doctype": "Purchase Order",
                                    "data": {"supplier": "Supplier B", "items": [{"item_code": "RM-001", "qty": 200, "rate": 0.85}]}},
                                    reason="rest", confidence=0.9)
            return [{"parsed": action, "parsing_error": None} for _ in prompts]

    monkeypatch.setattr(planner_node, "llm", Planner())
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: Preparer())
    monkeypatch.setattr(responder_node, "llm", type("R", (), {"invoke": lambda self, p: type("A", (), {"content": "ok"})()})())

    written = []
    registry = create_tool_registry().get_executors()
    registry["erp_create"] = type("T", (), {"invoke": lambda self, args: written.append(args) or {}})()
    graph = build_planning_graph(checkpointer=MemorySaver(), registry=registry)

    payload = None
    config = {"configurable": {"thread_id": "t-dev"}, "recursion_limit": 100}
    for _, chunk in graph.stream({"instruction": "📩 Neue E-Mail (Mail-ID 1): Teillieferung",
                                  "available_tools": create_tool_registry().get_specs(),
                                  "autonomy_level": "L2", "process_id": None, "current_step": 0,
                                  "step_results": {}, "history": []},
                                 config=config, stream_mode=["updates"]):
        if "__interrupt__" in chunk:
            payload = chunk["__interrupt__"][0].value

    state = graph.get_state(config).values
    assert "Teillieferung: nur 300 von 500 kg" in planner_prompts[0]        # Lagebild reached the planner
    assert state["playbook_fit"] == "deviation"
    assert payload is not None and "off_playbook" in payload["rule_hits"]   # approval on L2
    assert written == []                                                      # nothing ordered yet
    events = [h["event"] for h in state["history"]]
    assert events[:2] == ["investigation", "plan_created"]

def test_fallback_preserves_inventory_metadata():
    """Preserve relevant inventory data beyond 300 characters."""

    from Agent.nodes.investigator_node import (
        _fallback_situation,
        _short,
    )

    result = {
        "description": "x" * 400,
        "item_code": "RM-002",
        "lead_time_days": 19,
        "max_stock_coverage_days": 30,
        "forecast_week_start": "2026-12-28",
    }

    observations = [
        {
            "tool": "erp_inventory_goal",
            "args": {
                "company": "Masterprojekt",
                "item_code": "RM-002",
            },
            "ok": True,
            "result": _short(result),
        }
    ]

    situation = _fallback_situation(
        observations,
        "Investigation reached its step limit.",
    )

    finding = situation["findings"][0]

    assert '"lead_time_days": 19' in finding
    assert '"max_stock_coverage_days": 30' in finding
    assert '"forecast_week_start": "2026-12-28"' in finding