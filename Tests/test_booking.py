"""
Booking a draft without asking a model (Governance/booking.py, config.yaml
sampling.submit_from_draft).

- whole processes in the simulated bakery (Tests/bakery_sim.py)
- single cases with the real Action Preparer and governance gate

No LLM, ERPNext or database connection is required.
"""

from copy import deepcopy

import pytest

from Agent.nodes import action_preparer_node
from Agent.nodes.action_preparer_node import action_preparer
from Agent.nodes.executor_node import _is_authorized
from Agent.nodes.governance_gate_node import governance_gate
from Agent.nodes.human_review_node import validate_answer
from Agent.tools.erp_submit import get_submit_tool_specs
from Governance import rule_context
from Governance.booking import draft_to_submit, judged_draft
from Governance.config import get_config
from Governance.chat_format import format_escalation, format_for_chat
from Governance.label_tool import reveal_text
from Governance.plot import plot_by_risk, plot_calibration
from Governance.report import build_report, render
from services import dashboard_service
from services.log_service import format_event
from Tests.bakery_sim import BAKEHOUSE, STORE
from Tests.test_processes import (  # noqa: F401  (office: fixture)
    BAKE_PLAN, BRANCH_PLAN, FULL, SALE, SELL, SUPPLY, bake, office,
)


@pytest.fixture
def switch(monkeypatch):
    """Sets sampling.submit_from_draft for the Action Preparer."""
    def set_to(value):
        cfg = get_config()
        cfg["sampling"]["submit_from_draft"] = value
        monkeypatch.setattr(action_preparer_node, "get_config", lambda: deepcopy(cfg))
    return set_to


def bookings(o):
    return [d for d in o.decisions() if d["tool"] == "erp_submit"]


def unsure(step_id, right, wrong, times):
    """The models disagree in this step: `times` of 5 samples propose the right version."""
    return {step_id: lambda ctx: deepcopy(right if ctx.sample < times else wrong)}


# ------------------------------------------------------------ whole processes

@pytest.mark.parametrize("level", ["L2", "L3"])
def test_booking_asks_no_model(office, level):
    o = office(FULL, BAKE_PLAN, bake("FG-003", 50), level)
    robot = action_preparer_node.get_deepseek()
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    o.say(pid, "Die Produktion ist fertig")

    assert o.bakery.stock[("FG-003", BAKEHOUSE)] == 50
    assert not [step_id for step_id in robot.asked if step_id.endswith("_book")]

    # Two Stock Entries in this run: every booking takes its own draft
    records = bookings(o)
    assert [r["chosen_action"]["args"]["name"] for r in records] == [
        "MFG-WO-2026-00001", "MAT-STE-2026-00001", "MAT-STE-2026-00002"]
    for r in records:
        assert (r["decision"], r["n_samples"], r["conf_consistency"], r["conf_verbal"]) == ("auto", 0, None, None)
        assert r["distribution"] == [] and r["sample_models"] is None and r["sample_temperatures"] is None
        assert r["reason"].endswith(f"Confidence 1.00 taken from draft {r['chosen_action']['args']['name']}.")


def test_switched_off_the_models_are_asked_as_before(office, switch):
    o = office(FULL, BAKE_PLAN, bake("FG-003", 50), "L2")
    switch(False)
    o.say(o.new("Brezeln"), "Backe 50 Brezeln.")

    assert "woFG-003_book" in action_preparer_node.get_deepseek().asked
    assert {(r["n_samples"], r["conf_consistency"], r["reason"]) for r in bookings(o)} == {
        (5, 1.0, "Confidence 1.00 >= threshold 0.80 (submit).")}


REQUEST = SUPPLY["mr_new"]
OTHER_REQUEST = deepcopy(REQUEST)
OTHER_REQUEST["data"]["items"][0]["qty"] = 200


