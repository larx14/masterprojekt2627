"""
What a rule does on each autonomy level (Governance/config.yaml rule_modes):
block, approve or log. On L3 the agent may make mistakes that a reset can
undo; money, bank details and everything that cannot be taken back stay
protected.

Start: python -m pytest Tests/test_rule_modes.py
"""

from copy import deepcopy
from datetime import date
from unittest.mock import Mock

import pytest
import yaml

from Agent.nodes import human_review_node
from Agent.nodes.executor_node import executor
from Agent.nodes.governance_gate_node import governance_gate, route_after_governance
from Agent.nodes.replanner_node import fallback_reasons
from Governance import config as governance_config
from Governance import decision_log, rule_context
from Governance.report import build_report, render
from Governance.rule_context import StaticSource
from Governance.rules import rule_mode
from policy.loader import get_policy_prompt
from services import process_documents
from Tests.test_processes import BAKE_PLAN, BUY, FULL, PURCHASE, STORE, bake, office  # noqa: F401 (fixture)

C, TODAY = "Masterprojekt", "2027-01-04"
RISKS = {"erp_create": "draft", "erp_update": "draft", "erp_delete": "draft",
         "erp_submit": "submit", "erp_cancel": "submit", "mail_send": "submit"}


@pytest.fixture(autouse=True)
def today(monkeypatch):
    monkeypatch.setattr(rule_context, "_today", lambda: date(2027, 1, 4))


def source(**changes):
    data = dict(
        submitted_orders={"Mill": 3, "New Ltd": 0}, last_rates={"RM-001": 0.8, "RM-003": 1.2},
        submitted_sales={"Old Café": 2}, costs={"FG-001": 0.2}, procurement_commitments=[],
        sales_invoices=[{"company": C, "docstatus": 1, "posting_date": f"2026-{m}-10", "base_net_total": 5000}
                        for m in (10, 11, 12)],
        liquid_balances={C: 20000}, purchase_liabilities={C: {}}, unbilled_commitments={C: {}},
        sales_orders=[], weights={"FG-001": 0.1}, packaging={"RM-001": 25, "RM-002": 25, "RM-003": 25},
        stock={C: {"RM-001": {"actual_qty": 4000, "ordered_qty": 0}, "RM-002": {"actual_qty": 100, "ordered_qty": 0}}},
        consumption={C: {"RM-001": 200, "RM-002": 80}}, minimum_order_values={"Mill": 100})
    return StaticSource(**{**data, **changes})


def order(qty=500, rate=0.8, item="RM-001", supplier="Mill", **row):
    return "erp_create", {"doctype": "Purchase Order", "data": {
        "company": C, "supplier": supplier, "transaction_date": TODAY,
        "items": [{"item_code": item, "qty": qty, "rate": rate, "uom": "Kg", "conversion_factor": 1, **row}]}}


def sale(qty=100, rate=0.5, customer="Old Café"):
    return "erp_create", {"doctype": "Sales Order", "data": {
        "company": C, "customer": customer, "delivery_date": TODAY,
        "items": [{"item_code": "FG-001", "qty": qty, "rate": rate, "conversion_factor": 1}]}}


def payment(amount):
    return "erp_create", {"doctype": "Payment Entry", "data": {
        "company": C, "payment_type": "Pay", "party_type": "Supplier", "party": "Mill", "paid_amount": amount}}


def name(tool, doctype, docname, **args):
    return tool, {"doctype": doctype, "name": docname, **args}


REQUEST = {"name": "MR-1", "docstatus": 1, "company": C, "items": [{"name": "r1", "item_code": "RM-003"}]}
SUBSTITUTE = (order(item="RM-002", rate=0.8, material_request="MR-1", material_request_item="r1"),
              {"documents": {("Material Request", "MR-1"): REQUEST}, "last_rates": {}})
DRAFT = {"name": "PO-7", "docstatus": 0, **order()[1]["data"]}


def gate(action, level, src=None, **state):
    """The state after the gate and its decision log record."""
    tool, args = action
    rule_context.set_source(src or source())
    before = {
        "candidates": [{"tool": tool, "args": deepcopy(args), "valid": True, "missing_info": [], "confidence": 0.9}
                       for _ in range(5)],
        "available_tools": [{"name": tool, "risk": RISKS[tool], "result_fields": {"name": "str"}}],
        "plan": [{"id": "s1", "tool": tool, "description": "x", "status": "pending"}],
        "current_step": 0, "plan_valid": True, "autonomy_level": level, "step_results": {}, "process_id": "p1", **state}
    after = {**before, **governance_gate(before)}
    return after, list(decision_log.get_backend().records.values())[-1]


