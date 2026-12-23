"""
Tests for the calibration labels (Governance/labels.py).
No LLM, ERPNext or database connection is required.
"""

import pytest

from Governance.fingerprint import INVALID, MISSING
from Governance.labels import label_from_log, label_review, same_as_proposal, was_corrected, winner_key


def action(supplier="Mühle Schmidt", qty=50, remarks=None):
    data = {"supplier": supplier, "items": [{"item_code": "RM-001", "qty": qty, "rate": 0.8}]}
    if remarks:
        data["remarks"] = remarks
    return {"step_id": "s1", "tool": "erp_create",
            "args": {"doctype": "Purchase Order", "data": data}}


# ------------------------------------------------------------ label_review

@pytest.mark.parametrize("decision, human, same, expected", [
    ("escalate", "approve", True, True),
    ("escalate", "select", True, True),       # option 1 = winning cluster
    ("escalate", "select", False, False),     # another option
    ("escalate", "edit", True, True),         # edit without business change
    ("escalate", "edit", False, False),
    ("escalate", "revise", False, False),     # change: 50 Kg
    ("escalate", "reject", False, False),
    ("escalate", "cancel", False, None),      # just stopped, no judgement
    ("needs_human", "cancel", False, None),
    ("escalate", "provide_info", False, False),
    ("needs_human", "provide_info", False, True),
    ("needs_human", "edit", False, True),
    ("needs_human", "reject", False, False),
    ("escalate", None, False, None),          # no reaction yet
    ("auto", None, False, None),
])
def test_label_review(decision, human, same, expected):
    assert label_review(decision, human, winning_key="k1", same=same) is expected


@pytest.mark.parametrize("decision, human, same, expected", [
    ("escalate", "approve", True, False),
    ("escalate", "select", True, False),
    ("escalate", "select", False, True),
    ("escalate", "edit", False, True),
    ("escalate", "revise", False, True),
    ("escalate", "reject", False, True),
    ("escalate", "cancel", False, None),
    ("needs_human", "provide_info", False, None),
    ("needs_human", "reject", False, None),
    ("escalate", None, False, None),
])
def test_was_corrected(decision, human, same, expected):
    assert was_corrected(decision, human, same=same) is expected
    assert was_corrected(decision, human, same=same, no_answer=True) is None


def test_a_wrong_supplier_invoice_is_no_mistake_of_the_agent():
    for human, same in (("reject", False), ("cancel", False), ("approve", True)):
        assert was_corrected("escalate", human, same=same, rule_hits=["invoice_mismatch"]) is None
        assert label_review("escalate", human, same=same, winning_key="k1", rule_hits=["invoice_mismatch"]) is None


def test_no_valid_answer_gives_no_label():
    assert label_review("escalate", "reject", winning_key="k1", no_answer=True) is None


def test_invalid_winner_is_always_wrong():
    for human in ("approve", "select", "edit", "reject"):
        assert label_review("escalate", human, winning_key=INVALID, same=True) is False


# ------------------------------------------------------------ same_as_proposal

def test_select_compares_cluster_keys_not_numbers():
    assert same_as_proposal("select", selected_key="k1", winning_key="k1") is True
    assert same_as_proposal("select", selected_key="k2", winning_key="k1") is False
    assert same_as_proposal("select", selected_key=None, winning_key=None) is False


def test_approve_and_reject():
    assert same_as_proposal("approve") is True
    assert same_as_proposal("reject") is False
    assert same_as_proposal("provide_info") is False


def test_edit_ignores_free_text_but_not_business_values():
    proposal = action()
    assert same_as_proposal("edit", proposal, action(remarks="bitte schnell"),
                            ignore_fields=["remarks"]) is True
    assert same_as_proposal("edit", proposal, action(qty=60), ignore_fields=["remarks"]) is False
    assert same_as_proposal("edit", None, action()) is False


def test_edit_uses_the_erpnext_draft_as_reference():
    # The edit leaves out a field that the proposal copied from the draft.
    reference = {"supplier": "Mühle Schmidt", "company": "Masterprojekt"}
    proposal = action()
    proposal["args"]["data"]["company"] = "Masterprojekt"
    assert same_as_proposal("edit", proposal, action(), reference=reference) is True
    assert same_as_proposal("edit", proposal, action()) is False


# ------------------------------------------------------------ winner_key

def test_winner_key_from_gate_result_or_log():
    assert winner_key({"winner_key": "k1"}) == "k1"
    assert winner_key({"distribution": [{"key": MISSING, "count": 4}, {"key": "k2", "count": 1}]}) == MISSING
    assert winner_key({}) is None


# ------------------------------------------------------------ label_from_log

def log_row(human, final=None, decision="escalate", winner="k1"):
    return {"decision": decision, "human_action": human,
            "distribution": [{"key": winner, "count": 7}, {"key": "k2", "count": 3}],
            "chosen_action": action(), "final_action": final}


def test_label_from_log():
    assert label_from_log(log_row("approve", action())) is True
    assert label_from_log(log_row("select", action())) is True
    assert label_from_log(log_row("select", action(supplier="Bio-Mühle"))) is False
    assert label_from_log(log_row("reject")) is False
    assert label_from_log(log_row("revise")) is False
    assert label_from_log(log_row("cancel")) is None
    assert label_from_log({**log_row("reject"), "rule_hits": ["invoice_mismatch"]}) is None
    assert label_from_log(log_row("provide_info", decision="needs_human", winner=MISSING)) is True
    assert label_from_log(log_row(None)) is None
    assert label_from_log(log_row("approve", action(), winner=INVALID)) is False