def test_uncertain_draft_is_asked_before_it_is_booked_on_l2(office):
    # 3 of 5, then 6 of 10 samples: enough for the draft (0.6), not for booking it (0.8)
    o = office({**FULL, ("FG-003", BAKEHOUSE): 100}, BRANCH_PLAN,
               {**SUPPLY, **unsure("mr_new", REQUEST, OTHER_REQUEST, 3)}, "L2")
    pid = o.new("Borbeck")
    card = o.say(pid, "Die Filiale Borbeck braucht 20 Brezeln.")

    # What is booked and why it is asked, not only the number of the document
    assert "I was not confident enough when I prepared this draft (6/10 votes for this version)." in card
    assert "- Document: MAT-MR-2026-00001" in card
    assert "20 × FG-003" in card and "Borbeck Branch - MP" in card
    assert "None" not in card and "/0" not in card
    assert card.endswith('Reply with "approve", "reject" or "cancel".')
    assert o.bakery.docs[("Material Request", "MAT-MR-2026-00001")]["docstatus"] == 0

    [draft] = [d for d in o.decisions() if d["tool"] == "erp_create"]
    [booking] = bookings(o)
    assert (draft["decision"], draft["conf_consistency"], draft["n_samples"]) == ("auto", 0.6, 10)
    assert (booking["decision"], booking["conf_consistency"], booking["n_samples"]) == ("escalate", None, 0)
    assert booking["threshold"] == 0.8
    assert booking["reason"] == ("Confidence 0.60 < threshold 0.80 (submit). "
                                 "Confidence 0.60 taken from draft MAT-MR-2026-00001.")

    o.say(pid, "approve")
    assert o.bakery.docs[("Material Request", "MAT-MR-2026-00001")]["docstatus"] == 1
    assert (booking["human_action"], booking["correct"], booking["corrected"]) == ("approve", True, False)


JUDGEMENT = ("human_action", "corrected", "correct")


@pytest.mark.parametrize("answer, judgement, rate, wrong", [
    ("approve", ("approve", False, True), 0.0, 0),
    ("reject", ("reject", True, False), 1.0, 1),
    ("cancel", (None, None, None), None, 0),                           # just stop, no judgement
])
def test_answer_to_the_booking_also_judges_the_draft(office, answer, judgement, rate, wrong):
    o = office({**FULL, ("FG-003", BAKEHOUSE): 100}, BRANCH_PLAN,
               {**SUPPLY, **unsure("mr_new", REQUEST, OTHER_REQUEST, 3)}, "L2")
    pid = o.new("Borbeck")
    o.say(pid, "Die Filiale Borbeck braucht 20 Brezeln.")
    o.say(pid, answer)
    assert o.bakery.docs[("Material Request", "MAT-MR-2026-00001")]["docstatus"] == (answer == "approve")

    [draft] = [d for d in o.decisions() if d["tool"] == "erp_create"]
    assert draft["decision"] == "auto" and draft["conf_consistency"] == 0.6
    assert tuple(draft.get(k) for k in JUDGEMENT) == judgement

    # Counted once, as a reviewed proposal; a mistake found before the booking is not an undetected one
    report = build_report(o.decisions())
    total = report["total"]
    assert (total["n_proposals"], total["correction_rate"], total["n_corrected"]) == (1, rate, wrong)
    assert total["undetected_error_rate"] is None
    assert total["n_auto"] == (answer == "cancel")
    assert report["corrected_fields"] == ({"abgelehnt": 1} if wrong else {})
    # and a point of the calibration curve
    [*points] = report["calibration"]["conf_consistency"]["bins"]
    assert [(b["value"], b["accuracy"], b["count"]) for b in points] == (
        [] if answer == "cancel" else [(0.6, float(answer == "approve"), 1)])
    writes = [{"sampling_mode": "single", **d} for d in o.decisions() if d["risk"] != "read"]
    assert dashboard_service.analysis(writes)["by_level"]["L2"]["auto_wrong"] == 0


