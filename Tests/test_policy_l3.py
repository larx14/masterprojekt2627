"""
L3 decides itself: only hard rules (and payments, if configured) bring
in a human. Uncertainty (disagreement, some samples report missing
information) never asks on L3.

Start: python -m pytest Tests/test_policy_l3.py
"""

from Governance.config import get_config
from Governance.confidence import score
from Governance.policy import choose_for_l3, decide


CFG = get_config()


def _valid(item="RM-001"):
    return {"tool": "erp_create", "valid": True, "missing_info": [],
            "args": {"doctype": "Material Request", "data": {"items": [{"item_code": item, "qty": 1000}]}}}


def _missing():
    return {"tool": "erp_create", "valid": True, "missing_info": ["item_code: several items match 'flour'"],
            "args": {}}


def _decide(candidates, level, rule_hits=()):
    scored = score(candidates)
    if level == "L3":
        scored = choose_for_l3(scored)
    return decide(scored, "draft", list(rule_hits), level, CFG), scored


def test_l3_takes_the_largest_executable_variant_instead_of_asking():
    candidates = [_missing()] * 6 + [_valid("RM-001")] * 3 + [_valid("RM-002")]
    (decision, reason, _), scored = _decide(candidates, "L3")
    assert decision == "auto" and "own decision" in reason
    assert scored["representative"]["args"]["data"]["items"][0]["item_code"] == "RM-001"
    assert scored["conf_consistency"] == 0.3


def test_l3_disagreement_without_missing_info_runs_too():
    candidates = [_valid("RM-001")] * 6 + [_valid("RM-002")] * 4
    (decision, _, _), _ = _decide(candidates, "L3")
    assert decision == "auto"


def test_l3_asks_only_if_no_sample_can_be_executed():
    (decision, _, _), _ = _decide([_missing()] * 10, "L3")
    assert decision == "needs_human"


def test_l3_hard_rules_still_escalate():
    candidates = [_missing()] * 6 + [_valid()] * 4
    (decision, reason, _), _ = _decide(candidates, "L3", rule_hits=["amount_limit"])
    assert decision == "escalate" and "amount_limit" in reason


def test_l2_and_l1_are_unchanged():
    candidates = [_missing()] * 6 + [_valid()] * 4
    assert _decide(candidates, "L2")[0][0] == "needs_human"
    assert _decide([_valid()] * 10, "L1")[0][0] == "escalate"
