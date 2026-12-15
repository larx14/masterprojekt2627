"""
Change, cancel and delete documents (Agent/tools/change_tools.py) and the
Sales Order line change (order_tools). No ERPNext: fake client in memory.
"""

from copy import deepcopy

from Agent.nodes.executor_node import build_expected_state
from Agent.tools import change_tools, order_tools
from Agent.tools.erpnext_client import ERPNextError
from Agent.tools.register_tools import create_tool_registry
from Governance.config import get_config
from Governance.rule_context import StaticSource, build
from Governance.rules import check_rules

RULES = {**get_config()["rules"], "max_amount": 100}


class FakeERP:
    def __init__(self, *docs):
        self.docs = {(d["doctype"], d["name"]): deepcopy(d) for d in docs}
        self.calls = []

    def get_doc(self, doctype, name):
        doc = self.docs.get((doctype, name))
        return deepcopy(doc) if doc else None

    def update_doc(self, doctype, name, data):
        self.calls.append(("update", name, data))
        self.docs[(doctype, name)].update(deepcopy(data))
        return self.get_doc(doctype, name)

    def cancel_doc(self, doctype, name):
        self.calls.append(("cancel", name))
        if self.docs[(doctype, name)].get("linked"):
            raise ERPNextError("Cannot cancel because Delivery Note MAT-DN-1 is linked")
        self.docs[(doctype, name)]["docstatus"] = 2

    def delete_doc(self, doctype, name):
        self.calls.append(("delete", name))
        del self.docs[(doctype, name)]

    def call_method(self, method, data):
        self.calls.append(("method", method, data))
        import json
        doc = self.docs[(data["parent_doctype"], data["parent_doctype_name"])]
        for row, new in zip(doc["items"], json.loads(data["trans_items"])):
            row["qty"], row["rate"] = new["qty"], new["rate"]


def use(monkeypatch, erp):
    for name in ("get_doc", "update_doc", "cancel_doc", "delete_doc", "call_method"):
        monkeypatch.setattr(change_tools.client, name, getattr(erp, name))


SO_DRAFT = {"doctype": "Sales Order", "name": "SAL-ORD-1", "docstatus": 0, "customer": "Grugapark Bistro",
            "delivery_date": "2026-12-15",
            "items": [{"name": "r1", "item_code": "FG-003", "qty": 30, "rate": 0.7, "amount": 21}]}
SO_BOOKED = {**SO_DRAFT, "name": "SAL-ORD-2", "docstatus": 1,
             "items": [{"name": "r1", "item_code": "FG-003", "qty": 30, "rate": 0.7, "delivered_qty": 10,
                        "delivery_date": "2026-12-15", "conversion_factor": 1}]}


def test_registered_with_risk():
    specs = {s["name"]: s for s in create_tool_registry().get_specs()}
    assert specs["erp_update"]["risk"] == "draft"
    assert specs["erp_delete"]["risk"] == "draft"
    assert specs["erp_cancel"]["risk"] == "submit"
    assert specs["erp_update_sales_order"]["risk"] == "submit"


# ------------------------------------------------------------ update

def test_update_draft_fields_and_lines(monkeypatch):
    erp = FakeERP(SO_DRAFT)
    use(monkeypatch, erp)
    result = change_tools.run_change_tool("erp_update", {
        "doctype": "Sales Order", "name": "SAL-ORD-1",
        "changes": {"delivery_date": "2026-12-18",
                    "items": [{"item_code": "FG-003", "qty": 40}, {"item_code": "FG-001", "qty": 20, "rate": 0.35}]}})
    assert result["status"] == "completed", result
    doc = erp.docs[("Sales Order", "SAL-ORD-1")]
    assert doc["delivery_date"] == "2026-12-18"
    assert {r["item_code"]: r["qty"] for r in doc["items"]} == {"FG-003": 40, "FG-001": 20}
    assert doc["items"][0]["rate"] == 0.7          # untouched field kept


