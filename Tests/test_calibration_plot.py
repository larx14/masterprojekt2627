"""
Smoke test for the calibration curve PNG (Governance/plot.py).
No database: the records are passed directly.
"""

from Governance.plot import plot_calibration, summary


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

