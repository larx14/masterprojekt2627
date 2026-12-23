"""
The four reactions to an approval: approve, change, reject, cancel.

- the real nodes in a small graph (Tests/test_governance_graph.py)
- a whole process in the simulated bakery (Tests/bakery_sim.py), answered
  with the texts an employee types in the chat

No LLM, ERPNext or database connection is required. Whether a real model
follows the change has to be checked live.
"""

import json
from copy import deepcopy

import pytest

from Agent.models import PreparedAction
from Agent.nodes import action_preparer_node
from Agent.nodes.human_review_node import validate_answer
from Governance import decision_log
from Governance.channels import ScriptedChannel, run_with_escalation
from Governance.chat_format import NOT_CHANGEABLE, format_escalation
from Governance.fingerprint import INVALID
from Governance.report import build_report
from Tests.test_governance_graph import CONFIG, build, po, start
from Tests.test_processes import BAKE_PLAN, FULL, bake, office  # noqa: F401  (fixture)


CHANGE = {"action": "revise", "change": "60 Kg"}


@pytest.fixture
def log():
    return decision_log.get_backend()              # in memory (Tests/conftest.py)


def run(level, rounds, answers, **extra):
    graph, calls = build(rounds)
    channel = ScriptedChannel(answers)
    result = run_with_escalation(graph, start(level, **extra), CONFIG, lambda p: channel)
    return result, channel, calls


# ------------------------------------------------------------ change

@pytest.mark.parametrize("level, first, facts", [
    ("L1", [po()] * 5, {}),                                          # every write action
    ("L2", [po()] * 5 + [po(qty=51)] * 5, {}),                       # a tie
    ("L3", [po(supplier="Neu GmbH")] * 5, {"known_suppliers": ["Mühle Schmidt"]}),       # a rule
])
def test_changed_proposal_is_shown_again_on_every_level(log, level, first, facts):
    result, channel, calls = run(level, [first, [po(qty=60)] * 5], [CHANGE, {"action": "approve"}], facts=facts)

    assert result["status"] == "executed"
    assert result["prepared_action"]["args"]["items"][0]["qty"] == 60
    assert calls["preparer"] == 2
    again = channel.payloads[1]                    # all samples agree, no other rule: only because of the change
    assert again["rule_hits"] == ["employee_change"] and again["confidence"] == 1.0
    assert "This is the proposal with your change" in format_escalation(again)

    one, two = log.records.values()
    assert (one["human_action"], one["corrected"], one["correct"], one["final_action"]) == ("revise", True, False, None)
    assert (two["human_action"], two["corrected"], two["correct"]) == ("approve", False, True)
    assert result["facts"] == {**facts, "employee_changes": [{"step": "PO anlegen", "change": "60 Kg"}]}


def test_an_answered_question_needs_no_approval(log):
    result, channel, _ = run("L3", [[po(missing=["qty"])] * 10, [po()] * 5],
                             [{"action": "provide_info", "info": {"qty": 50}}])
    assert result["status"] == "executed" and len(channel.payloads) == 1


def test_changed_proposal_is_shown_again_after_more_samples_and_a_question(log):
    result, channel, _ = run("L2", [
        [po()] * 5 + [po(qty=51)] * 5,                              # tie: approval
        [po(qty=60)] * 3 + [po(qty=61)] * 2, [po(qty=60)] * 5,      # change: disagreement, more samples
        [po(missing=["supplier"])] * 5,                             # changed again: something is missing
        [po(qty=70)] * 5,
    ], [CHANGE, {"action": "revise", "change": "70 Kg, other supplier"},
        {"action": "provide_info", "info": {"supplier": "Bio-Mühle"}}, {"action": "approve"}])

    assert [p["type"] for p in channel.payloads] == ["escalate", "escalate", "needs_human", "escalate"]
    assert result["prepared_action"]["args"]["items"][0]["qty"] == 70
    assert [c["change"] for c in result["facts"]["employee_changes"]] == ["60 Kg", "70 Kg, other supplier"]
    # one step, one correction
    total = build_report(list(log.records.values()))["total"]
    assert (total["n_proposals"], total["n_reviews"], total["n_corrected"]) == (1, 1, 1)