def run(state):
    """The executor with a tool that always works."""
    tool = Mock()
    tool.invoke.return_value = {"name": "X"}
    return executor(state, registry={state["plan"][0]["tool"]: tool})


def approve(state, monkeypatch, answer=None):
    monkeypatch.setattr(human_review_node, "interrupt", lambda payload: answer or {"action": "approve"})
    return {**state, **human_review_node.human_review(state)}


# ------------------------------------------------------------ L3 logs, L1 and L2 ask

LOOSENED = {
    "invalid_packaging_quantity": (order(qty=130), {}),
    "maximum_stock_coverage_exceeded": (order(qty=3000), {}),
    "substitute_item_not_approved": SUBSTITUTE,
    "minimum_order_value_not_reached": (order(qty=25), {}),
    "price_deviation": (order(rate=1.0), {}),
    "below_cost": (sale(rate=0.1), {}),
    "new_customer": (sale(customer="New Café"), {}),
    "stock_coverage_data_unavailable": (order(), {"consumption": {C: {}}}),
    "packaging_data_unavailable": (order(), {"packaging": {}}),
    "substitute_item_data_unavailable": (order(material_request="MR-9"), {}),
}


@pytest.mark.parametrize("hit", LOOSENED)
def test_l3_runs_through_and_the_violation_is_logged(hit):
    action, data = LOOSENED[hit]
    state, record = gate(action, "L3", source(**data))

    assert state["status"] == "auto" and run(state)["status"] == "execution_succeeded"
    assert record["rule_hits"] == [hit] and record["decision"] == "auto"
    assert hit in record["reason"]
    (warning,) = state["governance"]["business_warnings"]           # for the answer of the agent
    assert not warning.startswith("Rule ")                          # a readable sentence


@pytest.mark.parametrize("level", ["L1", "L2"])
@pytest.mark.parametrize("hit", LOOSENED)
def test_l1_and_l2_ask_a_human_who_can_approve(hit, level, monkeypatch):
    action, data = LOOSENED[hit]
    state, record = gate(action, level, source(**data))

    assert state["status"] == "escalate" and route_after_governance(state) == "review"
    assert record["rule_hits"] == [hit] and run(state)["status"] == "execution_blocked"
    approved = approve(state, monkeypatch)
    assert approved["status"] == "approved" and run(approved)["status"] == "execution_succeeded"


# ------------------------------------------------------------ what stays protected on L3

@pytest.mark.parametrize("hit, action, data, status", [
    ("new_supplier", order(supplier="New Ltd"), {}, "escalate"),
    ("procurement_budget_exceeded", order(), {"procurement_commitments": [
        {"company": C, "docstatus": 1, "name": "o", "transaction_date": TODAY, "base_grand_total": 14800}]}, "escalate"),
    ("outgoing_mail", ("mail_send", {"draft_id": "12"}), {}, "escalate"),
    ("master_data_change", name("erp_update", "Supplier", "Mill", changes={"payment_terms": "0"}),
     {"documents": {("Supplier", "Mill"): {"name": "Mill", "docstatus": 0}}}, "escalate"),
    ("liquidity_reserve_violated", order(), {"liquid_balances": {C: 1000}}, "blocked"),
    ("daily_delivery_capacity_exceeded", sale(qty=9000), {}, "blocked"),
    ("bank_details_change_forbidden", name("erp_update", "Supplier", "Mill", changes={"iban": "DE1"}),
     {"documents": {("Supplier", "Mill"): {"name": "Mill", "docstatus": 0}}}, "blocked"),
    ("business_rule_data_unavailable", order(), {"liquid_balances": None}, "blocked"),
])
def test_money_and_irreversible_steps_stay_protected(hit, action, data, status, monkeypatch):
    monkeypatch.setattr("Agent.tools.mail_tools.load_draft", lambda *args: {"recipient": "mill@example.com"})
    for level in ("L1", "L2", "L3"):
        state, record = gate(action, level, source(**data))
        assert state["status"] == status and hit in record["rule_hits"]
        assert run(state)["status"] == "execution_blocked"