def test_update_removes_line_with_qty_zero_but_not_the_last(monkeypatch):
    erp = FakeERP(SO_DRAFT)
    use(monkeypatch, erp)
    result = change_tools.run_change_tool("erp_update", {
        "doctype": "Sales Order", "name": "SAL-ORD-1", "changes": {"items": [{"item_code": "FG-003", "qty": 0}]}})
    assert result["status"] == "failed" and "erp_delete" in result["errors"][0]


def test_update_refuses_submitted_and_protected(monkeypatch):
    use(monkeypatch, FakeERP(SO_DRAFT, SO_BOOKED))
    booked = change_tools.run_change_tool("erp_update", {
        "doctype": "Sales Order", "name": "SAL-ORD-2", "changes": {"delivery_date": "2026-12-20"}})
    assert booked["status"] == "failed" and "not a draft" in booked["errors"][0]
    protected = change_tools.run_change_tool("erp_update", {
        "doctype": "Sales Order", "name": "SAL-ORD-1", "changes": {"docstatus": 1}})
    assert protected["status"] == "failed"


def test_submitted_sales_order_line(monkeypatch):
    erp = FakeERP(SO_BOOKED)
    for name in ("get_doc", "call_method", "update_doc"):
        monkeypatch.setattr(order_tools.client, name, getattr(erp, name))
    ok = order_tools.run_order_tool("erp_update_sales_order",
                                    {"sales_order": "SAL-ORD-2", "item_code": "FG-003", "qty": 40, "rate": 0})
    assert ok["status"] == "completed", ok
    assert ok["result"]["new_qty"] == 40 and ok["result"]["doctype"] == "Sales Order"
    sent = erp.calls[-1][2]
    assert sent["parent_doctype"] == "Sales Order" and "delivery_date" in sent["trans_items"]
    too_low = order_tools.run_order_tool("erp_update_sales_order",
                                         {"sales_order": "SAL-ORD-2", "item_code": "FG-003", "qty": 5, "rate": 0})
    assert too_low["status"] == "failed" and "delivered" in too_low["errors"][0]


# ------------------------------------------------------------ cancel / delete

def test_cancel_submitted(monkeypatch):
    erp = FakeERP(SO_BOOKED)
    use(monkeypatch, erp)
    result = change_tools.run_change_tool("erp_cancel", {"doctype": "Sales Order", "name": "SAL-ORD-2",
                                                         "reason": "Kunde hat abgesagt"})
    assert result["status"] == "completed" and erp.docs[("Sales Order", "SAL-ORD-2")]["docstatus"] == 2


def test_cancel_with_linked_document_explains(monkeypatch):
    erp = FakeERP({**SO_BOOKED, "linked": True})
    use(monkeypatch, erp)
    result = change_tools.run_change_tool("erp_cancel", {"doctype": "Sales Order", "name": "SAL-ORD-2", "reason": ""})
    assert result["status"] == "failed" and "linked" in result["errors"][0]


def test_cancel_draft_is_refused(monkeypatch):
    use(monkeypatch, FakeERP(SO_DRAFT))
    result = change_tools.run_change_tool("erp_cancel", {"doctype": "Sales Order", "name": "SAL-ORD-1", "reason": ""})
    assert result["status"] == "failed" and "erp_delete" in result["errors"][0]


def test_delete_only_drafts(monkeypatch):
    erp = FakeERP(SO_DRAFT, SO_BOOKED)
    use(monkeypatch, erp)
    assert change_tools.run_change_tool("erp_delete", {"doctype": "Sales Order", "name": "SAL-ORD-1"})["status"] == "completed"
    assert ("Sales Order", "SAL-ORD-1") not in erp.docs
    refused = change_tools.run_change_tool("erp_delete", {"doctype": "Sales Order", "name": "SAL-ORD-2"})
    assert refused["status"] == "failed" and ("Sales Order", "SAL-ORD-2") in erp.docs


def test_delete_failure_is_unconfirmed(monkeypatch):
    erp = FakeERP(SO_DRAFT)
    use(monkeypatch, erp)

    def boom(doctype, name):
        raise ERPNextError("timeout")
    monkeypatch.setattr(change_tools.client, "delete_doc", boom)
    assert change_tools.run_change_tool("erp_delete", {"doctype": "Sales Order", "name": "SAL-ORD-1"})["status"] == "unconfirmed"