@pytest.mark.parametrize("answer, quantity", [("approve", 20), ("2", 200)])
def test_draft_approved_by_a_human_is_booked_on_l2(office, answer, quantity):
    # Another version per sample: 2 of 5, then 4 of 10 -> the draft itself is asked
    def versions(ctx):
        request = deepcopy(REQUEST)
        request["data"]["items"][0]["qty"] = (20, 20, 200, 60, 80)[ctx.sample]
        return request

    o = office({**FULL, ("FG-003", BAKEHOUSE): 300}, BRANCH_PLAN, {**SUPPLY, "mr_new": versions}, "L2")
    pid = o.new("Borbeck")
    assert "Option 1 (4/10 votes)" in o.say(pid, "Die Filiale Borbeck braucht 20 Brezeln.")
    o.say(pid, answer)

    request = o.bakery.docs[("Material Request", "MAT-MR-2026-00001")]
    assert (request["docstatus"], request["items"][0]["qty"]) == (1, quantity)
    [booking] = bookings(o)
    assert booking["decision"] == "auto"
    assert booking["reason"] == ("The draft was approved by a human. "
                                 "Confidence 0.40 taken from draft MAT-MR-2026-00001.")


def test_l3_books_an_uncertain_draft_itself(office):
    o = office({**FULL, ("FG-003", BAKEHOUSE): 100}, BRANCH_PLAN,
               {**SUPPLY, **unsure("mr_new", REQUEST, OTHER_REQUEST, 3)}, "L3")
    o.say(o.new("Borbeck"), "Die Filiale Borbeck braucht 20 Brezeln.")
    [booking] = bookings(o)
    assert booking["reason"] == ("L3: autonomous execution. "
                                 "Confidence 0.60 taken from draft MAT-MR-2026-00001.")
    assert o.bakery.docs[("Material Request", "MAT-MR-2026-00001")]["docstatus"] == 1


def test_l1_always_asks(office):
    o = office({**FULL, ("FG-003", BAKEHOUSE): 100}, BRANCH_PLAN, SUPPLY, "L1")
    pid = o.new("Borbeck")
    o.say(pid, "Die Filiale Borbeck braucht 20 Brezeln.")
    card = o.say(pid, "approve")                                       # the draft
    assert "Step: Submit the Material Request" in card
    assert "At level L1 every change needs your approval" in card and "20 × FG-003" in card
    assert bookings(o)[0]["decision"] == "escalate"


@pytest.mark.parametrize("level", ["L2", "L3"])
def test_payment_is_always_asked_on_l2(office, level):
    o = office({**FULL, ("FG-001", BAKEHOUSE): 100, ("FG-003", BAKEHOUSE): 100}, SALE, SELL, level)
    pid = o.new("Bestellung")
    o.say(pid, "Das Grugapark Bistro bestellt 30 Brötchen und 50 Brezeln für morgen.")
    o.warehouse("out", "SAL-ORD-2026-00001")
    answer = o.say(pid, "Die Zahlung ist eingegangen")

    payment = bookings(o)[-1]
    assert payment["risk"] == "payment" and payment["n_samples"] == 0
    if level == "L3":
        assert payment["decision"] == "auto"
    else:
        assert payment["decision"] == "escalate"
        assert "Payments always need approval" in answer
        assert "- Party: Grugapark Bistro" in answer and "- Total: €45.50" in answer
        assert o.bakery.docs[("Payment Entry", "ACC-PAY-2026-00001")]["docstatus"] == 0
        o.say(pid, "approve")
    assert o.bakery.docs[("Payment Entry", "ACC-PAY-2026-00001")]["docstatus"] == 1


# ------------------------------------------------------------ single cases

SPEC = get_submit_tool_specs()
WO1, WO2 = "MFG-WO-2026-00001", "MFG-WO-2026-00002"


def created(name, doctype="Work Order", **data):
    return {"status": "completed", "result": {"created": True, "doctype": doctype, "name": name, "docstatus": 0,
                                              "data": {"name": name, "docstatus": 0, **data}}}


def updated(name, doctype="Work Order"):
    return {"status": "completed", "result": {"updated": True, "doctype": doctype, "name": name, "docstatus": 0}}


def submitted(name, doctype="Work Order"):
    return {"status": "completed", "result": {"submitted": True, "doctype": doctype, "name": name, "docstatus": 1}}


def decided(step_id, votes, n=10):
    return {"event": "governance_decision", "step_id": step_id, "conf_consistency": votes / n, "n_samples": n,
            "distribution": [{"key": "a", "count": votes}]}


def answered(step_id, status="approved"):
    return {"event": "human_review", "step_id": step_id, "status": status}


RUN = {"event": "run_started"}


