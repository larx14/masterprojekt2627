"""
Units of the item rows: 25 Kg = 1 Bag, but 25 Kg != 25 Bag
(Governance/units.py, fingerprint.in_stock_units, chat_format).
"""

import pytest

from Agent.nodes.governance_gate_node import governance_gate
from Governance import decision_log, rule_context
from Governance.chat_format import action_lines
from Governance.confidence import score
from Governance.config import get_config
from Governance.labels import same_as_proposal
from Governance.units import with_unit_factors


IGNORE = get_config()["ignore_fields"]
FLOUR = {"name": "RM-001", "stock_uom": "Kg", "uoms": [
    {"uom": "Kg", "conversion_factor": 1}, {"uom": "Bag", "conversion_factor": 25}]}
ROLL = {"name": "FG-001", "stock_uom": "Nos", "sales_uom": "Box", "uoms": [
    {"uom": "Nos", "conversion_factor": 1}, {"uom": "Box", "conversion_factor": 20}]}


def get_doc(doctype, name):
    return {"RM-001": FLOUR, "FG-001": ROLL}.get(name)


def order(qty, uom=None, rate=0.6, doctype="Purchase Order", item="RM-001", **row):
    row = {"item_code": item, "qty": qty, "rate": rate, **row}
    if uom:
        row["uom"] = uom
    return {"tool": "erp_create", "valid": True, "missing_info": [], "confidence": 0.9, "reason": "test",
            "args": {"doctype": doctype, "data": {"supplier": "Rhineland Mill", "items": [row]}}}


def scored(*candidates, reference=None):
    return score(with_unit_factors(list(candidates), get_doc), IGNORE, reference)


def row_of(result):
    return result["representative"]["args"]["data"]["items"][0]


def test_same_number_in_another_unit_is_another_decision():
    result = scored(*[order(25, "Kg")] * 4, order(25, "Bag"))
    assert result["conf_consistency"] == 0.8
    assert (row_of(result)["qty"], row_of(result)["uom"]) == (25, "Kg")


@pytest.mark.parametrize("other", [
    order(1, "Bag", rate=15), order(25), order(25, "kg"), order(25, "Kg", conversion_factor=1)])
def test_same_quantity_is_the_same_decision(other):
    assert scored(*[order(25, "Kg")] * 4, other)["conf_consistency"] == 1.0


def test_same_quantity_at_another_price_is_another_decision():
    assert scored(*[order(25, "Kg")] * 4, order(1, "Bag", rate=0.6))["conf_consistency"] == 0.8


def test_unknown_unit_is_its_own_decision():
    assert scored(*[order(25, "Kg")] * 4, order(25, "Sack"))["conf_consistency"] == 0.8


def test_wrong_factor_of_a_sample_is_corrected_and_nothing_else_changes():
    original = order(25, "Bag", conversion_factor=1)
    (fixed,) = with_unit_factors([original], get_doc)
    assert fixed["args"]["data"]["items"][0] == {**original["args"]["data"]["items"][0], "conversion_factor": 25}
    assert original["args"]["data"]["items"][0]["conversion_factor"] == 1       # input unchanged
    (same,) = with_unit_factors([order(1, "Bag", rate=15)], get_doc)
    assert same["args"] == order(1, "Bag", rate=15)["args"]                     # no factor added


def test_sales_row_without_a_unit_is_in_the_sales_unit():
    def sale(qty, uom=None, rate=7):
        return order(qty, uom, rate, "Sales Order", "FG-001")
    assert scored(*[sale(2, "Box")] * 4, sale(2))["conf_consistency"] == 1.0
    assert scored(*[sale(2, "Box")] * 4, sale(2, "Nos"))["conf_consistency"] == 0.8


def test_draft_from_erpnext_in_bags():
    draft = {"supplier": "Rhineland Mill", "items": [
        {"item_code": "RM-001", "qty": 2, "uom": "Bag", "conversion_factor": 25, "rate": 15}]}
    copy, short = order(2, "Bag", rate=15), order(50, "Kg", rate=0.6)
    assert scored(copy, short, reference=draft)["conf_consistency"] == 1.0
    assert scored(copy, order(2, "Kg", rate=15), reference=draft)["conf_consistency"] == 0.5


def test_every_item_is_read_once_and_erpnext_errors_do_not_stop_the_gate():
    calls = []

    def broken(doctype, name):
        calls.append(name)
        raise ConnectionError("ERPNext not reachable")

    candidates = with_unit_factors([order(25, "Kg")] * 4 + [order(25, "Bag")], broken)
    assert calls == ["RM-001"]
    assert score(candidates, IGNORE)["conf_consistency"] == 0.8        # still not the same


def test_actions_without_item_rows_are_unchanged():
    submit = {"tool": "erp_submit", "args": {"doctype": "Purchase Order", "name": "PUR-ORD-2026-00001"}}
    odd = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {"items": ["qty: 5"]}}}
    assert with_unit_factors([submit, odd], get_doc) == [submit, odd]


def test_edit_of_the_unit_counts_as_a_correction():
    proposal, edited = order(25, "Kg"), order(25, "Bag")
    assert same_as_proposal("edit", proposal, edited, ignore_fields=IGNORE) is False
    assert same_as_proposal("edit", proposal, order(25, "Kg"), ignore_fields=IGNORE) is True


def test_gate_logs_the_disagreement():
    rule_context.set_source(rule_context.StaticSource(documents={("Item", "RM-001"): FLOUR}))
    step = {"id": "s1", "tool": "erp_create", "description": "Create the order"}
    state = {"plan": [step], "current_step": 0, "autonomy_level": "L1",
             "available_tools": [{"name": "erp_create", "risk": "draft"}],
             "candidates": ([order(25, "Kg")] * 4 + [order(25, "Bag")]) * 2}
    governance_gate(state, cfg={**get_config(), "business_policy_enabled": False})
    (record,) = decision_log.get_backend().records.values()
    assert record["conf_consistency"] == 0.8
    assert record["chosen_action"]["args"]["data"]["items"][0]["uom"] == "Kg"


# ------------------------------------------------------------ what the human sees

def test_the_unit_is_shown():
    assert "25 Bag × RM-001 at €0.60" in action_lines(order(25, "Bag"))
    assert "25 × RM-001 at €0.60" in action_lines(order(25))
    assert "400 × FG-001 at €0.60" in action_lines(order(400, "Nos", item="FG-001"))     # pieces


def test_the_product_of_a_work_order_is_shown():
    lines = action_lines(
        {"tool": "erp_create", "args": {"doctype": "Work Order", "data": {"production_item": "FG-005", "qty": 400}}},
        names={"FG-005": "Spelt Bread"})
    assert lines == ["Create Work Order", "Item: FG-005 (Spelt Bread)", "Qty: 400"]
