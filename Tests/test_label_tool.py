"""
Tests for the label tool (Governance/label_tool.py).
No database: records and the update function are passed in.
"""

from Governance.fingerprint import INVALID, MISSING
from Governance.label_tool import case_text, parse_answer, run_auto, run_interactive


def action(supplier="Mühle Schmidt"):
    return {"step_id": "s1", "tool": "erp_create",
            "args": {"doctype": "Purchase Order",
                     "data": {"supplier": supplier,
                              "items": [{"item_code": "RM-001", "qty": 50, "rate": 0.8}]}}}


def record(id_, decision="auto", human=None, final=None, winner="k1", correct=None):
    return {"id": id_, "created_at": "2026-12-04 10:00", "autonomy_level": "L2",
            "risk": "draft", "tool": "erp_create", "decision": decision,
            "reason": "Confidence 1.00 >= threshold 0.60 (draft).",
            "conf_consistency": 0.7, "conf_verbal": 0.9, "n_samples": 10,
            "human_action": human, "corrected": None, "correct": correct,
            "instruction": "Bestell 50 kg Mehl bei Mühle Schmidt",
            "step_description": "Create a draft Purchase Order for 50 kg flour",
            "chosen_action": action(), "final_action": final,
            "distribution": [{"key": winner, "count": 7}, {"key": "k2", "count": 3}]}


class Updates:
    def __init__(self):
        self.calls = []

    def __call__(self, log_id, fields):
        self.calls.append((log_id, fields))


def test_case_text_shows_context_proposal_and_votes():
    text = case_text(record("a"), 1, 3)
    assert "[1/3]" in text
    assert "Bestell 50 kg Mehl" in text
    assert "Create a draft Purchase Order" in text
    assert "0.70 (7/10)" in text
    assert "Mühle Schmidt" in text


def test_case_text_special_cases():
    executed = case_text(record("a", "escalate", "select", final=action("Bio-Mühle")))
    assert "Option gewählt" in executed and "Ausgeführt" in executed and "Bio-Mühle" in executed
    assert "Rückfrage" in case_text(record("b", "needs_human", winner=MISSING))
    assert "ungültig" in case_text(record("c", "escalate", winner=INVALID))
    assert "Aktuelles Label: falsch" in case_text(record("d", correct=False))


def test_parse_answer():
    assert parse_answer("j") is True
    assert parse_answer(" Nein ") is False
    assert parse_answer("") == "skip"
    assert parse_answer("q") == "quit"
    assert parse_answer("vielleicht") is None


def test_run_interactive_writes_labels_and_stops_on_quit():
    answers = iter(["j", "x", "n", "s", "q"])
    updates = Updates()
    output = []

    counts = run_interactive([record("a"), record("b"), record("c"), record("d")],
                             ask=lambda _: next(answers), update=updates, out=output.append)

    assert updates.calls == [("a", {"correct": True}), ("b", {"correct": False})]
    assert counts == {"richtig": 1, "falsch": 1, "übersprungen": 1}
    assert any("Bitte j, n, s oder q" in line for line in output)


def test_run_interactive_end_of_input_quits():
    def eof(_):
        raise EOFError

    updates = Updates()
    run_interactive([record("a")], ask=eof, update=updates, out=lambda _: None)
    assert updates.calls == []


def test_run_auto_uses_stored_reactions():
    updates = Updates()
    counts = run_auto([
        record("a", "escalate", "approve", final=action()),
        record("b", "escalate", "select", final=action("Bio-Mühle")),
        record("c", "escalate", "reject"),
        record("d", "needs_human", "provide_info", winner=MISSING),
        record("e"),                                   # auto, no reaction
    ], update=updates, ignore_fields=[])

    assert updates.calls == [
        ("a", {"correct": True}), ("b", {"correct": False}),
        ("c", {"correct": False}), ("d", {"correct": True}),
    ]
    assert counts["ohne Label"] == 1