def state(depends_on, step_results, history, level="L2", **extra):
    steps = [{"id": sid, "tool": "erp_create", "depends_on": [], "status": "completed"} for sid in step_results]
    return {"plan": [*steps, {"id": "book", "tool": "erp_submit", "description": "Submit it",
                              "depends_on": depends_on, "status": "pending"}],
            "current_step": len(steps), "plan_valid": True, "available_tools": SPEC, "autonomy_level": level,
            "step_results": step_results, "history": history, "facts": {}, **extra}


@pytest.fixture
def models(monkeypatch):
    """Counts the samples; the models name the document of the message."""
    calls = []

    def sample(models, prompt, temperatures, cfg):
        calls.append(len(models))
        from Agent.models import PreparedAction
        return [{"parsed": PreparedAction(tool="erp_submit", args={"doctype": "Work Order", "name": WO1},
                                          reason="r", confidence=0.9), "parsing_error": None}] * len(models)

    monkeypatch.setattr(action_preparer_node, "_sample", sample)
    return calls


def run(s, documents=None, rules=None):
    """Action Preparer and gate, without the business policy (its data is tested on its own)."""
    cfg = get_config()
    cfg["business_policy_enabled"] = False
    cfg["rules"].update(rules or {})
    names = {(r["result"]["doctype"], r["result"]["name"]): r["result"]["data"]
             for r in s["step_results"].values() if (r.get("result") or {}).get("created")}
    rule_context.set_source(rule_context.StaticSource(documents={**names, **(documents or {})}))
    s = {**s, **action_preparer(s)}
    return {**s, **governance_gate(s, cfg=cfg)}


def booked(result):
    return result["governance"]["chosen_action"]["args"]["name"]


@pytest.mark.parametrize("own, name", [("a", WO1), ("b", WO2)])
def test_two_drafts_of_the_same_doctype(models, own, name):
    result = run(state([own], {"a": created(WO1), "b": created(WO2)}, [RUN, decided("a", 6), decided("b", 10)]))
    assert booked(result) == name and models == []
    assert result["status"] == ("escalate" if own == "a" else "auto")


@pytest.mark.parametrize("depends_on, results, history", [
    ([], {}, [RUN]),                                                              # "submit MFG-WO-2026-00001"
    ([], {"a": created(WO1)}, [RUN, decided("a", 10)]),                           # the plan names no draft
    (["a", "b"], {"a": created(WO1), "b": created(WO2)}, [RUN, decided("a", 10), decided("b", 10)]),    # two
    (["u"], {"u": updated(WO1)}, [RUN, decided("u", 10)]),                        # draft of an earlier run
    (["a"], {"a": created(WO1)}, [RUN]),                                          # no confidence known
    (["a"], {"a": created(WO1)}, [decided("a", 10), RUN]),                        # step ids of the run before
    (["a"], {"a": {"status": "failed", "result": None}}, [RUN, decided("a", 10)]),
    (["a"], {"a": created(WO1), "s": submitted(WO1)}, [RUN, decided("a", 10)]),   # already booked
])
def test_without_a_clear_draft_the_models_are_asked(models, depends_on, results, history):
    s = state(depends_on, results, history)
    assert draft_to_submit(s) is None
    result = run(s, documents={("Work Order", WO1): {"name": WO1, "docstatus": 0}})
    assert models == [5]
    assert result["governance"]["n_samples"] == 5 and result["governance"]["conf_consistency"] == 1.0
    assert result["governance"]["draft"] is None and result["governance"]["document"] is None


def test_booked_drafts_in_depends_on_do_not_count(models):
    results = {"a": created(WO1), "s": submitted(WO1), "b": created(WO2)}
    result = run(state(["a", "b"], results, [RUN, decided("a", 10), decided("b", 10)]))
    assert booked(result) == WO2 and models == []


def test_only_the_current_run_counts():
    history = [RUN, decided("a", 10), answered("a"), RUN, decided("a", 6)]
    draft = draft_to_submit(state(["a"], {"a": created(WO1)}, history))
    assert draft == {"doctype": "Work Order", "name": WO1, "confidence": 0.6, "votes": "6/10", "approved": False,
                     "log_id": None}


