"""
Tests for the terminal report (no database).
"""

import pytest

from Governance.report import build_report, render


def rec(level, decision, conf, correct=None, human=None, corrected=None, risk="draft"):
    return {"autonomy_level": level, "decision": decision, "conf_consistency": conf,
            "conf_verbal": 0.9, "correct": correct, "human_action": human,
            "corrected": corrected, "risk": risk, "n_samples": 10}


RECORDS = [
    rec("L2", "auto", 1.0, True),
    rec("L2", "auto", 1.0, False),
    rec("L2", "escalate", 0.6, False, "select", True),
    rec("L2", "escalate", 0.7, True, "approve", False),
    rec("L1", "escalate", 1.0, None, "approve", False, risk="submit"),
]


def test_rates_without_and_with_labels():
    r = build_report(RECORDS)
    l2 = r["by_level"]["L2"]
    assert l2["n"] == 4
    assert l2["auto_rate"] == 0.5
    assert l2["escalation_rate"] == 0.5
    assert l2["correction_rate"] == 0.5
    assert l2["unneeded_escalation_rate"] == 0.5
    assert l2["accuracy"] == 0.5
    assert l2["undetected_error_rate"] == 0.5
    assert r["by_level"]["L1"]["n_labelled"] == 0
    assert r["calibration"]["conf_consistency"]["ece"] is not None


def test_render_contains_sections():
    text = render(build_report(RECORDS))
    for part in ("NACH AUTONOMIESTUFE", "NACH RISIKO", "KALIBRIERUNG", "ECE", "Konsistenz"):
        assert part in text


def test_render_without_labels_and_empty():
    unlabelled = [{**r, "correct": None} for r in RECORDS]
    assert "Noch keine gelabelten" in render(build_report(unlabelled))
    assert "Keine Entscheidungen" in render(build_report([]))


def test_option_1_counts_as_unneeded_escalation_and_brier_is_reported():
    records = [
        rec("L2", "escalate", 0.7, True, "select", False),   # option 1 = proposal
        rec("L2", "escalate", 0.6, False, "select", True),   # other option
    ]
    r = build_report(records)
    assert r["total"]["unneeded_escalation_rate"] == 0.5
    assert r["calibration"]["conf_consistency"]["binning"] == "value"
    assert r["calibration"]["conf_consistency"]["brier"] is not None
    text = render(r)
    assert "Brier" in text and "0.70" in text


def test_questions_and_missing_answers_are_no_corrections():
    records = [
        *[rec("L2", "escalate", 0.7, True, "approve", False)] * 8,
        *[rec("L2", "escalate", 0.6, False, "reject", True)] * 2,
        *[rec("L2", "needs_human", 1.0, True, "provide_info", True)] * 4,     # old records: corrected = True
        rec("L2", "needs_human", 1.0, True, "provide_info", None),            # new records: no judgement
        rec("L2", "escalate", 0.7, None, "reject", None),                     # nobody gave a valid answer
        rec("L2", "escalate", 0.7),                                           # not answered yet
    ]
    r = build_report(records)["total"]
    assert r["correction_rate"] == 0.2 and r["unneeded_escalation_rate"] == 0.8
    assert r["n_reviews"] == 10 and r["n_questions"] == 5
    text = render(build_report(records))
    assert "Rückfragen" in text and "Freigaben" in text and "20%" in text


def test_correction_rate_without_reviews_is_unknown():
    r = build_report([rec("L3", "auto", 1.0), rec("L3", "needs_human", 1.0, True, "provide_info", True)])["total"]
    assert r["correction_rate"] is None and r["unneeded_escalation_rate"] is None


# ------------------------------------------------------------ correction rate

def order(qty=25, supplier="Rhineland Mill", uom="Kg", **data):
    return {"tool": "erp_create", "args": {"doctype": "Purchase Order", "data": {
        "supplier": supplier, "items": [{"item_code": "RM-001", "qty": qty, "uom": uom, "rate": 0.6}], **data}}}


def step(level, decision, human=None, corrected=None, correct=None, sid="s1", tool="erp_create", pid="p1",
         hits=(), before=None, after=None, risk="draft"):
    return {**rec(level, decision, 1.0, correct, human, corrected, risk), "step_id": sid, "tool": tool,
            "process_id": pid, "rule_hits": list(hits), "chosen_action": before or order(), "final_action": after}


