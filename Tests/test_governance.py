"""
Unit tests for the governance layer (pure functions).

No LLM, ERPNext or database connection is required.
"""

import pytest

from Governance.calibration import auroc, bins_for, brier, ece, reliability, reliability_by_value
from Governance.confidence import score
from Governance.config import get_config
from Governance.fingerprint import INVALID, MISSING, canon, fingerprint
from Governance.policy import decide
from Governance.risk import classify_risk, initial_samples
from Governance.rules import check_rules


CFG = get_config()


def cand(supplier="Mühle Schmidt", qty=50, rate=0.8, **extra):
    base = {
        "tool": "create_purchase_order",
        "args": {
            "supplier": supplier,
            "items": [{"item_code": "MEHL-550", "qty": qty, "rate": rate}],
        },
        "missing_info": [],
        "valid": True,
        "confidence": 0.9,
        "reason": "test",
    }
    base.update(extra)
    return base


# ---------------------------------------------------------------- fingerprint

def test_canon_normalises_numbers_strings_and_order():
    a = {"b": 50, "a": " Mehl ", "items": [{"x": 2}, {"x": 1}]}
    b = {"items": [{"x": 1.0}, {"x": 2.0}], "a": "mehl", "b": 50.0}
    assert canon(a) == canon(b)


def test_fingerprint_ignores_free_text():
    a = cand(reason="weil A")
    b = cand(reason="weil B")
    a["args"]["remarks"] = "bitte schnell"
    ignore = CFG["ignore_fields"]
    assert fingerprint(a, ignore) == fingerprint(b, ignore)


def test_fingerprint_distinguishes_business_values():
    assert fingerprint(cand(qty=50)) != fingerprint(cand(qty=500))
    assert fingerprint(cand()) != fingerprint(cand(supplier="Bio-Mühle"))


def test_fingerprint_special_keys():
    assert fingerprint(cand(missing_info=["supplier"])) == MISSING
    assert fingerprint(cand(valid=False)) == INVALID


# ---------------------------------------------------------------- confidence

def test_score_majority_and_verbal_confidence():
    cands = [cand()] * 7 + [cand(supplier="Bio-Mühle", confidence=0.95)] * 3
    s = score(cands)
    assert s["conf_consistency"] == 0.7
    assert s["conf_verbal"] == pytest.approx(0.9)
    assert s["n_clusters"] == 2
    assert s["representative"]["args"]["supplier"] == "Mühle Schmidt"
    assert not s["tie"]


def test_score_detects_tie():
    s = score([cand()] * 5 + [cand(qty=500)] * 5)
    assert s["tie"]


def test_score_requires_candidates():
    with pytest.raises(ValueError):
        score([])


# ---------------------------------------------------------------- risk

@pytest.mark.parametrize("spec,args,expected", [
    ({"name": "x", "risk": "submit"}, {}, "submit"),
    ({"name": "get_list"}, {"doctype": "Item"}, "read"),
    ({"name": "find_supplier"}, {}, "read"),
    ({"name": "create_doc"}, {"doctype": "Purchase Order"}, "draft"),
    ({"name": "create_doc"}, {"doctype": "Purchase Order", "docstatus": 1}, "submit"),
    ({"name": "submit_doc"}, {}, "submit"),
    # Payments: only booking a Payment Entry is a payment (config.yaml payment)
    ({"name": "create_doc"}, {"doctype": "Payment Entry"}, "draft"),
    ({"name": "submit_doc"}, {"doctype": "Payment Entry"}, "payment"),
    ({"name": "erp_create", "risk": "draft"}, {"doctype": "Payment Entry", "data": {}}, "draft"),
    ({"name": "erp_submit", "risk": "submit"}, {"doctype": "Payment Entry", "name": "ACC-PAY-1"}, "payment"),
    ({"name": "erp_submit", "risk": "submit"}, {"doctype": "Purchase Invoice", "name": "PI-1"}, "submit"),
    ({"name": "erp_map_document", "risk": "read"}, {"target_doctype": "Payment Entry"}, "read"),
    ({"name": "create_payment"}, {}, "payment"),
])
def test_classify_risk(spec, args, expected):
    assert classify_risk(spec, args) == expected