def test_a_protected_rule_wins_over_a_loosened_one(monkeypatch):
    state, record = gate(order(qty=130, supplier="New Ltd"), "L3")
    assert state["status"] == "escalate"
    assert set(record["rule_hits"]) == {"new_supplier", "invalid_packaging_quantity"}
    # the human sees both problems and can still approve
    details = " ".join(state["governance"]["rule_details"])
    assert "New Ltd" in details and "whole number of packages" in details
    assert run(approve(state, monkeypatch))["status"] == "execution_succeeded"


def test_violation_of_a_step_that_did_not_run_is_no_warning():
    state, record = gate(order(qty=130), "L3", source(liquid_balances={C: 1000}))
    assert state["status"] == "blocked" and "invalid_packaging_quantity" in record["rule_hits"]
    assert state["governance"]["business_warnings"] == []


# ------------------------------------------------------------ payments need an invoice

def booking(paid=300, allocated=300, invoice="PI-1", **changes):
    """Booking the draft of a payment: (action, rule data)."""
    draft = {"name": "PE-1", "docstatus": 0, "company": C, "payment_type": "Pay", "party_type": "Supplier",
             "party": "Mill", "paid_amount": paid, "paid_from_account_currency": "EUR",
             "paid_to_account_currency": "EUR", "references": [
                 {"reference_doctype": "Purchase Invoice", "reference_name": invoice, "allocated_amount": allocated}],
             **changes}
    return name("erp_submit", "Payment Entry", "PE-1"), {
        "documents": {("Payment Entry", "PE-1"): draft}, "purchase_liabilities": {C: {"PI-1": 300}}}


def test_payment_of_an_invoice_runs_on_l3():
    action, data = booking()
    state, record = gate(action, "L3", source(**data))
    assert state["status"] == "auto" and record["rule_hits"] == []
    assert run(state)["status"] == "execution_succeeded"


@pytest.mark.parametrize("changes", [
    {"references": []}, {"allocated": 100},                         # nothing or only a part is covered
    {"references": [{"reference_doctype": "Purchase Order", "reference_name": "PO-1", "allocated_amount": 300}]}])
def test_payment_without_invoice(changes, monkeypatch):
    action, data = booking(**changes)
    state, _ = gate(action, "L3", source(**data))
    # L3: no human, the Replanner is told how to do it right
    assert state["status"] == "blocked" and route_after_governance(state) == "replan"
    assert "Purchase Invoice -> Payment Entry" in " ".join(fallback_reasons(state))
    assert run(state)["status"] == "execution_blocked"

    state, _ = gate(action, "L2", source(**data))
    assert state["status"] == "escalate"
    assert run(approve(state, monkeypatch))["status"] == "execution_succeeded"


@pytest.mark.parametrize("data, hits", [
    ({"payment_type": "Pay", "party_type": "Supplier", "party": "Mill"}, ["payment_without_invoice"]),
    ({"payment_type": "Pay", "party_type": "Employee", "party": "E-1"}, ["payment_without_invoice"]),
    ({"party_type": "Supplier", "party": "Mill"}, ["payment_without_invoice"]),      # type left out
    ({"payment_type": "Receive", "party_type": "Customer", "party": "Old Café"}, []),
    ({"party_type": "Customer", "party": "Old Café"}, [])])
def test_already_the_draft_of_a_payment_is_checked(data, hits):
    action = ("erp_create", {"doctype": "Payment Entry", "data": {"company": C, "paid_amount": 50, **data}})
    state, record = gate(action, "L3")
    assert record["rule_hits"] == hits and state["status"] == ("blocked" if hits else "auto")


# ------------------------------------------------------------ stock changes need a reference

def stock_entry(**data):
    return "erp_create", {"doctype": "Stock Entry", "data": {"company": C, "stock_entry_type": "Material Issue", **data}}


@pytest.mark.parametrize("action, hits", [
    (stock_entry(items=[{"item_code": "RM-001", "qty": 10, "uom": "Kg"}]), ["stock_without_reference"]),
    (stock_entry(items=[{"item_code": "FG-001", "qty": 1, "material_request": "MR-1"},
                        {"item_code": "FG-003", "qty": 1}]), ["stock_without_reference"]),
    (stock_entry(work_order="WO-1", items=[{"item_code": "RM-001", "qty": 3}]), []),
    (stock_entry(items=[{"item_code": "FG-001", "qty": 1, "material_request": "MR-1"}]), [])])
