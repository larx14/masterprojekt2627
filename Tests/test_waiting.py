"""
Waiting points before the goods receipt and the invoice.

Unit tests for Agent/waiting.py and an end-to-end run through the real
graph (build_planning_graph) with an in-memory checkpointer, mocked LLM
nodes and mocked ERPNext tools. The run pauses twice and continues with
the chat answers, exactly like services/agent_service.py does it.

Start: python -m pytest Tests/test_waiting.py
"""

import json
import re
from copy import deepcopy

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from Agent.graph import build_planning_graph
from Agent.models import Plan, PlanStep, PreparedAction
from Agent.nodes import action_preparer_node, evaluator_node, planner_node, responder_node
from Agent.nodes.event_wait_node import event_wait, route_after_wait
from Agent.playbooks import get_playbook
from Agent.tools.register_tools import create_tool_registry
from Agent.waiting import format_wait, parse_wait_answer, stage_to_wait_for, wait_payload


TOOLS = create_tool_registry().get_specs()
P2P = get_playbook("purchase_to_pay")


# ------------------------------------------------------------ answers

@pytest.mark.parametrize("text, expected", [
    ("hab ich erhalten", "confirmed"),
    ("Ware ist angekommen, nur 18 kg", "confirmed"),
    ("received", "confirmed"),
    ("Rechnung liegt vor, Nummer KF-INV-4300", "confirmed"),
    ("ja", "confirmed"),
    ("noch nicht", "not_yet"),
    ("not yet", "not_yet"),
    ("nein", "not_yet"),
    ("kein Problem, ist da", "confirmed"),
    ("abbrechen", "cancel"),
    ("stop, nicht mehr bestellen", "cancel"),
    ("wie ist das Wetter?", "unclear"),
    ({"text": "erhalten"}, "confirmed"),
    ("Goods received", "confirmed"),       # button
    ("Invoice received", "confirmed"),     # button
    ("cancel", "cancel"),                  # button
])
def test_parse_wait_answer(text, expected):
    assert parse_wait_answer(text) == expected


# ------------------------------------------------------------ when to wait

def _step(step_id, tool, description, stage=None):
    return {"id": step_id, "tool": tool, "description": description, "stage": stage,
            "depends_on": [], "execution_condition": None, "reason": "", "status": "pending"}


PLAN = [
    _step("s1", "erp_submit", "Submit the Purchase Order", "order"),
    _step("s2", "erp_search", "Look up the open Purchase Receipts", "goods_receipt"),
    _step("s3", "erp_create", "Create the Purchase Receipt from the Purchase Order", "goods_receipt"),
]


def _state(**extra):
    return {"plan": deepcopy(PLAN), "available_tools": TOOLS, "step_results": {}, **extra}


def test_waits_before_the_first_write_of_a_waiting_stage():
    state = _state(step_results={"s1": {"status": "completed", "result": {}}})
    assert stage_to_wait_for(state, PLAN[2], P2P)["id"] == "goods_receipt"


def test_lookups_run_before_the_event():
    state = _state(step_results={"s1": {"status": "completed", "result": {}}})
    assert stage_to_wait_for(state, PLAN[1], P2P) is None


def test_no_wait_if_the_run_starts_with_this_stage():
    # "The invoice is here, book it": the message is the confirmation.
    invoice = _step("i1", "erp_create", "Create the Purchase Invoice", "invoice")
    assert stage_to_wait_for(_state(plan=[invoice]), invoice, P2P) is None


def test_warehouse_stage_waits_also_at_the_start_of_a_run():
    """'Continue with the goods receipt' in the chat must not book it without
    the warehouse: only the warehouse report itself starts that stage."""
    assert stage_to_wait_for(_state(), PLAN[2], P2P)["id"] == "goods_receipt"
    from services.trigger_context import build_trigger_context
    report = build_trigger_context("web", event_type="goods_received", event_id="warehouse-event:1:PO",
                                   channel="warehouse_portal", actor_role="warehouse_employee")
    state = _state(trigger_context=report.model_dump(mode="json"))
    assert stage_to_wait_for(state, PLAN[2], P2P) is None
    # a warehouse report about the other direction does not count
    other = {**report.model_dump(mode="json"), "event_type": "goods_delivered"}
    assert stage_to_wait_for(_state(trigger_context=other), PLAN[2], P2P)["id"] == "goods_receipt"