def test_payment_classification_follows_the_config():
    spec, args = {"name": "erp_create", "risk": "draft"}, {"doctype": "Payment Entry"}
    cfg = {**CFG, "payment": {"doctypes": ["Payment Entry"], "from_risks": ["draft", "submit"]}}
    assert classify_risk(spec, args, cfg) == "payment"
    assert classify_risk(spec, args, {**CFG, "payment": {}}) == "draft"


def test_invalid_payment_config_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "default_autonomy_level: L2\n"
        "thresholds: {read: 0, draft: 0.6, submit: 0.8, payment: 1.01}\n"
        "payment: {from_risks: [read]}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        get_config(path)


def test_initial_samples():
    assert initial_samples({"name": "get_list"}, CFG) == 1
    assert initial_samples({"name": "create_doc"}, CFG) == CFG["sampling"]["n_initial"]


# ---------------------------------------------------------------- rules

RULES = {"max_amount": 1000, "max_price_deviation": 0.15, "escalate_new_supplier": True}


def test_rules_do_not_fire_without_data():
    assert check_rules(cand(), "draft", {}, RULES) == []


def test_rule_new_supplier():
    facts = {"known_suppliers": ["Mühle Schmidt"]}
    assert check_rules(cand(), "draft", facts, RULES) == []
    assert check_rules(cand(supplier="Neu GmbH"), "draft", facts, RULES) == ["new_supplier"]


def test_rule_amount_limit():
    assert check_rules(cand(qty=2000, rate=1.0), "draft", {}, RULES) == ["amount_over_limit"]


def test_rule_price_deviation():
    facts = {"last_prices": {"MEHL-550": 0.8}}
    assert check_rules(cand(rate=0.85), "draft", facts, RULES) == []
    assert check_rules(cand(rate=1.2), "draft", facts, RULES) == ["price_deviation"]


def test_rules_ignore_read_actions():
    assert check_rules(cand(qty=99999), "read", {}, RULES) == []


# ---------------------------------------------------------------- policy

def scored(conf_count, n, key="x", tie=False):
    return {"conf_consistency": conf_count / n, "n": n, "n_clusters": 2,
            "winner_key": key, "tie": tie}


def test_read_is_always_auto():
    assert decide(scored(3, 5), "read", [], "L1", CFG)[0] == "auto"


def test_adaptive_sampling_on_disagreement():
    assert decide(scored(4, 5), "draft", [], "L2", CFG)[0] == "more_samples"
    # unanimous -> no further sampling
    assert decide(scored(5, 5), "draft", [], "L2", CFG)[0] == "auto"
    # max reached -> decide
    assert decide(scored(8, 10), "draft", [], "L2", CFG)[0] == "auto"


@pytest.mark.parametrize("level,risk,count,expected", [
    ("L1", "draft", 10, "escalate"),
    ("L3", "submit", 6, "auto"),
    ("L2", "draft", 6, "auto"),       # 0.6 >= 0.6
    ("L2", "submit", 7, "escalate"),  # 0.7 < 0.8
    ("L2", "submit", 9, "auto"),
    ("L2", "payment", 10, "escalate"),
    ("L3", "payment", 10, "auto"),       # config payment.escalate_on_l3: false (team decision 04.12.)
    ("L1", "payment", 10, "escalate"),
])
def test_autonomy_levels(level, risk, count, expected):
    assert decide(scored(count, 10), risk, [], level, CFG)[0] == expected


def test_l3_payment_switch():
    # payment.escalate_on_l3: true -> a human approves payments on L3 too
    cfg = {**CFG, "payment": {**CFG["payment"], "escalate_on_l3": True}}
    assert decide(scored(10, 10), "payment", [], "L3", cfg)[0] == "escalate"


def test_hard_rules_escalate_on_every_level():
    for level in ("L2", "L3"):
        assert decide(scored(10, 10), "draft", ["new_supplier"], level, CFG)[0] == "escalate"