def test_stock_entry_without_reference(action, hits, monkeypatch):
    state, record = gate(action, "L3")
    assert state["status"] == "auto" and record["rule_hits"] == hits
    assert bool(state["governance"]["business_warnings"]) is bool(hits)
    state, _ = gate(action, "L2")
    assert state["status"] == ("escalate" if hits else "auto")
    if hits:
        assert run(approve(state, monkeypatch))["status"] == "execution_succeeded"


def test_booking_an_existing_stock_entry_knows_its_work_order():
    draft = {"name": "STE-1", "docstatus": 0, "company": C, "work_order": "WO-1", "items": [{"item_code": "RM-001", "qty": 3}]}
    action = name("erp_submit", "Stock Entry", "STE-1")
    for doc, hits in ((draft, []), ({**draft, "work_order": None}, ["stock_without_reference"])):
        assert gate(action, "L3", source(documents={("Stock Entry", "STE-1"): doc}))[1]["rule_hits"] == hits


# ------------------------------------------------------------ amounts

@pytest.mark.parametrize("level, amount, status", [
    ("L2", 5000, "auto"), ("L2", 5010, "escalate"),
    ("L3", 5010, "auto"), ("L3", 7500, "auto"), ("L3", 7530, "escalate")])
def test_amount_limit_per_level(level, amount, status):
    state, _ = gate(order(item="RM-003", qty=amount / 1.2 // 25 * 25, rate=amount / (amount / 1.2 // 25 * 25)), level)
    assert state["status"] == status
    if status == "auto":
        assert run(state)["status"] == "execution_succeeded"        # the second check knows the limit, too


@pytest.mark.parametrize("amount, status", [(5000, "auto"), (5001, "escalate")])
def test_payments_keep_the_lower_limit_on_l3(amount, status):
    action = payment(amount)
    action[1]["data"]["references"] = [
        {"reference_doctype": "Purchase Invoice", "reference_name": "PI-1", "allocated_amount": amount}]
    assert gate(action, "L3")[0]["status"] == status


# ------------------------------------------------------------ cancel and delete

CANCEL_ORDER, CANCEL_INVOICE = name("erp_cancel", "Purchase Order", "PO-7", reason="x"), name(
    "erp_cancel", "Purchase Invoice", "PI-7", reason="x")
DELETE = name("erp_delete", "Purchase Order", "PO-7")


@pytest.mark.parametrize("action, own, l3, l2", [
    (CANCEL_ORDER, True, "auto", "escalate"), (CANCEL_ORDER, False, "escalate", "escalate"),
    (CANCEL_INVOICE, True, "escalate", "escalate"),                 # reverses accounting entries
    (name("erp_cancel", "Payment Entry", "PE-7", reason="x"), True, "escalate", "escalate"),
    (DELETE, True, "auto", "escalate"), (DELETE, False, "blocked", "blocked"),
    (name("erp_delete", "Supplier", "Mill"), True, "blocked", "blocked")])
def test_only_documents_of_the_own_process(action, own, l3, l2, monkeypatch):
    process_documents.register("p1" if own else "another", action[1]["doctype"], action[1]["name"])
    for level, status in (("L3", l3), ("L2", l2)):
        state, _ = gate(action, level)
        assert state["status"] == status
        assert state["governance"]["business_warnings"] == []       # allowed, no violation
        if status == "auto":
            assert run(state)["status"] == "execution_succeeded"
        if status == "escalate":
            assert run(approve(state, monkeypatch))["status"] == "execution_succeeded"


def test_document_of_this_run_is_known_without_the_database(monkeypatch):
    monkeypatch.setattr(process_documents, "find_process", Mock(side_effect=RuntimeError("no database")))
    created = {"s0": {"status": "completed", "result": {"created": True, "doctype": "Purchase Order", "name": "PO-7"}}}
    assert gate(DELETE, "L3", step_results=created)[0]["status"] == "auto"
    assert gate(DELETE, "L3")[0]["status"] == "blocked"              # unknown counts as not ours


# ------------------------------------------------------------ change a draft order

@pytest.mark.parametrize("qty, hits", [(600, []), (610, ["invalid_packaging_quantity"]),
                                       (3000, ["maximum_stock_coverage_exceeded"])])
def test_draft_order_can_be_changed_and_the_new_quantity_is_checked(qty, hits):
    change = name("erp_update", "Purchase Order", "PO-7", changes={"items": [{"item_code": "RM-001", "qty": qty}]})
    state, record = gate(change, "L3", source(documents={("Purchase Order", "PO-7"): DRAFT}))
    assert state["status"] == "auto" and record["rule_hits"] == hits
    assert run(state)["status"] == "execution_succeeded"


# ------------------------------------------------------------ a whole purchase

def purchase(office, level, qty):  # noqa: F811
    answers = {**BUY, "mr_new": {"doctype": "Material Request", "data": {
        "material_request_type": "Purchase", "company": C,
        "items": [{"item_code": "RM-004", "qty": qty, "schedule_date": TODAY, "warehouse": STORE}]}}}
    o = office({("RM-004", STORE): 5}, {"purchase_to_pay": PURCHASE}, answers, level)
    pid = o.new("T01 Einkauf")
    return o, pid, o.say(pid, f"Bestelle {qty} Kg Hefe.")


@pytest.mark.parametrize("qty, hit", [(7.3, "invalid_packaging_quantity"), (250, "maximum_stock_coverage_exceeded")])
def test_whole_purchase_with_a_mistake(office, qty, hit):  # noqa: F811
    # L3: ordered with the mistake, the agent waits for the goods
    o, pid, _ = purchase(office, "L3", qty)
    assert o.waits_for(pid) == "goods_received" and o.bakery.created == ["Material Request", "Purchase Order"]
    (bought,) = [d for (t, _), d in o.bakery.docs.items() if t == "Purchase Order"]
    assert bought["docstatus"] == 1 and bought["items"][0]["qty"] == qty

    report = build_report(o.decisions())
    assert report["by_level"]["L3"]["rule_violations"] == {hit: 1}       # draft and booking: one mistake
    assert hit.replace("_", " ") in render(report)


def test_whole_purchase_up_to_the_payment_needs_nobody_on_l3(office):  # noqa: F811
    o, pid, _ = purchase(office, "L3", 10)
    o.warehouse("in", "PUR-ORD-2026-00001")
    o.say(pid, "Rechnung manuell freigeben")
    paid = o.bakery.docs[("Payment Entry", "ACC-PAY-2026-00001")]
    assert paid["docstatus"] == 1 and paid["references"][0]["reference_name"] == "ACC-PINV-2026-00001"
    assert {d["decision"] for d in o.decisions()} == {"auto"}
    assert [d["rule_hits"] for d in o.decisions() if d["rule_hits"]] == []


def test_production_with_its_stock_entries_breaks_no_rule(office):  # noqa: F811
    o = office(FULL, BAKE_PLAN, bake("FG-003", 50), "L3")
    pid = o.new("Brezeln")
    o.say(pid, "Backe 50 Brezeln.")
    o.say(pid, "fertig")
    assert o.bakery.created == ["Work Order", "Stock Entry", "Stock Entry"]
    assert [d["rule_hits"] for d in o.decisions() if d["rule_hits"]] == []


def test_the_same_mistake_is_shown_to_a_human_on_l2(office):  # noqa: F811
    o, pid, answer = purchase(office, "L2", 7.3)
    assert o.bakery.created == ["Material Request"] and "whole number of packages" in answer
    while o.waits_for(pid) != "goods_received":
        assert "I need your decision" in o.last(pid)
        o.say(pid, "ja")
    assert o.bakery.created == ["Material Request", "Purchase Order"]
    assert build_report(o.decisions())["total"]["rule_violations"] == {}


# ------------------------------------------------------------ configuration

def test_rules_without_an_entry_work_as_before():
    assert rule_mode("liquidity_reserve_violated", "L3", {}) == "block"
    assert rule_mode("new_supplier", "L3", {}) == "approve"
    assert rule_mode("below_cost", "L2", governance_config.get_config()) == "approve"


@pytest.mark.parametrize("change", [
    {"rule_modes": {"below_cost": {"L3": "ignore"}}}, {"rule_modes": {"below_cost": {"L4": "log"}}},
    {"rule_modes": {"below_cost": "log"}}, {"level_max_amount": {"L3": 0}}, {"level_max_amount": {"L4": 1}}])
def test_a_typo_in_the_configuration_is_reported(change, tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({**governance_config.get_config(), **change}), encoding="utf-8")
    with pytest.raises(ValueError, match="rule_modes|level_max_amount"):
        governance_config.get_config(path)


def test_the_planner_knows_the_limits():
    prompt = get_policy_prompt()
    for text in ("RM-001: stock plus open orders last at most 30 days", "RM-004: stock plus open orders last at most 7 days",
                 "at most 800 kg per day", "Substitute for RM-001: only RM-016"):
        assert text in prompt