def test_no_second_wait_for_a_confirmed_stage():
    state = _state(step_results={"s1": {"status": "completed", "result": {}}},
                   waited_stages=["goods_receipt"])
    assert stage_to_wait_for(state, PLAN[2], P2P) is None


def test_no_wait_without_playbook_or_for_stages_without_event():
    state = _state(step_results={"s1": {"status": "completed", "result": {}}})
    assert stage_to_wait_for(state, PLAN[2], None) is None
    assert stage_to_wait_for(state, _step("x", "erp_create", "Create the Purchase Order", "order"), P2P) is None


def test_node_passes_on_without_waiting():
    # the run was started by the warehouse report itself: nothing to wait for
    report = {"source": "web", "trigger_type": "event", "event_type": "goods_received",
              "event_id": "warehouse-event:1:PO", "channel": "warehouse_portal",
              "actor_role": "warehouse_employee", "actor_id": None}
    update = event_wait({**_state(trigger_context=report), "current_step": 2, "playbook_id": "purchase_to_pay"})
    assert update == {"status": "ready"} and route_after_wait(update) == "prepare"


def test_wait_message():
    # short, natural, in the chat language (default German)
    payload = {"type": "wait", "document": "Purchase Receipt",
               "say": "Sag mir Bescheid, wenn die Ware eingetroffen ist.",
               "created": [{"doctype": "Material Request", "name": "MAT-MR-1"},
                           {"doctype": "Purchase Order", "name": "PUR-ORD-1"}]}
    assert format_wait(payload) == (
        "Ich habe die Materialanforderung MAT-MR-1 und die Bestellung PUR-ORD-1 angelegt. "
        "Sag mir Bescheid, wenn die Ware eingetroffen ist.")
    # after "noch nicht": no repetition of the documents
    assert format_wait({**payload, "note": "Okay, ich warte."}) == (
        "Okay, ich warte. Sag mir Bescheid, wenn die Ware eingetroffen ist.")
    assert "Waiting" not in format_wait(payload) and "\n" not in format_wait(payload)


def test_buttons_in_the_chat_language():
    from Agent.waiting import quick_replies
    payload = wait_payload({}, P2P["stages"][2])
    actions = quick_replies(payload)["actions"]
    # goods: only the warehouse confirms, the chat can only cancel
    assert [a["label"] for a in actions] == ["Abbrechen"]
    assert parse_wait_answer(actions[0]["message"]) == "cancel"
    assert payload["auto"] == "warehouse" and payload["manual"] is False
    invoice = quick_replies(wait_payload({}, P2P["stages"][3]))["actions"][0]
    assert invoice["label"] == "Manuell freigeben" and parse_wait_answer(invoice["message"]) == "confirmed"


# ------------------------------------------------------------ end to end

DOCTYPES = {"s1": "Material Request", "s2": "Purchase Order", "s3": "Purchase Receipt",
            "s4": "Purchase Invoice"}


def _plan():
    stages = {"s1": "demand", "s2": "order", "s3": "goods_receipt", "s4": "invoice"}
    return Plan(goal="Buy 20 kg flour up to the invoice", steps=[
        PlanStep(id=sid, tool="erp_create", description=f"Create the {doctype}",
                 depends_on=[], reason="P2P", stage=stages[sid])
        for sid, doctype in DOCTYPES.items()
    ])


class _PlannerLLM:
    def with_structured_output(self, *a, **k):
        return self

    def invoke(self, prompt):
        return {"parsed": _plan(), "raw": None, "parsing_error": None}


class _PreparerLLM:
    """Returns the same (complete) action for the step named in the prompt."""

    def __init__(self, prompts):
        self.prompts = prompts

    def with_structured_output(self, *a, **k):
        return self

    def batch(self, prompts, return_exceptions=False):
        self.prompts.extend(prompts)
        block = prompts[0].split("CURRENT PLAN STEP:")[1].split("TOOL SPECIFICATION:")[0]
        step_id = re.search(r'"id": "(s\d)"', block).group(1)
        action = PreparedAction(
            tool="erp_create",
            args={"doctype": DOCTYPES[step_id], "data": {"company": "Masterprojekt"}},
            reason="test", confidence=0.9,
        )
        return [{"parsed": action, "raw": None, "parsing_error": None} for _ in prompts]