def test_missing_and_invalid_clusters():
    assert decide(scored(10, 10, key=MISSING), "draft", [], "L3", CFG)[0] == "needs_human"
    assert decide(scored(10, 10, key=INVALID), "draft", [], "L3", CFG)[0] == "escalate"


def test_tie_escalates_on_l2():
    assert decide(scored(5, 10, tie=True), "read", [], "L2", CFG)[0] == "auto"
    assert decide(scored(5, 10, tie=True), "draft", [], "L2", CFG)[0] == "escalate"


def test_unknown_level_raises():
    with pytest.raises(ValueError):
        decide(scored(5, 5), "draft", [], "L9", CFG)


# ---------------------------------------------------------------- calibration

def test_calibration_metrics():
    records = (
        [{"conf_consistency": 1.0, "correct": True}] * 9
        + [{"conf_consistency": 1.0, "correct": False}]
        + [{"conf_consistency": 0.5, "correct": False}] * 4
        + [{"conf_consistency": 0.5, "correct": True}] * 1
    )
    bins = reliability(records)
    assert [b["count"] for b in bins] == [5, 10]
    assert bins[1]["accuracy"] == 0.9
    assert ece(records) == pytest.approx((5 * 0.3 + 10 * 0.1) / 15)
    # 10 correct vs 5 wrong; ties count half: (9*0.5 + 9*4 + 1*4*0.5) / 50
    assert auroc(records) == pytest.approx(0.85)


def test_calibration_without_labels():
    assert ece([{"conf_consistency": 1.0}]) is None
    assert auroc([{"conf_consistency": 1.0, "correct": True}]) is None


def test_reliability_by_value_keeps_0_9_and_1_0_apart():
    records = (
        [{"conf_consistency": 1.0, "correct": True}] * 4
        + [{"conf_consistency": 0.9, "correct": True}] * 2
        + [{"conf_consistency": 0.9, "correct": False}] * 2
        + [{"conf_consistency": 0.6, "correct": False}]
    )
    bins = reliability_by_value(records)
    assert [b["value"] for b in bins] == [0.6, 0.9, 1.0]
    assert [b["count"] for b in bins] == [1, 4, 4]
    assert bins[1]["accuracy"] == 0.5
    # fixed tenth bins merge 0.9 and 1.0
    assert [b["count"] for b in reliability(records)] == [1, 8]
    # value ECE: (1*0.6 + 4*0.4 + 4*0) / 9
    assert ece(records, binning="value") == pytest.approx((0.6 + 1.6) / 9)


def test_bins_follow_the_signal():
    records = [{"conf_consistency": 0.7, "conf_verbal": 0.83, "correct": True}]
    assert bins_for(records, "conf_consistency")[0]["value"] == 0.7
    assert "value" not in bins_for(records, "conf_verbal")[0]


def test_brier_score():
    records = [{"conf_consistency": 1.0, "correct": True},
               {"conf_consistency": 0.8, "correct": False}]
    assert brier(records) == pytest.approx((0 + 0.64) / 2)
    assert brier([{"conf_consistency": 1.0}]) is None


# ---------------------------------------------------------------- chat format

from Governance.chat_format import (  # noqa: E402
    collect_names, collect_suggestions, format_escalation, format_for_chat, numbered_suggestions,
)

ACTION = {"tool": "create_purchase_order",
          "args": {"supplier": "Mühle Schmidt",
                   "items": [{"item_code": "MEHL-550", "qty": 50, "rate": 0.8}]}}


def gov(**extra):
    base = {"decision": "auto", "risk": "draft", "autonomy_level": "L2",
            "n_samples": 10, "conf_consistency": 0.9, "threshold": 0.6,
            "distribution": [{"key": "a", "count": 9}, {"key": "b", "count": 1}],
            "rule_hits": [], "chosen_action": ACTION, "proposal": ACTION}
    base.update(extra)
    return base


def test_chat_auto():
    text = format_for_chat(gov(), {"name": "PUR-ORD-0012"})
    assert "9/10" in text and "draft" in text and "PUR-ORD-0012" in text
    assert "autonomously" in text


