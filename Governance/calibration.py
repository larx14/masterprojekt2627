"""
Evaluation: calibration curve, ECE, Brier score and AUROC.

Input: decision log records with a confidence field
(conf_consistency or conf_verbal) and a boolean 'correct'.
Pure functions; fetch_records() reads from Postgres.

Binning:
- conf_consistency only takes a few exact values (5/5, 9/10, 8/10 ...)
  because of the adaptive sampling. Fixed tenth bins would put 0.9 and
  1.0 into one bin, so it is grouped by value ("value").
- conf_verbal is a mean of self-assessments (continuous) and uses
  fixed bins ("fixed").
"""

from collections import defaultdict
from math import sqrt
from typing import Any


# Binning per confidence signal (see module doc)
BINNING = {"conf_consistency": "value", "conf_verbal": "fixed"}


def _pairs(records, conf_field):
    return [
        (float(r[conf_field]), bool(r["correct"]))
        for r in records
        if r.get(conf_field) is not None and r.get("correct") is not None
    ]


def reliability(records: list[dict[str, Any]], conf_field="conf_consistency", n_bins=10):
    """
    Return one entry per non-empty bin:
    {bin_low, bin_high, mean_confidence, accuracy, count}
    """

    pairs = _pairs(records, conf_field)
    bins = []

    for b in range(n_bins):
        low, high = b / n_bins, (b + 1) / n_bins
        members = [
            (c, ok) for c, ok in pairs
            if low <= c < high or (b == n_bins - 1 and c == high)
        ]
        if members:
            bins.append({
                "bin_low": low,
                "bin_high": high,
                "mean_confidence": sum(c for c, _ in members) / len(members),
                "accuracy": sum(ok for _, ok in members) / len(members),
                "count": len(members),
            })

    return bins


def reliability_by_value(records: list[dict[str, Any]], conf_field="conf_consistency", decimals=2):
    """
    Return one entry per distinct confidence value (rounded):
    {value, bin_low, bin_high, mean_confidence, accuracy, count}
    """

    groups: dict[float, list[tuple[float, bool]]] = defaultdict(list)
    for c, ok in _pairs(records, conf_field):
        groups[round(c, decimals)].append((c, ok))

    return [
        {
            "value": value,
            "bin_low": value,
            "bin_high": value,
            "mean_confidence": sum(c for c, _ in members) / len(members),
            "accuracy": sum(ok for _, ok in members) / len(members),
            "count": len(members),
        }
        for value, members in sorted(groups.items())
    ]


def binning_for(conf_field: str) -> str:
    return BINNING.get(conf_field, "fixed")


def bins_for(records, conf_field="conf_consistency", binning=None, n_bins=10):
    """Bins of the calibration curve with the binning of the signal."""

    if (binning or binning_for(conf_field)) == "value":
        return reliability_by_value(records, conf_field)
    return reliability(records, conf_field, n_bins)


def wilson(share: float, n: int, z: float = 1.96) -> tuple[float, float]:
    """95 % interval (Wilson) of a share: how far the point could be off with n cases."""

    centre = share + z * z / (2 * n)
    spread = z * sqrt(share * (1 - share) / n + z * z / (4 * n * n))
    low, high = (centre - spread) / (1 + z * z / n), (centre + spread) / (1 + z * z / n)
    return max(0.0, low), min(1.0, high)


def ece(records, conf_field="conf_consistency", n_bins=10, binning="fixed") -> float | None:
    """Expected Calibration Error (lower is better)."""

    bins = bins_for(records, conf_field, binning, n_bins)
    total = sum(b["count"] for b in bins)

    if total == 0:
        return None

    return sum(
        b["count"] / total * abs(b["accuracy"] - b["mean_confidence"])
        for b in bins
    )


def brier(records, conf_field="conf_consistency") -> float | None:
    """Brier score: mean squared error of confidence vs. correct (lower is better)."""

    pairs = _pairs(records, conf_field)
    if not pairs:
        return None

    return sum((c - float(ok)) ** 2 for c, ok in pairs) / len(pairs)


def auroc(records, conf_field="conf_consistency") -> float | None:
    """
    Probability that a correct decision gets a higher confidence
    than a wrong one (ties count half). None if only one class.
    """

    pairs = _pairs(records, conf_field)
    pos = [c for c, ok in pairs if ok]
    neg = [c for c, ok in pairs if not ok]

    if not pos or not neg:
        return None

    wins = sum(
        1.0 if p > n else 0.5 if p == n else 0.0
        for p in pos for n in neg
    )

    return wins / (len(pos) * len(neg))


def fetch_records(scenario_prefix: str | None = None) -> list[dict[str, Any]]:
    """Load labelled records from Postgres (see Governance.report.fetch)."""

    from Governance.report import fetch

    return [r for r in fetch(scenario=scenario_prefix, include_read=True)
            if r.get("correct") is not None]