class _ResponderLLM:
    def invoke(self, prompt):
        return type("R", (), {"content": "done"})()


class _CreateTool:
    def __init__(self):
        self.calls = []

    def invoke(self, args):
        self.calls.append(args["doctype"])
        return {"created": True, "doctype": args["doctype"],
                "name": f"{args['doctype']}-0001", "docstatus": 0}


@pytest.fixture
def graph(monkeypatch):
    prompts, tool = [], _CreateTool()
    monkeypatch.setattr(planner_node, "llm", _PlannerLLM())
    monkeypatch.setattr(responder_node, "llm", _ResponderLLM())
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: _PreparerLLM(prompts))
    monkeypatch.setattr(evaluator_node, "fetch_actual_state", lambda expected: {
        "status": "completed",
        "result": {"data": [{"name": expected["identity"]["name"], "docstatus": 0}]},
    })
    g = build_planning_graph(checkpointer=MemorySaver(), registry={"erp_create": tool})
    return g, tool, prompts


START = {"instruction": "Beschaffe 20 kg Mehl", "available_tools": TOOLS,
         "autonomy_level": "L3", "playbook_id": "purchase_to_pay", "process_id": None,
         "current_step": 0, "step_results": {}, "history": []}


def _run(g, graph_input, config):
    """Like AgentService: returns the interrupt payload or None at END."""
    payload = None
    for mode, chunk in g.stream(graph_input, config=config, stream_mode=["updates"]):
        if "__interrupt__" in chunk:
            payload = chunk["__interrupt__"][0].value
    return payload

@pytest.mark.usefixtures("legacy_workflow_config")
def test_run_pauses_before_goods_receipt_and_invoice(graph):
    g, tool, prompts = graph
    config = {"configurable": {"thread_id": "t-wait"}, "recursion_limit": 200}

    # 1. Material Request and Purchase Order, then wait for the goods
    payload = _run(g, deepcopy(START), config)
    assert payload["type"] == "wait" and payload["stage"] == "goods_receipt"
    assert tool.calls == ["Material Request", "Purchase Order"]
    assert payload["created"][-1] == {"doctype": "Purchase Order", "name": "Purchase Order-0001"}
    assert "Bestellung Purchase Order-0001" in format_wait(payload)

    # 2. Not yet -> still waiting, nothing written
    payload = _run(g, Command(resume={"text": "noch nicht"}), config)
    assert payload["stage"] == "goods_receipt" and payload["note"] == "Okay, ich warte."
    assert len(tool.calls) == 2

    # 3. Goods received (with a note) -> receipt, then wait for the invoice
    # in the chat: refused (only the warehouse may confirm), nothing written
    payload = _run(g, Command(resume={"text": "hab ich erhalten"}), config)
    assert payload["stage"] == "goods_receipt" and payload["note"].startswith("Das kann nur das Lager")
    assert len(tool.calls) == 2
    warehouse = {"source": "web", "trigger_type": "event", "event_type": "goods_received",
                 "event_id": "warehouse-event:7:Purchase Order-0001", "channel": "warehouse_portal",
                 "actor_role": "warehouse_employee", "actor_id": None}
    payload = _run(g, Command(resume={"text": "hab ich erhalten, nur 18 kg", "source": "warehouse",
                                      "trigger_context": warehouse}), config)
    assert payload["stage"] == "invoice"
    # who continued the wait is kept (docs/autonomy_integration.md)
    confirmed = [h for h in g.get_state(config).values["history"] if h["event"] == "wait_confirmed"][-1]
    assert confirmed["trigger_context"]["channel"] == "warehouse_portal"
    # only the new document, not the ones already named
    assert [d["doctype"] for d in payload["created"]] == ["Purchase Receipt"]
    assert tool.calls[-1] == "Purchase Receipt"
    state = g.get_state(config).values
    assert state["facts"]["employee_notes"]["goods_receipt"] == "hab ich erhalten, nur 18 kg"
    # the note reaches the Action Preparer of the receipt
    assert "nur 18 kg" in prompts[-1]

    # 4. Invoice received -> invoice, end of the run
    payload = _run(g, Command(resume={"text": "Rechnung ist da"}), config)
    assert payload is None
    assert tool.calls == ["Material Request", "Purchase Order", "Purchase Receipt", "Purchase Invoice"]
    state = g.get_state(config).values
    assert state["final_result"]["outcome"] == "completed"
    assert state["waited_stages"] == ["goods_receipt", "invoice"]
    assert set(state["documents"]) == set(DOCTYPES.values())
    assert [h["event"] for h in state["history"]].count("wait_confirmed") == 2