def test_only_first_proposals_with_content_count():
    records = [
        step("L1", "escalate", "approve", False),
        step("L1", "escalate", "approve", False, sid="s2", tool="erp_submit", risk="submit"),       # only booking
        step("L1", "escalate", "revise", True, sid="s3"),
        step("L1", "escalate", "approve", False, sid="s3", hits=["employee_change"], after=order(50)),   # the same step
        step("L1", "escalate", "cancel", None, sid="s4"),                                           # no judgement
        step("L1", "needs_human", "provide_info", None, sid="s5"),
        step("L1", "escalate", "reject", None, sid="s6", hits=["invoice_mismatch"]),
        step("L1", "blocked", sid="s7"),
        step("L1", "auto", sid="s8", tool="erp_search", risk="read"),
        step("L1", "escalate", sid="s9"),                                                           # not answered yet
        step("L1", "escalate", "reject", True, sid="s10"),
    ]
    r = build_report(records)["total"]
    assert (r["n_reviews"], r["n_corrected"], r["correction_rate"]) == (3, 2, pytest.approx(2 / 3))
    assert r["n_proposals"] == 5 and r["n_questions"] == 1


def test_correction_need_compares_the_levels():
    """The same mistakes, only found by different people: 2 of 10 on every level."""
    def level(name, shown, corrected, wrong):
        return [*[step(name, "escalate", "reject", True, False)] * corrected,
                *[step(name, "escalate", "approve", False, True)] * (shown - corrected),
                *[step(name, "auto", correct=False)] * wrong,
                *[step(name, "auto", correct=True)] * (10 - shown - wrong)]

    r = build_report([*level("L1", 10, 2, 0), *level("L2", 2, 1, 1), *level("L3", 0, 0, 2)])["by_level"]
    assert [r[lv]["correction_rate"] for lv in ("L1", "L2", "L3")] == [0.2, 0.5, None]
    assert [r[lv]["correction_need"] for lv in ("L1", "L2", "L3")] == [0.2, 0.2, 0.2]


def test_correction_need_without_labels_is_unknown_or_marked():
    shown = step("L2", "escalate", "reject", True, False)
    r = build_report([shown, step("L2", "auto")])
    assert r["total"]["correction_need"] is None and r["total"]["n_auto_unlabelled"] == 1

    r = build_report([shown, step("L2", "auto"), step("L2", "auto", correct=True)])
    assert r["total"]["correction_need"] == 0.5
    assert "50%*" in render(r)


def test_what_was_corrected():
    records = [
        step("L1", "escalate", "revise", True),                                                   # 25 -> 40 -> 50
        step("L1", "escalate", "revise", True, hits=["employee_change"], before=order(40)),
        step("L1", "escalate", "approve", False, hits=["employee_change"], before=order(50),
             after=order(50, remarks="with the change", schedule_date="")),
        step("L1", "escalate", "select", True, sid="s2", after=order(supplier="Bio-Mühle", uom="Bag")),
        step("L1", "escalate", "reject", True, sid="s3"),
        step("L1", "escalate", "revise", True, sid="s4"),                                         # then stopped
        step("L1", "escalate", "cancel", None, sid="s4", hits=["employee_change"]),
        step("L1", "escalate", "revise", True, sid="s1", pid="p2", tool="erp_update",
             before={"tool": "erp_update", "args": {"doctype": "Purchase Order", "name": "PO-1", "changes": {"schedule_date": "2026-12-24"}}}),
        step("L1", "escalate", "approve", False, sid="s1", pid="p2", hits=["employee_change"], tool="erp_update",
             after={"tool": "erp_update", "args": {"doctype": "Purchase Order", "name": "PO-1", "changes": {"schedule_date": "2026-12-28"}}}),
    ]
    r = build_report(records)
    assert r["corrected_fields"] == {"Menge": 1, "Lieferant": 1, "Einheit": 1, "abgelehnt": 1, "Datum": 1,
                                     "Änderung nicht ausgeführt": 1}
    assert r["total"]["n_corrected"] == 5
    text = render(r)
    assert "KORREKTUREN" in text and "Was korrigiert wurde:" in text and "Menge 1×" in text
