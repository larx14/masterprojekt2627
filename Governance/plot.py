"""
Calibration curve (reliability diagram) as PNG.

    python -m Governance.plot
    python -m Governance.plot --level L2 --since 2026-12-05
    python -m Governance.plot --out reports/kurve.png

Top: share of correct decisions per confidence, for both signals
(consistency = agreement of the samples, self-assessment = verbal
confidence of the LLM). The diagonal is perfect calibration; points
below it are overconfident. Bottom: number of labelled decisions per bin.

Only labelled, non-read decisions are used (labels: human_review
automatically, python -m Governance.label_tool manually).
"""

import argparse
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from Governance.calibration import auroc, bins_for, binning_for, brier, ece
from Governance.report import add_filter_args, fetch


REPORT_DIR = Path(__file__).resolve().parent.parent / "reports"

# (field, legend name, color, marker)
# Colors: categorical slots 1 and 2 of the validated default palette;
# the marker shape is the second channel, so identity is not color alone.
SIGNALS = (
    ("conf_consistency", "Consistency (sample agreement)", "#257de0", "o"),
    ("conf_verbal", "Self-assessment (verbal)", "#f47230", "s"),
)

TEXT = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e7e7e7"


def _fmt(value) -> str:
    return "–" if value is None else f"{value:.3f}"


def summary(records: list[dict[str, Any]], field: str) -> dict[str, Any]:
    """Bins and metrics of one signal."""

    binning = binning_for(field)
    bins = bins_for(records, field, binning)
    return {
        "bins": bins,
        "n": sum(b["count"] for b in bins),
        "ece": ece(records, field, binning=binning),
        "brier": brier(records, field),
        "auroc": auroc(records, field),
    }


def plot_calibration(
    records: list[dict[str, Any]],
    out_path: str | Path,
    subtitle: str = "",
) -> Path | None:
    """
    Draw the calibration curve into out_path.
    Returns the path, or None if no record is labelled.
    """

    labelled = [
        r for r in records
        if r.get("correct") is not None and r.get("risk") != "read"
    ]
    if not labelled:
        return None

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax, ax_n) = plt.subplots(
        2, 1, figsize=(7.5, 8), sharex=True,
        gridspec_kw={"height_ratios": [3, 1], "hspace": 0.08},
    )

    ax.plot([0, 1], [0, 1], linestyle="--", linewidth=1, color=TEXT_SECONDARY,
            label="Perfect calibration", zorder=1)

    for field, name, color, marker in SIGNALS:
        s = summary(labelled, field)
        if not s["bins"]:
            continue

        xs = [b["mean_confidence"] for b in s["bins"]]
        ys = [b["accuracy"] for b in s["bins"]]
        ns = [b["count"] for b in s["bins"]]

        ax.plot(
            xs, ys, color=color, linewidth=2, marker=marker, markersize=8,
            markeredgecolor="white", markeredgewidth=1.5, zorder=3,
            label=(f"{name}\nECE {_fmt(s['ece'])} · Brier {_fmt(s['brier'])} · "
                   f"AUROC {_fmt(s['auroc'])} · n = {s['n']}"),
        )

        # Count bars: consistency at its exact values, self-assessment at
        # the centres of its tenth bins, so the two never overlap.
        if binning_for(field) == "value":
            positions = [b["value"] for b in s["bins"]]
        else:
            positions = [(b["bin_low"] + b["bin_high"]) / 2 for b in s["bins"]]
        ax_n.bar(positions, ns, width=0.03, color=color, edgecolor="white",
                 linewidth=1, label=name)

    for a in (ax, ax_n):
        a.grid(True, color=GRID, linewidth=0.8)
        a.set_axisbelow(True)
        for side in ("top", "right"):
            a.spines[side].set_visible(False)
        for side in ("left", "bottom"):
            a.spines[side].set_color(GRID)
        a.tick_params(colors=TEXT_SECONDARY, labelsize=9)

    ax.set_xlim(0, 1.05)
    ax.set_ylim(-0.03, 1.05)
    ax.set_ylabel("Share of correct decisions", color=TEXT)
    ax.set_title("Calibration curve of the governance gate", color=TEXT,
                 fontsize=13, loc="left", pad=22)
    ax.text(0, 1.03, subtitle or "all labelled write decisions",
            transform=ax.transAxes, color=TEXT_SECONDARY, fontsize=9)
    ax.text(0.98, 0.04, "below the diagonal = overconfident\nabove = underconfident",
            transform=ax.transAxes, ha="right", va="bottom",
            color=TEXT_SECONDARY, fontsize=8)
    ax.legend(loc="upper left", fontsize=8, frameon=False, labelcolor=TEXT)

    ax_n.set_xlabel("Confidence", color=TEXT)
    ax_n.set_ylabel("Decisions", color=TEXT)

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=150, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return out_path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Kalibrierungskurve aus decision_log als PNG")
    add_filter_args(parser, include_read=False)
    parser.add_argument("--out", help="Zieldatei (Standard: reports/calibration_<Zeit>.png)")
    args = parser.parse_args(argv)

    records = fetch(args.level, args.scenario, args.since, args.risk, mode=args.mode)

    filters = ", ".join(f"{k}={v}" for k, v in vars(args).items() if v and k != "out")
    out = args.out or REPORT_DIR / f"calibration_{datetime.now():%Y-%m-%d_%H%M}.png"

    path = plot_calibration(records, out, subtitle=filters)
    if path is None:
        print("Keine gelabelten Entscheidungen für diese Auswahl – keine Grafik erzeugt.")
        print("Labeln: python -m Governance.label_tool")
        return 1

    print(f"Kalibrierungskurve gespeichert: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