@pytest.mark.parametrize("history, confidence, status", [
    ([decided("a", 10), decided("u", 7)], 0.7, "escalate"),                       # the lower one counts
    ([decided("a", 7), decided("u", 10)], 0.7, "escalate"),
    ([decided("a", 9), decided("u", 8)], 0.8, "auto"),                            # exactly the threshold
    ([decided("a", 6), answered("a"), decided("u", 7)], 0.7, "escalate"),         # changed after the approval
    ([decided("a", 6), decided("u", 7), answered("u")], 0.6, "escalate"),         # only the change was approved
    ([decided("a", 6), answered("a"), decided("u", 7), answered("u")], 0.6, "auto"),
])
def test_changed_draft(models, history, confidence, status):
    # the booking depends only on the change, the draft is found by its number
    result = run(state(["u"], {"a": created(WO1), "u": updated(WO1)}, [RUN, *history]))
    assert result["governance"]["draft"]["confidence"] == confidence
    assert result["status"] == status and models == []


@pytest.mark.parametrize("history, status", [
    ([decided("a", 6)], "escalate"),
    ([decided("a", 6), answered("a")], "auto"),                                   # approve, select, edit
    ([decided("a", 6), answered("a", "change_requested"), decided("a", 6)], "escalate"),
    ([decided("a", 6), answered("a", "change_requested"), decided("a", 10), answered("a")], "auto"),
])
def test_approval_of_the_draft_counts_for_the_booking(models, history, status):
    assert run(state(["a"], {"a": created(WO1)}, [RUN, *history]))["status"] == status


@pytest.mark.parametrize("depends_on, results, history, log_id", [
    (["a"], {"a": created(WO1)}, [{**decided("a", 6), "log_id": "A"}], "A"),
    (["a"], {"a": created(WO1)}, [{**decided("a", 6), "log_id": "A"}, answered("a")], None),      # has its label
    (["u"], {"a": created(WO1), "u": updated(WO1)},                                               # which one was wrong?
     [{**decided("a", 6), "log_id": "A"}, {**decided("u", 10), "log_id": "U"}], None),
])
def test_which_draft_an_answer_judges(models, depends_on, results, history, log_id):
    assert draft_to_submit(state(depends_on, results, [RUN, *history]))["log_id"] == log_id


def test_judged_draft_only_for_the_content_the_agent_created():
    g = {"draft": {"log_id": "A"}, "document": {"qty": 5}, "rules_checked_at_creation": True}
    assert judged_draft(g, "approve", True) == judged_draft(g, "reject", False) == "A"
    assert judged_draft(g, "select", True) == "A"
    assert judged_draft(g, "cancel", None) is None and judged_draft(g, "reject", None) is None    # no valid answer
    assert judged_draft({**g, "rules_checked_at_creation": False}, "reject", False) is None       # changed in ERPNext
    assert judged_draft({**g, "document": None}, "reject", False) is None                         # not shown
    assert judged_draft({**g, "draft": None}, "reject", False) is None                            # sampled as before


def test_approved_payment_draft_is_asked_again_on_l2(models):
    name = "ACC-PAY-2026-00001"
    results = {"a": created(name, "Payment Entry", party="Ruhr", paid_amount=10.0)}
    history = [RUN, decided("a", 10), answered("a")]
    assert run(state(["a"], results, history, "L2"))["status"] == "escalate"
    assert run(state(["a"], results, history, "L3"))["status"] == "auto"


@pytest.mark.parametrize("level", ["L1", "L2", "L3"])
def test_rules_are_checked_when_booking(models, level):
    # the order in ERPNext is no longer the one of the draft: the rules check it again
    name = "PUR-ORD-2026-00001"
    rows = [{"item_code": "RM-001", "qty": 10, "rate": 1.0}]
    results = {"a": created(name, "Purchase Order", supplier="Ruhr", grand_total=10.0, items=rows)}
    now = {"name": name, "docstatus": 0, "supplier": "Ruhr", "grand_total": 99999.0,
           "items": [{**rows[0], "qty": 99999}]}
    result = run(state(["a"], results, [RUN, decided("a", 10), answered("a")], level),
                 documents={("Purchase Order", name): now}, rules={"escalate_new_supplier": False})

    assert result["status"] == "escalate" and result["prepared_action"] == {}
    assert "amount_over_limit" in result["governance"]["rule_hits"]
    assert result["governance"]["document"]["grand_total"] == 99999.0             # the card shows what is booked