def test_chat_escalation_low_confidence():
    text = format_for_chat(gov(decision="escalate", risk="submit", threshold=0.8,
                               conf_consistency=0.6,
                               distribution=[{"key": "a", "count": 6}, {"key": "b", "count": 4}]))
    assert "6/10" in text and "not confident enough" in text


def test_chat_payment_reason_on_l2_and_l3():
    for level in ("L2", "L3"):
        text = format_for_chat(gov(decision="escalate", risk="payment", autonomy_level=level,
                                   conf_consistency=1.0,
                                   distribution=[{"key": "a", "count": 5}]))
        assert "Payments always need approval" in text


def test_chat_rule_and_human_actions():
    assert "new supplier" in format_for_chat(gov(decision="escalate", rule_hits=["new_supplier"]))
    assert "variant you chose" in format_for_chat(gov(human_action="select"))
    assert "Cancelled" in format_for_chat(gov(human_action="reject", human_comment="too expensive"))


def test_escalation_question_lists_executable_options():
    payload = {"type": "escalate", "risk": "submit", "confidence": 0.6, "rule_hits": [],
               "options": [
                   {"votes": "6/10", "action": ACTION, "executable": True},
                   {"votes": "3/10", "action": {**ACTION, "args": {"supplier": "Bio-Mühle"}},
                    "executable": True},
                   {"votes": "1/10", "action": {}, "executable": False},
               ]}
    text = format_escalation(payload)
    assert "Option 1" in text and "Option 2" in text and "Option 3" not in text
    assert "50 × MEHL-550" in text and "(6/10 votes)" in text


def test_escalation_question_missing_info():
    text = format_escalation({"type": "needs_human", "missing_info": ["supplier"], "proposal": ACTION})
    assert "supplier" in text and "missing" in text
    assert '"supplier: <value>"' in text


def test_escalation_missing_info_shows_numbered_suggestions():
    step_results = {
        "s1": {"status": "completed", "result": {"data": [
            {"name": "RM-001", "item_code": "RM-001", "item_name": "Wheat Flour Type 550"},
            {"name": "RM-002", "item_code": "RM-002", "item_name": "Rye Flour Type 1150"}]}},
        "s2": {"status": "completed", "result": {"data": [
            {"name": "Raw Materials Store - MP", "warehouse_name": "Raw Materials Store"}]}},
    }
    missing = ["item_code for flour"]
    payload = {"type": "needs_human", "missing_info": missing,
               "suggestions": collect_suggestions(step_results, missing),
               "proposal": {"tool": "erp_create", "args": {"doctype": "Material Request",
                            "data": {"items": [{"qty": 10}]}}}}
    lines = format_escalation(payload).splitlines()
    assert "1. RM-001 (Wheat Flour Type 550)" in lines
    assert "2. RM-002 (Rye Flour Type 1150)" in lines
    assert "- 10 × [item missing]" in lines
    assert "- Which item is meant? Several items match." in lines
    assert numbered_suggestions(payload["suggestions"])[0] == ("item_code", "RM-001")


def test_missing_value_is_not_shown_as_proposal():
    missing = ["item_code: several items match 'flour' (RM-001 ..., RM-002 ...)"]
    payload = {"type": "needs_human", "missing_info": missing, "suggestions": [],
               "proposal": {"tool": "erp_create", "args": {"doctype": "Material Request",
                            "data": {"items": [{"item_code": "RM-001", "qty": 10}]}}}}
    text = format_escalation(payload)
    assert "10 × [item missing]" in text and "10 × RM-001" not in text


