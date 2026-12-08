"""
Tests for the chat answer parser (services/review_answer.py).
No LLM, ERPNext or database connection is required.
"""

import pytest

from Governance.chat_format import executable_options, format_escalation
from services.review_answer import parse_review_answer


def option(index, supplier, executable=True, votes="5/10"):
    return {"index": index, "key": f"k{index}", "executable": executable, "votes": votes,
            "action": {"step_id": "s1", "tool": "erp_create",
                       "args": {"doctype": "Purchase Order",
                                "data": {"supplier": supplier,
                                         "items": [{"item_code": "RM-001", "qty": 10, "rate": 0.8}]}}},
            "missing_info": []}


ESCALATION = {"type": "escalate", "autonomy_level": "L2", "risk": "draft",
              "options": [option(0, "Mühle Schmidt", votes="6/10"),
                          option(1, "Bio-Mühle", votes="4/10")]}

# Most samples were invalid: options[0] is not shown, "Option 1" in the chat is options[1]
INVALID_FIRST = {"type": "escalate", "autonomy_level": "L2", "risk": "draft",
                 "options": [option(0, "?", executable=False, votes="5/10"),
                             option(1, "Mühle Schmidt", votes="3/10"),
                             option(2, "Bio-Mühle", votes="2/10")]}

MISSING = {"type": "needs_human", "missing_info": ["item_code: several items match 'flour'"],
           "suggestions": [{"field": "item_code", "label": "items",
                            "values": [{"id": "RM-001", "text": "RM-001 (Wheat Flour 550)"},
                                       {"id": "RM-002", "text": "RM-002 (Rye Flour)"}],
                            "more": 0}]}


def action_of(text, payload=ESCALATION):
    return parse_review_answer(text, payload)["action"]


# ------------------------------------------------------------ escalation

@pytest.mark.parametrize("text", ["ja", "Ja, passt!", "ok", "freigeben", "freigebe",
                                  "ja passt, 10 kg", "go", "no problem, mach", "kein Problem"])
def test_approve(text):
    assert parse_review_answer(text, ESCALATION) == {"action": "approve"}


@pytest.mark.parametrize("text", ["nein", "abbrechen", "cancel", "no", "stop bitte",
                                  "nicht freigeben", "don't approve", "nicht machen"])
def test_reject(text):
    assert action_of(text) == "reject"


@pytest.mark.parametrize("text", ["ja, aber nicht vergessen", "mach das nicht",
                                  "vielleicht", "", "Japan"])
def test_unclear_answers_are_asked_again(text):
    assert action_of(text) == "unknown"


@pytest.mark.parametrize("text, index", [
    ("1", 0), ("2", 1), ("Option 2", 1), ("nimm 2", 1), ("ja, 2", 1), ("2.", 1),
])
def test_pure_choice_selects_the_shown_option(text, index):
    assert parse_review_answer(text, ESCALATION) == {"action": "select", "index": index}


def test_numbers_in_a_sentence_are_no_choice():
    assert action_of("ja, aber nur 10 kg") == "approve"
    assert action_of("10 kg") == "unknown"


def test_choice_out_of_range_is_asked_again():
    assert action_of("3") == "unknown"
    assert action_of("0") == "unknown"


def test_numbering_skips_options_that_are_not_shown():
    # Chat shows "Option 1" = Mühle Schmidt (options[1]), "Option 2" = Bio-Mühle (options[2])
    text = format_escalation(INVALID_FIRST)
    assert "Option 1" in text and "Option 3" not in text
    assert [o["index"] for o in executable_options(INVALID_FIRST)] == [1, 2]

    assert parse_review_answer("1", INVALID_FIRST) == {"action": "select", "index": 1}
    assert parse_review_answer("2", INVALID_FIRST) == {"action": "select", "index": 2}
    assert action_of("3", INVALID_FIRST) == "unknown"


# ------------------------------------------------------------ missing information

def test_missing_info_number_selects_a_suggestion():
    assert parse_review_answer("2", MISSING) == {"action": "provide_info", "info": {"item_code": "RM-002"}}


@pytest.mark.parametrize("text", ["nicht 10, sondern 15 kg", "no idea, take Mühle Schmidt",
                                  "nicht das erste", "5",
                                  # several suggestions or a negation: no choice
                                  "flour", "RM-001 oder RM-002", "nicht RM-001"])
def test_missing_info_text_is_information(text):
    assert parse_review_answer(text, MISSING) == {"action": "provide_info", "info": {"answer": text}}


@pytest.mark.parametrize("text, item", [
    ("RM-001", "RM-001"), ("rm-002", "RM-002"), ("1. RM-001 (Wheat Flour 550)", "RM-001"),
    ("Wheat Flour 550", "RM-001"), ("rye", "RM-002"), ("the rye flour please", "RM-002"),
])
def test_missing_info_id_or_name_selects_a_suggestion(text, item):
    # Bug 04.12.: "RM-001" was passed on as free text and the same question came again
    assert parse_review_answer(text, MISSING) == {"action": "provide_info", "info": {"item_code": item}}


@pytest.mark.parametrize("text", ["abbrechen", "cancel", "nein", "abbrechen bitte", "Stopp!"])
def test_missing_info_cancel(text):
    assert action_of(text, MISSING) == "reject"