@pytest.mark.usefixtures("legacy_workflow_config")
def test_cancel_while_waiting_stops_without_writing(graph):
    g, tool, _ = graph
    config = {"configurable": {"thread_id": "t-cancel"}, "recursion_limit": 200}

    assert _run(g, deepcopy(START), config)["stage"] == "goods_receipt"
    assert _run(g, Command(resume={"text": "abbrechen"}), config) is None

    state = g.get_state(config).values
    assert tool.calls == ["Material Request", "Purchase Order"]
    assert state["final_result"]["outcome"] == "stopped"
    assert state["response"] == "done"


def test_same_plan_on_every_level(graph):
    # L1 escalates every write in the gate, but the plan and the waiting
    # points do not depend on the level: the first pause is an approval.
    g, tool, _ = graph
    config = {"configurable": {"thread_id": "t-l1"}, "recursion_limit": 200}
    payload = _run(g, {**deepcopy(START), "autonomy_level": "L1"}, config)
    assert payload["type"] == "escalate" and payload["autonomy_level"] == "L1"
    assert len(g.get_state(config).values["plan"]) == 4
    assert tool.calls == []


def test_cancel_and_delete_never_wait_and_are_not_announced_as_created():
    from Agent.waiting import new_documents, stage_to_wait_for
    playbook = {"stages": [{"id": "sales_order", "document": "Sales Order",
                            "waits_for": {"event": "customer_confirmed"}},
                           {"id": "delivery", "document": "Delivery Note"}]}
    tools = [{"name": "erp_delete", "risk": "draft"}, {"name": "erp_cancel", "risk": "submit"},
             {"name": "erp_create", "risk": "draft"}]
    state = {
        "available_tools": tools,
        "plan": [{"id": "s1", "tool": "erp_delete", "description": "Delete the Delivery Note draft"},
                 {"id": "s2", "tool": "erp_cancel", "description": "Cancel the Sales Order SAL-ORD-1"},
                 {"id": "s3", "tool": "erp_create", "description": "Create the Sales Order"}],
        "step_results": {"s1": {"status": "completed",
                                "result": {"deleted": True, "doctype": "Delivery Note", "name": "MAT-DN-1"}}},
    }
    assert stage_to_wait_for(state, state["plan"][1], playbook) is None        # cancel: no wait
    assert new_documents(state) == []                                          # delete is not "created"
    state["step_results"]["s0"] = {"status": "completed", "result": {"doctype": "Delivery Note", "name": "X"}}
    state["plan"].insert(0, {"id": "s0", "tool": "erp_create", "description": "Create the Delivery Note"})
    assert stage_to_wait_for(state, state["plan"][3], playbook)["id"] == "sales_order"   # create still waits


def test_every_wait_button_of_every_playbook_confirms():
    """The text a wait button sends must always continue the process."""
    from Agent.playbooks import load_playbooks, playbook_stages
    checked = 0
    for playbook in load_playbooks():
        for stage in playbook_stages(playbook):
            reply = (stage.get("waits_for") or {}).get("reply")
            for text in (reply.values() if isinstance(reply, dict) else [reply] if reply else []):
                assert parse_wait_answer(text, stage) == "confirmed", (playbook["id"], text)
                assert parse_wait_answer(text) == "confirmed", (playbook["id"], text)   # also without stage
                checked += 1
    assert checked >= 10