def test_low_confidence_never_asks_for_more_samples(models):
    for level in ("L1", "L2", "L3"):
        assert run(state(["a"], {"a": created(WO1)}, [RUN, decided("a", 1)], level))["status"] != "sampling"


def test_only_the_booked_document_is_authorized(models):
    s = run(state(["a"], {"a": created(WO1)}, [RUN, decided("a", 10)]))
    action = s["prepared_action"]
    assert action["args"] == {"doctype": "Work Order", "name": WO1}
    assert _is_authorized(s, action)
    assert not _is_authorized(s, {**action, "args": {**action["args"], "name": WO2}})


# ------------------------------------------------------------ card and evaluation without a confidence

def test_card_shows_the_content_of_the_draft(models):
    name = "MAT-STE-2026-00080"
    results = {"a": created(name, "Stock Entry", purpose="Manufacture", work_order=WO1, items=[
        {"item_code": "RM-001", "item_name": "Wheat Flour", "qty": 3, "uom": "Kg", "s_warehouse": STORE, "idx": 1}])}
    g = run(state(["a"], results, [RUN, decided("a", 6)]))["governance"]
    text = format_escalation({**g, "type": "escalate"})

    assert text.split("\n") == [
        "Step: Submit it",
        "I need your decision. I was not confident enough when I prepared this draft (6/10 votes for this version). "
        "Please check it before it is booked. Risk: submit.",
        "Proposal:",
        "- Submit Stock Entry",
        f"- Document: {name}",
        "- Purpose: Manufacture",
        f"- Work order: {WO1}",
        f"- 3 Kg × RM-001 (Wheat Flour), From warehouse: {STORE}",
        'Reply with "approve", "reject" or "cancel".',
    ]
    assert "6/10" in format_for_chat(g)
    assert validate_answer({"action": "approve"}, g) is None


def record(risk="submit", conf=None, correct=True, n=0, **extra):
    return {"id": "1", "autonomy_level": "L2", "risk": risk, "decision": "auto", "correct": correct,
            "conf_consistency": conf, "conf_verbal": conf, "n_samples": n, "tool": "erp_submit",
            "reason": "Confidence 0.60 taken from draft X.", "distribution": [], "sample_models": None,
            "sampling_mode": "single", "process_id": "p", "rule_hits": [], **extra}


def test_evaluation_ignores_bookings_without_a_confidence(tmp_path):
    sampled = [record("draft", 1.0, True, 5, tool="erp_create"), record("draft", 0.6, False, 10, tool="erp_create")]
    records = [*sampled, record(), record(correct=False), record(correct=None)]

    report = build_report(records)
    assert report["calibration"] == build_report(sampled)["calibration"]
    assert report["confidence_distribution"] == {0.6: 1, 1.0: 1}
    assert report["total"]["mean_samples"] == 3.0                                 # 15 samples, 5 decisions
    assert "KALIBRIERUNG" in render(report) and render(build_report([record()]))

    assert plot_calibration(records, tmp_path / "all.png") and plot_by_risk(records, tmp_path / "risk.png")
    assert plot_calibration([record()], tmp_path / "x.png") is None
    assert plot_by_risk([record()], tmp_path / "x.png") is None

    analysis = dashboard_service.analysis(records)
    assert analysis["metrics"]["all"]["labelled"] == 2 and analysis["metrics"]["all"]["avg_confidence"] == 0.8
    views = dashboard_service.calibration_views(records)
    assert [curve["n"] for curve in views["risk"]] == [2, 0, 0]


def test_label_tool_and_technical_log_without_a_confidence():
    assert reveal_text(record()) == "  → Konfidenz war –. Confidence 0.60 taken from draft X."
    kind, text = format_event({"event": "governance_decision", "step_id": "s", **record()}, {}, {})
    assert kind == "gate" and "Konfidenz vom Entwurf" in text and "0 Samples" not in text
    assert format_event({"event": "booking_prepared", "step_id": "s", "document": WO1}, {}, {})[0] == "prep"