def test_copied_fields_of_the_erpnext_draft_do_not_split_the_vote():
    reference = {"supplier": "Rhineland Mill GmbH", "bill_no": None, "update_stock": 0,
                 "credit_to": "3310 - Verb. aus LuL - MP",
                 "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.6,
                            "warehouse": "Raw Materials Store - MP", "purchase_receipt": "MAT-PRE-1"}]}
    item = {"item_code": "RM-001", "qty": 50, "rate": 0.6, "purchase_receipt": "MAT-PRE-1"}

    def pi(extra_header=None, extra_item=None):
        return {"tool": "erp_create", "valid": True, "args": {"doctype": "Purchase Invoice", "data": {
            "supplier": "Rhineland Mill GmbH", "bill_no": "RM-INV-1001", **(extra_header or {}),
            "items": [{**item, **(extra_item or {})}]}}}

    with_warehouse = pi(extra_item={"warehouse": "Raw Materials Store - MP"})
    without_warehouse = pi()
    with_defaults = pi({"update_stock": 0, "credit_to": "3310 - Verb. aus LuL - MP"},
                       {"warehouse": "Raw Materials Store - MP"})
    other_rate = pi(extra_item={"rate": 0.65})

    s = score([with_warehouse] * 4 + [without_warehouse] * 2 + [with_defaults] + [other_rate],
              CFG["ignore_fields"], reference)
    assert s["conf_consistency"] == 7 / 8          # only the changed rate is a real difference
    assert s["representative"] is with_defaults    # most complete member is executed


def test_erpnext_default_fields_do_not_split_the_vote():
    minimal = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
        "supplier": "Rhineland Mill GmbH",
        "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.6, "material_request": "MAT-MR-1"}]}}}
    full = {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
        "supplier": "Rhineland Mill GmbH", "currency": "EUR", "conversion_rate": 1,
        "buying_price_list": "Purchase Prices",
        "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.6, "material_request": "MAT-MR-1",
                   "uom": "Kg", "stock_uom": "Kg", "conversion_factor": 1,
                   "expense_account": "6990 - Herstellungskosten - MP", "cost_center": "Main - MP"}]}}}
    assert fingerprint(minimal, CFG["ignore_fields"]) == fingerprint(full, CFG["ignore_fields"])


def test_options_show_only_real_differences_with_context():
    account_ok = "3310 - Verb. aus Lieferungen und Leistungen ohne Kontokorrent - MP"
    account_typo = "3310 - Verb. aus Lieferungen und Leistungen ohne Kontokonto - MP"
    reference = {"party": "Kettwig Farm", "paid_to": account_ok, "received_amount": 45,
                 "source_exchange_rate": 1}

    def pe(paid_to, **extra):
        return {"tool": "erp_create", "args": {"doctype": "Payment Entry", "data": {
            "party": "Kettwig Farm", "paid_amount": 45, "paid_to": paid_to, **extra}}}

    payload = {"type": "escalate", "risk": "draft", "autonomy_level": "L1", "reference": reference,
               "options": [
                   {"votes": "7/10", "executable": True,
                    "action": pe(account_ok, received_amount=45, source_exchange_rate=1)},
                   {"votes": "2/10", "executable": True, "action": pe(account_typo)}]}
    lines = format_escalation(payload).splitlines()

    to_account = [l for l in lines if l.startswith("- To account:")]
    assert len(to_account) == 2
    assert to_account[0].startswith("- To account: …") and to_account[0].endswith("ohne Kontokorrent - MP")
    assert to_account[1].startswith("- To account: …") and to_account[1].endswith("ohne Kontokonto - MP")
    assert all(len(l) < 80 for l in to_account)
    # copied from the ERPNext draft by one option only: no difference
    assert not any("exchange rate" in l.lower() or "Received amount" in l for l in lines)


def test_options_say_not_set_instead_of_no_difference():
    def pi(**extra):
        return {"tool": "erp_create", "args": {"doctype": "Purchase Invoice", "data": {
            "supplier": "Kettwig Farm", "bill_no": "KF-INV-3002", **extra}}}

    payload = {"type": "escalate", "risk": "draft", "autonomy_level": "L1",
               "options": [{"votes": "9/10", "action": pi(), "executable": True},
                           {"votes": "1/10", "action": pi(bill_date="2026-11-30"), "executable": True}]}
    lines = format_escalation(payload).splitlines()
    assert lines[lines.index("Option 1 (9/10 votes):") + 1] == "- Invoice date: not set"
    assert lines[lines.index("Option 2 (1/10 votes):") + 1] == "- Invoice date: 2026-11-30"
    assert "(no difference)" not in "\n".join(lines)