def test_payment_started_by_the_customer_does_not_wait():
    """Portal payment: create the Payment Entry, then submit it - one stage, no question."""
    from Agent.waiting import stage_to_wait_for
    playbook = {"stages": [{"id": "invoice", "document": "Sales Invoice"},
                           {"id": "payment", "document": "Payment Entry",
                            "waits_for": {"event": "payment_received"}}]}
    tools = [{"name": "erp_create", "risk": "draft"}, {"name": "erp_submit", "risk": "submit"}]
    state = {"available_tools": tools,
             "plan": [{"id": "s1", "tool": "erp_create", "description": "Create the Payment Entry"},
                      {"id": "s2", "tool": "erp_submit", "description": "Submit the Payment Entry"}],
             "step_results": {"s1": {"status": "completed", "result": {"doctype": "Payment Entry", "name": "P"}}}}
    assert stage_to_wait_for(state, state["plan"][1], playbook) is None

    # the run went through the invoice first: then it waits for the payment
    state["plan"].insert(0, {"id": "s0", "tool": "erp_submit", "description": "Submit the Sales Invoice"})
    state["step_results"]["s0"] = {"status": "completed", "result": {"doctype": "Sales Invoice", "name": "I"}}
    assert stage_to_wait_for(state, state["plan"][2], playbook)["id"] == "payment"


# ------------------------------------------------------------ production: never skipped

PRODUCTION = get_playbook("production")
BAKE = [
    _step("w1", "erp_submit", "Submit the Work Order", "work_order"),
    _step("m1", "erp_map_document", "Prepare the finished goods", "manufacture"),
    _step("m2", "erp_create", "Create the Stock Entry", "manufacture"),
    _step("w2", "erp_submit", "Submit the Work Order of the second item", "work_order"),
    _step("n1", "erp_map_document", "Prepare the finished goods of the second item", "manufacture"),
]


def _baking(done, **extra):
    return {"plan": deepcopy(BAKE), "available_tools": TOOLS,
            "step_results": {s: {"status": "completed", "result": {}} for s in done}, **extra}


def test_production_waits_before_the_quantity_is_prepared():
    assert stage_to_wait_for(_baking(["w1"]), BAKE[1], PRODUCTION)["id"] == "manufacture"
    # goods receipt: the preparation still runs before the event (as before)
    state = _state(step_results={"s1": {"status": "completed", "result": {}}})
    prepare = _step("x", "erp_map_document", "Prepare the Purchase Receipt", "goods_receipt")
    assert stage_to_wait_for(state, prepare, P2P) is None


@pytest.mark.parametrize("text, source, waits", [
    ("MFG-WO-2026-00052 ist fertig", "human", False),          # the message is the report
    ("Buche die Produktion", "human", True),
    ("Die Produktion ist noch nicht fertig", "human", True),
    ("Neue E-Mail: alles fertig", "mail", True),               # only an employee can report it
])
def test_run_that_starts_with_the_finished_goods(text, source, waits):
    state = _baking([], instruction=text, trigger_context={"source": source})
    assert bool(stage_to_wait_for(state, BAKE[1], PRODUCTION)) is waits


def test_second_item_waits_again():
    confirmed = {"waited_stages": ["manufacture"],
                 "history": [{"event": "wait_confirmed", "stage": "manufacture", "step_id": "m1"}]}
    assert stage_to_wait_for(_baking(["w1", "m1"], **confirmed), BAKE[2], PRODUCTION) is None
    state = _baking(["w1", "m1", "m2", "w2"], **confirmed)
    assert stage_to_wait_for(state, BAKE[4], PRODUCTION)["id"] == "manufacture"


def test_every_created_document_is_named():
    from Agent.waiting import new_documents
    state = {"available_tools": TOOLS, "plan": [
        _step("a", "erp_create", "Create the Work Order"), _step("b", "erp_submit", "Submit the Work Order"),
        _step("c", "erp_create", "Create the second Work Order")], "step_results": {
        s: {"status": "completed", "result": {"doctype": "Work Order", "name": n}}
        for s, n in (("a", "MFG-WO-1"), ("b", "MFG-WO-1"), ("c", "MFG-WO-2"))}}
    assert format_wait({"type": "wait", "created": new_documents(state)}) == (
        "Ich habe den Arbeitsauftrag MFG-WO-1 und den Arbeitsauftrag MFG-WO-2 angelegt.")