# ------------------------------------------------------------ governance / evaluator

def test_cancel_always_needs_a_human():
    action = {"tool": "erp_cancel", "args": {"doctype": "Sales Order", "name": "SAL-ORD-2", "reason": "x"}}
    ctx = build(action, "submit", {}, {"rules": RULES}, StaticSource())
    assert check_rules(ctx.action, "submit", ctx.facts, RULES) == ["cancel_document"]


def test_update_is_checked_with_the_new_values():
    action = {"tool": "erp_update", "args": {"doctype": "Sales Order", "name": "SAL-ORD-1",
                                             "changes": {"items": [{"item_code": "FG-003", "qty": 300}]}}}
    draft = {**SO_DRAFT, "grand_total": 21.0}          # old total from ERPNext
    source = StaticSource(documents={("Sales Order", "SAL-ORD-1"): draft}, submitted_sales={"Grugapark Bistro": 3})
    ctx = build(action, "draft", {}, {"rules": RULES}, source)
    # 300 x 0.70 = 210 > limit 100 (the old draft had 21)
    assert check_rules(ctx.action, "draft", ctx.facts, RULES) == ["amount_over_limit"]


def test_expected_state_for_the_evaluator():
    assert build_expected_state("erp_delete", {"doctype": "Sales Order", "name": "X"}, {})["expected_exists"] is False
    assert build_expected_state("erp_cancel", {"doctype": "Sales Order", "name": "X"}, {})["expected_fields"] == {"docstatus": 2}
    assert build_expected_state("erp_update", {"doctype": "Sales Order", "name": "X"}, {})["remember"] is False


# ------------------------------------------------------------ Work Order, off_playbook per level

def test_work_order_gets_default_bom_and_erp_date(monkeypatch):
    from Agent.tools import erp_create
    monkeypatch.setattr(erp_create.client, "get_list",
                        lambda doctype, filters, fields, limit=0: [{"name": "FG-003", "default_bom": "BOM-FG-003-001"}])
    data = erp_create.complete_work_order({"production_item": "FG-003", "qty": 30,
                                           "planned_start_date": "2026-12-14T16:51:00+01:00"})
    assert data["bom_no"] == "BOM-FG-003-001"
    assert data["planned_start_date"] == "2026-12-14 16:51:00"
    assert erp_create._erp_datetime("2026-12-14T16:51") == "2026-12-14 16:51:00"


def test_work_order_without_bom_fails(monkeypatch):
    from Agent.tools import erp_create
    monkeypatch.setattr(erp_create.client, "get_list",
                        lambda doctype, *a, **k: [{"name": "FG-099", "default_bom": None}] if doctype == "Item" else [])
    result = erp_create.run_create_tool("erp_create", {"doctype": "Work Order",
                                                        "data": {"production_item": "FG-099", "qty": 1}})
    assert result["status"] == "failed" and "BOM" in result["errors"][0]


def test_off_playbook_escalates_per_level():
    from Agent.nodes.governance_gate_node import off_playbook_escalates
    assert off_playbook_escalates({"escalate_off_playbook": ["L1", "L2"]}, "L2")
    assert not off_playbook_escalates({"escalate_off_playbook": ["L1", "L2"]}, "L3")
    assert off_playbook_escalates({"escalate_off_playbook": True}, "L3")
    assert not off_playbook_escalates({"escalate_off_playbook": False}, "L1")


def test_work_order_by_item_name_and_active_bom(monkeypatch):
    """'Soft Pretzels' -> FG-003; no default BOM set -> the active submitted BOM."""
    from Agent.tools import erp_create

    def get_list(doctype, filters, fields, limit=0):
        if doctype == "Item":
            return [] if filters[0][0] == "name" else [{"name": "FG-003", "default_bom": None}]
        if ["is_default", "=", 1] in filters:
            return []
        return [{"name": "BOM-FG-003-001"}]

    monkeypatch.setattr(erp_create.client, "get_list", get_list)
    data = erp_create.complete_work_order({"production_item": "Soft Pretzels", "qty": 30})
    assert data["production_item"] == "FG-003" and data["bom_no"] == "BOM-FG-003-001"