def test_options_show_hidden_field_if_it_is_the_only_difference():
    def po(extra):
        item = {"item_code": "RM-001", "qty": 50, "rate": 0.6, "material_request": "MAT-MR-1", **extra}
        return {"tool": "erp_create", "args": {"doctype": "Purchase Order",
                "data": {"supplier": "Rhineland Mill GmbH", "items": [item]}}}
    payload = {"type": "escalate", "risk": "draft", "autonomy_level": "L1",
               "options": [{"votes": "7/10", "action": po({"material_request_item": "abc123"}), "executable": True},
                           {"votes": "3/10", "action": po({}), "executable": True}]}
    text = format_escalation(payload)
    assert "Material request item: abc123" in text


def test_names_from_child_rows_of_fetched_documents():
    step_results = {"s1": {"status": "completed", "result": {"data": [
        {"name": "MAT-MR-2026-00046", "items": [
            {"name": "a1b2c3", "item_code": "RM-003", "item_name": "Spelt Flour Type 630"}]}]}}}
    assert collect_names(step_results)["RM-003"] == "Spelt Flour Type 630"
    assert "a1b2c3" not in collect_names(step_results)


def test_proposal_shows_names_to_ids():
    step_results = {"s1": {"status": "completed", "result": {"data": [
        {"name": "RM-001", "item_code": "RM-001", "item_name": "Wheat Flour Type 550"}]}}}
    action = {"tool": "erp_create", "args": {"doctype": "Material Request", "data": {
        "company": "Masterprojekt", "items": [{"item_code": "RM-001", "qty": 10,
                                               "warehouse": "Raw Materials Store - MP"}]}}}
    payload = {"type": "escalate", "risk": "draft", "autonomy_level": "L1",
               "names": collect_names(step_results),
               "options": [{"votes": "9/10", "action": action, "executable": True}]}
    lines = format_escalation(payload).splitlines()
    assert "Proposal (9/10 votes):" in lines
    assert "- Create Material Request" in lines
    assert "- 10 × RM-001 (Wheat Flour Type 550), Warehouse: Raw Materials Store - MP" in lines


# ---------------------------------------------------------------- chat details

from Governance.rules import describe_hits, format_eur  # noqa: E402


def test_format_eur():
    assert format_eur(1200) == "€1,200.00"
    assert format_eur(0.8) == "€0.80"


def test_describe_hits_contains_values():
    rules = {**CFG["rules"], "max_amount": 1000}   # fixed limit, independent of config.yaml
    facts = {"known_suppliers": ["Mühle Schmidt"], "last_prices": {"MEHL-550": 0.80}}

    (amount,) = describe_hits(["amount_over_limit"], cand(qty=1500), facts, rules)
    assert "€1,200.00" in amount and "€1,000.00" in amount

    (price,) = describe_hits(["price_deviation"], cand(rate=0.95), facts, rules)
    assert "€0.95" in price and "€0.80" in price and "+19%" in price

    (supplier,) = describe_hits(["new_supplier"], cand(supplier="Neu GmbH"), facts, rules)
    assert "Neu GmbH" in supplier


def test_price_rule_unchanged_after_refactor():
    facts = {"last_prices": {"MEHL-550": 0.80}}
    assert check_rules(cand(rate=0.95), "draft", facts, CFG["rules"]) == ["price_deviation"]
    assert check_rules(cand(rate=0.90), "draft", facts, CFG["rules"]) == []


def test_escalation_shows_context_rule_details_and_total():
    payload = {"type": "escalate", "risk": "draft", "autonomy_level": "L2",
               "step_description": "Mehl nachbestellen",
               "rule_hits": ["amount_over_limit"],
               "rule_details": ["Amount €1,200.00 is above the limit of €1,000.00."],
               "options": [{"votes": "5/5", "executable": True,
                            "action": {**ACTION, "args": {**ACTION["args"],
                                       "items": [{"item_code": "MEHL-550", "qty": 1500, "rate": 0.8}]}}}]}
    text = format_escalation(payload)
    assert text.startswith("Step: Mehl nachbestellen")
    assert "€1,200.00 is above the limit" in text
    assert "Total: €1,200.00" in text and "€0.80" in text


