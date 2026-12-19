"""
Tests for the rule data loader (Governance/rule_context.py).
No ERPNext: the data comes from a StaticSource.
"""

from Governance.config import get_config
from Governance.rule_context import StaticSource, build, rule_subject, unchanged_since_create
from Governance.rules import check_rules, describe_hits

CFG = get_config()
RULES = {**CFG["rules"], "max_amount": 1000}   # fixed limit, independent of config.yaml

PO_DOC = {"name": "PUR-ORD-1", "doctype": "Purchase Order", "docstatus": 0,
          "supplier": "SUP-MILL", "grand_total": 1500.0, "modified": "2026-12-04 10:00",
          "items": [{"item_code": "RM-001", "qty": 1000, "rate": 1.5, "conversion_factor": 1,
                     "name": "row-1", "warehouse": "Stores"}]}


def create_po(supplier="SUP-MILL", rate=0.8, qty=50, **item):
    return {"tool": "erp_create",
            "args": {"doctype": "Purchase Order",
                     "data": {"supplier": supplier,
                              "items": [{"item_code": "RM-001", "qty": qty, "rate": rate, **item}]}}}


def submit(name="PUR-ORD-1", doctype="Purchase Order"):
    return {"tool": "erp_submit", "args": {"doctype": doctype, "name": name}}


def hits(ctx):
    return check_rules(ctx.action, "draft", ctx.facts, RULES)


# ------------------------------------------------------------ create

def test_unknown_supplier_and_last_prices_are_loaded():
    source = StaticSource(submitted_orders={"SUP-OTHER": 3}, last_rates={"RM-001": 0.8})
    ctx = build(create_po(rate=1.0), "draft", {}, CFG, source)

    assert ctx.error is None
    assert ctx.facts["known_suppliers"] == []
    assert ctx.facts["last_prices"] == {"RM-001": 0.8}
    assert hits(ctx) == ["new_supplier", "price_deviation"]


def test_known_supplier_and_same_price_do_not_fire():
    source = StaticSource(submitted_orders={"SUP-MILL": 1}, last_rates={"RM-001": 0.8})
    ctx = build(create_po(), "draft", {}, CFG, source)
    assert ctx.facts["known_suppliers"] == ["SUP-MILL"]
    assert hits(ctx) == []


def test_no_purchase_history_means_no_price_rule():
    source = StaticSource(submitted_orders={"SUP-MILL": 1}, last_rates={"RM-001": 0})
    ctx = build(create_po(rate=5.0), "draft", {}, CFG, source)
    assert ctx.facts["last_prices"] == {}
    assert hits(ctx) == []


def test_explicit_facts_win_and_erpnext_is_not_asked():
    source = StaticSource(error="ERPNext down")
    facts = {"known_suppliers": ["SUP-MILL"], "last_prices": {"RM-001": 0.8}}
    ctx = build(create_po(), "draft", {"facts": facts}, CFG, source)
    assert ctx.error is None and source.calls == []
    assert ctx.facts["known_suppliers"] == ["SUP-MILL"]


def test_rule_data_is_not_written_into_the_state_facts():
    state = {"facts": {"answer": "ja"}}
    build(create_po(), "draft", state, CFG, StaticSource(submitted_orders={}))
    assert state["facts"] == {"answer": "ja"}


def test_read_actions_load_nothing():
    source = StaticSource(error="ERPNext down")
    ctx = build({"tool": "erp_search", "args": {"doctype": "Supplier"}}, "read", {}, CFG, source)
    assert ctx.error is None and source.calls == []


def test_payment_entry_party_is_the_supplier():
    pe = {"tool": "erp_create",
          "args": {"doctype": "Payment Entry",
                   "data": {"party_type": "Supplier", "party": "SUP-NEW", "paid_amount": 400}}}
    ctx = build(pe, "draft", {}, CFG, StaticSource(submitted_orders={}))
    assert hits(ctx) == ["new_supplier"]
    assert "SUP-NEW" in describe_hits(["new_supplier"], ctx.action, ctx.facts, RULES)[0]


# ------------------------------------------------------------ submit

def test_submit_loads_the_document_so_the_amount_is_checked():
    source = StaticSource(documents={("Purchase Order", "PUR-ORD-1"): PO_DOC},
                          submitted_orders={"SUP-MILL": 2}, last_rates={"RM-001": 1.5})
    ctx = build(submit(), "submit", {}, CFG, source)

    assert ctx.error is None and not ctx.checked_at_creation
    assert ctx.action["args"]["data"]["grand_total"] == 1500.0
    assert "row-1" not in str(ctx.action)          # only the fields the rules need
    assert check_rules(ctx.action, "submit", ctx.facts, RULES) == ["amount_over_limit"]


def test_submit_of_an_unchanged_own_draft_is_not_checked_again():
    step_results = {"s3": {"status": "completed",
                           "result": {"created": True, "doctype": "Purchase Order",
                                      "name": "PUR-ORD-1", "data": PO_DOC}}}
    source = StaticSource(documents={("Purchase Order", "PUR-ORD-1"): PO_DOC})
    ctx = build(submit(), "submit", {"step_results": step_results}, CFG, source)
    assert ctx.checked_at_creation is True


def test_submit_of_a_changed_draft_is_checked():
    changed = {**PO_DOC, "grand_total": 3000.0}
    step_results = {"s3": {"status": "completed",
                           "result": {"created": True, "doctype": "Purchase Order",
                                      "name": "PUR-ORD-1", "data": PO_DOC}}}
    source = StaticSource(documents={("Purchase Order", "PUR-ORD-1"): changed})
    ctx = build(submit(), "submit", {"step_results": step_results}, CFG, source)
    assert ctx.checked_at_creation is False
    assert ctx.action["args"]["data"]["grand_total"] == 3000.0


def test_missing_document_and_erpnext_errors_are_reported():
    ctx = build(submit("PUR-ORD-404"), "submit", {}, CFG, StaticSource())
    assert "LookupError" in ctx.error

    ctx = build(create_po(), "draft", {}, CFG, StaticSource(error="ERPNext down"))
    assert "ERPNext down" in ctx.error
    assert ctx.action == create_po()


# ------------------------------------------------------------ helpers

def test_rule_subject_and_change_detection():
    subject = rule_subject(PO_DOC)
    assert set(subject) == {"supplier", "grand_total", "items", "docstatus",}
    assert subject["items"] == [{"item_code": "RM-001", "qty": 1000, "rate": 1.5, "conversion_factor": 1, "warehouse": "Stores",}]
    assert unchanged_since_create(None, "Purchase Order", "PUR-ORD-1", subject) is False