def test_the_next_step_is_not_shown_because_of_an_earlier_change(log):
    from Agent.nodes.governance_gate_node import changed_by_employee
    state = {"governance": {"step_id": "s1", "human_action": "revise"}}
    assert changed_by_employee(state, "s1") is True
    assert changed_by_employee(state, "s2") is False
    assert changed_by_employee({}, None) is False


# ------------------------------------------------------------ cancel, reject, approve

def test_cancel_stops_without_a_judgement(log):
    result, _, _ = run("L1", [[po()] * 5], [{"action": "cancel", "comment": "cancel"}])
    assert result["status"] == "review_cancelled" and result["prepared_action"] == {}
    (record,) = log.records.values()
    assert (record["human_action"], record["corrected"], record["correct"]) == ("cancel", None, None)


@pytest.mark.parametrize("answer, allowed", [
    ({"action": "approve"}, True), ({"action": "reject"}, True), ({"action": "cancel"}, True), (CHANGE, False)])
def test_supplier_invoice_that_does_not_match(answer, allowed):
    g = {"decision": "escalate", "rule_hits": ["invoice_mismatch"], "winner_key": "k1",
         "proposal": {"tool": "erp_create", "args": {"doctype": "Purchase Invoice", "data": {}}}}
    assert (validate_answer(answer, g) is None) is allowed
    text = format_escalation({**g, "type": "escalate", "options": [{"index": 0, "action": g["proposal"], "votes": "5/5"}]})
    assert text.endswith('Reply with "approve" or "reject".')


def test_there_must_be_a_valid_proposal_to_approve():
    g = {"decision": "escalate", "winner_key": INVALID, "proposal": {"tool": "erp_create", "args": {}}}
    assert "no valid proposal" in validate_answer({"action": "approve"}, g)
    assert validate_answer(CHANGE, g) is None
    text = format_escalation({**g, "type": "escalate", "options": [{"index": 0, "executable": False, "action": {}}]})
    assert text.endswith('Reply with "change: ...", "reject" or "cancel".')


@pytest.mark.parametrize("change", [None, "", "  ", 50])
def test_a_change_needs_a_text(change):
    g = {"decision": "escalate", "winner_key": "k1", "proposal": {"tool": "erp_create"}}
    assert validate_answer({"action": "revise", "change": change}, g)


# ------------------------------------------------------------ what the model gets

class Recorder:
    """Answers with an empty order and keeps the prompt."""

    def with_structured_output(self, *args, **kwargs):
        return self

    def batch(self, prompts, return_exceptions=False):
        self.prompt = prompts[0]
        action = PreparedAction(tool="create_purchase_order", args={"supplier": "X", "items": []},
                                reason="r", confidence=0.9)
        return [{"parsed": action, "parsing_error": None} for _ in prompts]


def section(prompt):
    return prompt.split("it changed, binding):\n")[1].split("\n\nCOMPANY DEFAULTS")[0]


def test_the_model_gets_the_change_with_the_previous_proposal(monkeypatch):
    llm = Recorder()
    monkeypatch.setattr(action_preparer_node, "get_deepseek", lambda temperature=0: llm)
    proposal = {"tool": "create_purchase_order", "args": po()["args"]}
    state = {**start("L1"), "instruction": "Order 50 kg flour",
             "facts": {"employee_changes": [{"step": "PO anlegen", "change": "60 Kg"}]},
             "governance": {"step_id": "step_1", "human_action": "revise", "change_request": "60 Kg",
                            "proposal": proposal, "winner_key": "k1"}}

    assert action_preparer_node.action_preparer(state)["status"] == "action_prepared"
    assert json.loads(section(llm.prompt)) == {"change": "60 Kg", "previous_proposal": proposal["args"]}

    # a later step: no change of this step, but the change stays known
    plan = [*deepcopy(state["plan"]), {**deepcopy(state["plan"][0]), "id": "step_2"}]
    plan[0]["status"] = "completed"
    action_preparer_node.action_preparer({**state, "plan": plan, "current_step": 1})
    assert section(llm.prompt) == "None"
    assert '"change": "60 Kg"' in llm.prompt.split("KNOWN FACTS")[1].split("EMPLOYEE CHOICES FOR")[0]