def test_escalation_options_show_only_difference():
    other = {**ACTION, "args": {**ACTION["args"], "supplier": "Bio-Mühle"}}
    payload = {"type": "escalate", "risk": "submit", "autonomy_level": "L2", "rule_hits": [],
               "options": [{"votes": "6/10", "action": ACTION, "executable": True},
                           {"votes": "4/10", "action": other, "executable": True}]}
    lines = format_escalation(payload).splitlines()
    assert "Same in all options:" in lines
    assert "- 50 × MEHL-550 at €0.80" in lines and "- Total: €40.00" in lines
    assert lines.index("Option 1 (6/10 votes):") + 1 == lines.index("- Supplier: Mühle Schmidt")
    assert lines.index("Option 2 (4/10 votes):") + 1 == lines.index("- Supplier: Bio-Mühle")


def test_escalation_payment_and_tie_reasons():
    base = {"type": "escalate", "autonomy_level": "L2", "rule_hits": []}
    pay = format_escalation({**base, "risk": "payment",
                             "options": [{"votes": "5/5", "action": ACTION, "executable": True}]})
    assert "Payments always need approval" in pay

    other = {**ACTION, "args": {**ACTION["args"], "supplier": "Bio-Mühle"}}
    tie = format_escalation({**base, "risk": "draft",
                             "options": [{"votes": "5/10", "action": ACTION, "executable": True},
                                         {"votes": "5/10", "action": other, "executable": True}]})
    assert "tied" in tie


def test_chat_after_select_shows_executed_variant():
    other = {**ACTION, "args": {**ACTION["args"], "supplier": "Bio-Mühle"}}
    text = format_for_chat(gov(decision="escalate", human_action="select", final_action=other))
    assert "Bio-Mühle" in text and "Mühle Schmidt" not in text


def test_price_rule_compares_per_stock_unit():
    # 20 € per sack of 25 kg = 0.80 €/kg, same as the last purchase rate per kg
    action = {"args": {"items": [{"item_code": "MEHL-550", "qty": 2, "rate": 20.0,
                                  "conversion_factor": 25}]}}
    facts = {"last_prices": {"MEHL-550": 0.80}}
    assert check_rules(action, "draft", facts, CFG["rules"]) == []
    action["args"]["items"][0]["rate"] = 30.0      # 1.20 €/kg = +50 %
    assert check_rules(action, "draft", facts, CFG["rules"]) == ["price_deviation"]


def test_rule_data_unavailable_is_explained():
    text = describe_hits(["rule_data_unavailable"], {"args": {}},
                         {"rule_data_error": "RuntimeError: timeout"}, CFG["rules"])
    assert "could not be loaded" in text[0] and "timeout" in text[0]


def test_fingerprint_ignores_differences_that_are_no_decision():
    def order(data):
        return fingerprint({"tool": "erp_create", "args": {"doctype": "Sales Order", "data": data}})

    row = {"item_code": "FG-001", "qty": 30}
    # the time of a date (planned_start_date of a Work Order)
    assert order({"planned_start_date": "2026-12-30 08:00:00"}) == order({"planned_start_date": "2026-12-30"})
    assert order({"planned_start_date": "2026-12-30"}) != order({"planned_start_date": "2026-12-31"})
    # the same date in the document, in its rows or in both
    day = "2026-12-23"
    assert len({order({"delivery_date": day, "items": [row]}),
                order({"items": [{**row, "delivery_date": day}]}),
                order({"delivery_date": day, "items": [{**row, "delivery_date": day}]})}) == 1
    split = {"items": [{**row, "delivery_date": day}, {**row, "delivery_date": "2026-12-24"}]}
    assert order(split) != order({"delivery_date": day, "items": [row, row]})
    # empty fields
    assert order({"remarks": "", "taxes": [], "items": [row]}) == order({"items": [row]})
