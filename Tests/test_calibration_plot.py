"""
Smoke test for the calibration curve PNG (Governance/plot.py).
No database: the records are passed directly.
"""

from Governance.calibration import wilson
from Governance.plot import plot_by_risk, plot_calibration, summary


def rec(conf, verbal, correct, risk="draft"):
    return {"conf_consistency": conf, "conf_verbal": verbal, "correct": correct, "risk": risk}


RECORDS = (
    [rec(1.0, 0.95, True)] * 8 + [rec(1.0, 0.9, False)]
    + [rec(0.7, 0.9, True)] * 2 + [rec(0.7, 0.85, False)]
    + [rec(1.0, 1.0, None)]                # not labelled
    + [rec(1.0, 1.0, False, risk="read")]  # read actions are not part of the curve
)


def test_plot_writes_png(tmp_path):
    out = plot_calibration(RECORDS, tmp_path / "sub" / "curve.png", subtitle="test")
    assert out == tmp_path / "sub" / "curve.png"
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_no_labels_no_file(tmp_path):
    unlabelled = [{**r, "correct": None} for r in RECORDS]
    assert plot_calibration(unlabelled, tmp_path / "curve.png") is None
    assert not (tmp_path / "curve.png").exists()


def test_summary_per_signal():
    labelled = [r for r in RECORDS if r["correct"] is not None and r["risk"] != "read"]
    s = summary(labelled, "conf_consistency")
    assert [b["value"] for b in s["bins"]] == [0.7, 1.0]
    assert s["n"] == 12
    assert summary(labelled, "conf_verbal")["n"] == 12



def test_plot_by_risk(tmp_path):
    records = RECORDS + [rec(0.8, 0.9, True, risk="submit"), rec(0.8, 0.9, False, risk="submit")]
    out = plot_by_risk(records, tmp_path / "risk.png", thresholds={"draft": 0.6, "submit": 0.8, "payment": 1.01})
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"

    only_read = [rec(1.0, 1.0, True, risk="read")]
    assert plot_by_risk(only_read, tmp_path / "none.png", thresholds={}) is None


def test_wilson_interval():
    low, high = wilson(0.9, 10)
    assert (round(low, 2), round(high, 2)) == (0.6, 0.98)
    assert wilson(1.0, 5)[1] == 1.0