# ------------------------------------------------------------ a whole process, typed in the chat

def bake_with_change():
    """The model follows the change: 40 instead of 50, also in the later steps."""
    answers = bake("FG-003", 50)
    fixed = {sid: a for sid, a in answers.items()}

    def quantity(ctx):
        return 40 if '"change": "40"' in ctx.facts else 50

    def work_order(ctx):
        args = deepcopy(fixed["woFG-003_new"])
        args["data"]["qty"] = 40 if '"change": "40"' in ctx.change else 50
        return args

    def mapping(sid):
        def args(ctx):
            result = deepcopy(fixed[sid](ctx))
            result["mapping_args"]["qty"] = quantity(ctx)
            return result
        return args

    return {**answers, "woFG-003_new": work_order,
            "mtFG-003_map": mapping("mtFG-003_map"), "mfFG-003_map": mapping("mfFG-003_map")}


def test_change_in_a_whole_process(office):
    o = office(FULL, BAKE_PLAN, bake_with_change(), "L1")
    pid = o.new("T01 Brezeln")

    question = o.say(pid, "Backe 50 Brezeln.")
    assert "Qty: 50" in question and question.endswith('Reply with "approve", "change: ...", "reject" or "cancel".')

    # not clear: nothing runs, the agent says how to change it
    again = o.say(pid, "ja, aber nur 40")
    assert o.bakery.created == [] and 'write "change:"' in again

    changed = o.say(pid, "change: 40")
    assert "This is the proposal with your change" in changed and "Qty: 40" in changed
    assert o.bakery.created == []

    booking = o.say(pid, "approve")
    assert o.bakery.created == ["Work Order"] and "Submit Work Order" in booking
    assert booking.endswith('Reply with "approve", "reject" or "cancel".')      # only the document number
    assert NOT_CHANGEABLE in o.say(pid, "change: 30")

    while o.waits_for(pid) != "production_finished":
        assert "I need your decision" in o.last(pid)
        o.say(pid, "ja")
    o.say(pid, "fertig")
    while "I need your decision" in o.last(pid):
        o.say(pid, "ja")
    assert o.bakery.stock[("FG-003", "Finished Goods Bakehouse - MP")] == 40

    report = build_report(o.decisions())
    total = report["total"]
    # Work Order and two Stock Entries, each once; booking them does not count
    assert (total["n_proposals"], total["n_reviews"], total["n_corrected"]) == (3, 3, 1)
    assert total["correction_rate"] == total["correction_need"] == pytest.approx(1 / 3)
    assert report["corrected_fields"] == {"Menge": 1}
    assert {d["scenario_id"] for d in o.decisions()} == {"T01"}


@pytest.mark.parametrize("text, human, corrected, outcome", [
    ("reject", "reject", True, "rejected"), ("cancel", "cancel", None, "stopped")])
def test_reject_and_cancel_in_a_whole_process(office, text, human, corrected, outcome):
    from services.agent_service import AgentService
    o = office(FULL, BAKE_PLAN, bake("FG-003", 50), "L1")
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    o.say(pid, text)

    assert o.bakery.created == []
    record = [d for d in o.decisions() if d["risk"] != "read"][-1]
    assert (record["human_action"], record["corrected"]) == (human, corrected)
    assert AgentService.state_of(pid)["final_result"]["outcome"] == outcome
