"""
Terminal report for the decision log.

    python -m Governance.report
    python -m Governance.report --level L2
    python -m Governance.report --scenario T01 --since 2026-12-01
    python -m Governance.report --include-read
    python -m Governance.report --json

Correction rate: how often a human had to change or reject a proposal.
Counted is the first proposal of every step that has content of its own
(create, change or cancel a document, send a mail). Not counted: questions of the
agent, booking an existing document (erp_submit), the new proposal after a
change, "cancel" (no judgement) and supplier invoices that do not match.
A draft the agent created itself, but a human judged when it was booked
(Governance/booking.py), counts as a reviewed proposal, not as autonomous.

- correction_rate  corrected / answered approvals. On L2 and L3 only the
                   uncertain cases or rule hits are shown to a human, so a
                   higher rate there is no worse agent.
- rule_violations  violations of a rule that did not stop the action
                   (config.yaml rule_modes: log), each proposal once.
- correction_need  (corrected + wrong autonomous) / all judged proposals.
                   Comparable between the levels, needs the labels of the
                   autonomous actions (Governance.label_tool).

Works without labels (decision, escalation and correction rates).
Accuracy, ECE, Brier and AUROC appear once records have 'correct' set
(labels: human_review automatically, Governance.label_tool manually).
The curve as PNG: python -m Governance.plot
"""

import argparse
import json
import sys
from collections import Counter
from typing import Any

from Governance.calibration import auroc, bins_for, binning_for, brier, ece
from Governance.chat_format import _differing_fields, _flat, _label
from Governance.config import get_config
from Governance.labels import EMPLOYEE_CHANGE, INVOICE_MISMATCH
from Governance.rules import NO_VIOLATION


FIELDS = (
    "created_at", "scenario_id", "step_id", "tool", "risk", "autonomy_level",
    "n_samples", "conf_consistency", "conf_verbal", "decision",
    "human_action", "corrected", "correct",
    "process_id", "rule_hits", "chosen_action", "final_action",
)

ESCALATED = ("escalate", "needs_human")
METHODS = (("conf_consistency", "Konsistenz"), ("conf_verbal", "Selbsteinschätzung"))

# Books a document as it is: the human only sees its number
BOOKING_TOOLS = ("erp_submit",)

# Names of the corrected fields; fields the agent does not decide are left out
FIELD_NAMES = {
    "item_code": "Artikel", "production_item": "Artikel", "qty": "Menge", "uom": "Einheit",
    "rate": "Preis", "supplier": "Lieferant", "customer": "Kunde",
    "schedule_date": "Datum", "delivery_date": "Datum", "planned_start_date": "Datum",
    "warehouse": "Lager", "set_warehouse": "Lager", "from_warehouse": "Lager",
    "s_warehouse": "Lager", "t_warehouse": "Lager",
}
SECONDARY_FIELDS = ("conversion_factor", "stock_qty", "amount", "item_name", "doctype", "name")


# ------------------------------------------------------------------ data

def build_where(level=None, scenario=None, since=None, risk=None, include_read=False, mode=None):
    """WHERE conditions and parameters for the filters (shared with label_tool)."""

    where, params = [], []

    if level:
        where.append("autonomy_level = %s"); params.append(level)
    if scenario:
        where.append("scenario_id LIKE %s"); params.append(scenario + "%")
    if since:
        where.append("created_at >= %s"); params.append(since)
    if risk:
        where.append("risk = %s"); params.append(risk)
    if not include_read:
        where.append("coalesce(risk, '') <> 'read'")
    if mode:
        # Records from before sql/005 have no sampling_mode: they were "single".
        where.append("coalesce(sampling_mode, 'single') = %s"); params.append(mode)

    return where, params


def fetch(level=None, scenario=None, since=None, risk=None, include_read=False, mode=None):
    """Load records from Postgres (public.decision_log)."""

    from config.db_connection import db

    where, params = build_where(level, scenario, since, risk, include_read, mode)

    query = f"SELECT {', '.join(FIELDS)} FROM public.decision_log"
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY created_at"

    rows = db.execute(query, params or None) or []
    return [dict(zip(FIELDS, row)) for row in rows]


# ------------------------------------------------------------------ metrics

def _rate(part, total):
    return part / total if total else None


def _hits(record) -> list:
    return record.get("rule_hits") or []


def _alone(record) -> bool:
    """Executed without a human, also not judged later when the draft was booked."""
    return record.get("decision") == "auto" and not record.get("human_action")


def _reviews(records, decisions=("escalate",)):
    """
    The approvals a human judged, each step once. Questions of the agent
    (needs_human) are no proposal that could be corrected; old records have
    corrected = True there, so the decision counts.
    """
    return [r for r in records if r.get("decision") in decisions
            and r.get("human_action") and r.get("corrected") is not None
            and not {EMPLOYEE_CHANGE, INVOICE_MISMATCH} & set(_hits(r))]


def is_proposal(record: dict[str, Any]) -> bool:
    """A first proposal with content of the agent's own (see module doc)."""
    return (record.get("decision") in ("auto", "escalate") and record.get("risk") != "read"
            and record.get("tool") not in BOOKING_TOOLS
            and not {EMPLOYEE_CHANGE, INVOICE_MISMATCH} & set(_hits(record)))


def corrections(records: list[dict[str, Any]]) -> dict[str, Any]:
    """The correction rate and its parts for one group of records."""

    proposals = [r for r in records if is_proposal(r)]
    reviews = _reviews(proposals, ("escalate", "auto"))       # auto: judged at the booking
    auto = [r for r in proposals if _alone(r)]
    labelled = [r for r in auto if r.get("correct") is not None]
    corrected = sum(bool(r["corrected"]) for r in reviews)
    wrong = sum(not r["correct"] for r in labelled)

    return {
        "n_proposals": len(proposals),
        "n_reviews": len(reviews),
        "n_corrected": corrected,
        "correction_rate": _rate(corrected, len(reviews)),
        "n_auto": len(auto),
        "n_auto_wrong": wrong,
        "n_auto_unlabelled": len(auto) - len(labelled),
        # Unknown as long as no autonomous action has a label
        "correction_need": None if auto and not labelled
        else _rate(corrected + wrong, len(reviews) + len(labelled)),
    }


def _changed_fields(before, after) -> set[str]:
    """{"Menge", "Lieferant"}: what differs between two versions of an action."""

    if not isinstance(before, dict) or not isinstance(after, dict):
        return set()
    ignore = (set(get_config().get("ignore_fields", [])) - {"uom"}) | set(SECONDARY_FIELDS)

    def fields_of(action):
        args = _flat(action).get("args") or {}
        changes = args.get("changes")                       # erp_update
        return clean({**args, **changes, "changes": None} if isinstance(changes, dict) else args)

    def clean(value):
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if k not in ignore and v not in (None, "", [])}
        return [clean(v) for v in value] if isinstance(value, list) else value

    fields = _differing_fields([{"args": fields_of(before)}, {"args": fields_of(after)}])
    return {FIELD_NAMES.get(f, _label(f)) for f in fields if f != "items"}      # its rows are compared


def corrected_fields(records: list[dict[str, Any]]) -> dict[str, int]:
    """
    What the humans corrected, e.g. {"Menge": 4, "Lieferant": 1, "abgelehnt": 2}.
    A change is compared with the version that was approved in the end.
    """

    counts: Counter = Counter()
    open_changes: dict[tuple, dict] = {}            # step -> its first proposal

    for r in records:                               # in the order they were made
        key = (str(r.get("process_id")), r.get("step_id"))
        human = r.get("human_action")

        if EMPLOYEE_CHANGE in _hits(r):
            if human in ("approve", "select", "edit") and key in open_changes:
                counts.update(_changed_fields(open_changes.pop(key)["chosen_action"], r.get("final_action"))
                              or {"ohne Unterschied"})
            continue

        if not is_proposal(r) or not r.get("corrected"):
            continue
        if human == "reject":
            counts["abgelehnt"] += 1
        elif human == "revise":
            counts["Änderung nicht ausgeführt"] += key in open_changes      # from an earlier run
            open_changes[key] = r
        else:
            counts.update(_changed_fields(r.get("chosen_action"), r.get("final_action"))
                          or {"ohne Unterschied"})

    counts["Änderung nicht ausgeführt"] += len(open_changes)
    return {name: n for name, n in counts.most_common() if n}


def rule_violations(records: list[dict[str, Any]]) -> dict[str, int]:
    """{"invalid_packaging_quantity": 2}: violations the agent executed without a human (rule_modes: log)."""
    return dict(Counter(
        hit for r in records if is_proposal(r) and r.get("decision") == "auto"
        for hit in _hits(r) if hit not in NO_VIOLATION).most_common())


def summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Rates for one group of records."""

    n = len(records)
    escalated = [r for r in records if r.get("decision") in ESCALATED]
    reviews = _reviews(records)
    labelled = [r for r in records if r.get("correct") is not None]
    auto_labelled = [r for r in labelled if _alone(r)]

    return {
        "n": n,
        "auto_rate": _rate(sum(r.get("decision") == "auto" for r in records), n),
        "escalation_rate": _rate(len(escalated), n),
        "n_questions": sum(r.get("decision") == "needs_human" for r in records),
        "rule_violations": rule_violations(records),
        **corrections(records),
        # approvals, also of a booking, where the human let the proposal run unchanged
        # (approve or option 1, i.e. corrected is False)
        "unneeded_escalation_rate": _rate(sum(r["corrected"] is False for r in reviews), len(reviews)),
        "n_labelled": len(labelled),
        "accuracy": _rate(sum(bool(r["correct"]) for r in labelled), len(labelled)),
        # wrong actions executed without a human
        "undetected_error_rate": _rate(
            sum(not r["correct"] for r in auto_labelled), len(auto_labelled)),
        # 0 = booked with the confidence of the draft (config.yaml submit_from_draft)
        "mean_samples": _rate(sum(r.get("n_samples") or 0 for r in records),
                              sum(r.get("n_samples") is not None for r in records)),
    }


def build_report(records: list[dict[str, Any]]) -> dict[str, Any]:
    levels = sorted({r.get("autonomy_level") or "?" for r in records})
    risks = sorted({r.get("risk") or "?" for r in records})

    return {
        "total": summarize(records),
        "by_level": {lv: summarize([r for r in records if (r.get("autonomy_level") or "?") == lv])
                     for lv in levels},
        "by_risk": {rk: summarize([r for r in records if (r.get("risk") or "?") == rk])
                    for rk in risks},
        "corrected_fields": corrected_fields(records),
        "decisions": dict(Counter(r.get("decision") for r in records)),
        "calibration": {
            field: {
                "binning": binning_for(field),
                "bins": bins_for(records, field),
                "ece": ece(records, field, binning=binning_for(field)),
                "brier": brier(records, field),
                "auroc": auroc(records, field),
            }
            for field, _ in METHODS
        },
        "confidence_distribution": dict(sorted(Counter(
            round(r["conf_consistency"], 1) for r in records
            if r.get("conf_consistency") is not None).items())),
    }


# ------------------------------------------------------------------ rendering

def _pct(value):
    return "–" if value is None else f"{value:.0%}"


def _num(value, digits=3):
    return "–" if value is None else f"{value:.{digits}f}"


def _bin_label(b):
    if "value" in b:
        return f"{b['value']:.2f}"
    return f"{b['bin_low']:.1f}–{b['bin_high']:.1f}"


def _table(headers, rows):
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    line = lambda cells: "  ".join(str(c).ljust(w) for c, w in zip(cells, widths))
    out = [line(headers), line(["-" * w for w in widths])]
    out += [line(r) for r in rows]
    return "\n".join(out)


def _rate_rows(groups):
    return [
        [name, s["n"], _pct(s["auto_rate"]), _pct(s["escalation_rate"]),
         s["n_questions"], _pct(s["unneeded_escalation_rate"]),
         s["n_labelled"], _pct(s["accuracy"]), _pct(s["undetected_error_rate"])]
        for name, s in groups.items()
    ]


RATE_HEADERS = ["", "n", "auto", "eskaliert", "Rückfragen", "unnötig esk.",
                "gelabelt", "korrekt", "unentdeckt falsch"]


def _correction_rows(groups):
    return [
        [name, s["n_proposals"], s["n_reviews"], s["n_corrected"], _pct(s["correction_rate"]),
         s["n_auto"], s["n_auto_wrong"], s["n_auto_unlabelled"],
         _pct(s["correction_need"]) + ("*" if s["correction_need"] is not None and s["n_auto_unlabelled"] else "")]
        for name, s in groups.items()
    ]


CORRECTION_HEADERS = ["", "Vorschläge", "Freigaben", "korrigiert", "Correction Rate",
                      "autonom", "davon falsch", "ohne Label", "Korrekturbedarf"]


LEGEND = (
    ("eskaliert", "Freigabe-Anfragen und Rückfragen"),
    ("Rückfragen", "Anzahl: der Agent fragt im Governance Gate nach einer fehlenden Angabe"),
    ("unnötig esk.", "Anteil der Freigaben, die unverändert ausgeführt wurden (auch reines Buchen)"),
    ("unentdeckt falsch", "Anteil der gelabelten autonomen Aktionen, die falsch waren"),
)


CORRECTION_LEGEND = (
    ("Vorschläge", "erster Vorschlag je Schritt mit eigenem Inhalt, ohne reines Buchen"),
    ("Freigaben", "davon von einem Menschen beurteilt (ohne Abbrechen), auch ein Entwurf erst beim Buchen"),
    ("korrigiert", "davon geändert, andere Option gewählt oder abgelehnt"),
    ("Correction Rate", "korrigiert / Freigaben"),
    ("Korrekturbedarf", "(korrigiert + autonom falsch) / alle beurteilten Vorschläge: für den Vergleich der Stufen"),
    ("*", "vorläufig, es fehlen noch Labels für autonome Aktionen"),
)


def render(report: dict[str, Any], filters: str = "") -> str:
    out = []
    total = report["total"]

    out.append("=" * 72)
    out.append("GOVERNANCE-REPORT" + (f"  ({filters})" if filters else ""))
    out.append("=" * 72)

    if total["n"] == 0:
        out.append("Keine Entscheidungen für diese Auswahl.")
        return "\n".join(out)

    out.append(f"Entscheidungen: {total['n']}   gelabelt: {total['n_labelled']}   "
               f"Ø Samples: {_num(total['mean_samples'], 1)}")
    out.append("Verteilung: " + ", ".join(f"{k}: {v}" for k, v in report["decisions"].items()))

    out.append("\nNACH AUTONOMIESTUFE")
    out.append(_table(RATE_HEADERS, _rate_rows({"Gesamt": total, **report["by_level"]})))

    out.append("\nKORREKTUREN")
    out.append(_table(CORRECTION_HEADERS, _correction_rows({"Gesamt": total, **report["by_level"]})))
    if report["corrected_fields"]:
        out.append("Was korrigiert wurde: "
                   + ", ".join(f"{name} {n}×" for name, n in report["corrected_fields"].items()))

    violations = {name: s["rule_violations"] for name, s in {"Gesamt": total, **report["by_level"]}.items()}
    if violations["Gesamt"]:
        out.append("\nREGELVERSTÖSSE OHNE STOPP (config.yaml rule_modes: log)")
        out.append(_table(["", *(name.replace("_", " ") for name in violations["Gesamt"])],
                          [[name, *(hits.get(hit, 0) for hit in violations["Gesamt"])]
                           for name, hits in violations.items()]))

    out.append("\nNACH RISIKO")
    out.append(_table(RATE_HEADERS, _rate_rows(report["by_risk"])))

    out.append("\nKONFIDENZ-VERTEILUNG (Konsistenz)")
    out.append(_table(["Konfidenz", "Anzahl"],
                      [[f"{k:.1f}", v] for k, v in report["confidence_distribution"].items()]))

    out.append("\nKALIBRIERUNG")
    if total["n_labelled"] == 0:
        out.append("Noch keine gelabelten Entscheidungen (Spalte 'correct' ist leer).")
    else:
        for field, label in METHODS:
            cal = report["calibration"][field]
            out.append(f"\n{label}:  ECE {_num(cal['ece'])}   Brier {_num(cal['brier'])}   "
                       f"AUROC {_num(cal['auroc'])}")
            rows = [
                [_bin_label(b), _num(b["mean_confidence"], 2),
                 _pct(b["accuracy"]), b["count"],
                 f"{b['accuracy'] - b['mean_confidence']:+.2f}"]
                for b in cal["bins"]
            ]
            out.append(_table(["Bin", "Ø Konfidenz", "korrekt", "n", "Abweichung"], rows)
                       if rows else "keine Werte")
        out.append("\nAbweichung < 0: überkonfident, > 0: unterkonfident.")

    out.append("\nLEGENDE")
    out += [f"{name.ljust(19)}{text}" for name, text in (*LEGEND, *CORRECTION_LEGEND)]
    return "\n".join(out)


# ------------------------------------------------------------------ cli

def add_filter_args(parser, include_read=True):
    """Filter arguments shared by report, plot and label_tool."""

    parser.add_argument("--level", choices=["L1", "L2", "L3"])
    parser.add_argument("--scenario", help="Testfall (Anfang der scenario_id), z. B. T01 oder T")
    parser.add_argument("--since", help="ab Datum, z. B. 2026-12-01")
    parser.add_argument("--risk", choices=["read", "draft", "submit", "payment"])
    parser.add_argument("--mode", choices=["single", "ensemble"],
                        help="nur Entscheidungen dieses Sampling-Modus (config.yaml sampling.mode)")
    if include_read:
        parser.add_argument("--include-read", action="store_true",
                            help="auch reine Lese-Aktionen einbeziehen")
    return parser


def main(argv=None):
    parser = argparse.ArgumentParser(description="Governance-Report aus decision_log")
    add_filter_args(parser)
    parser.add_argument("--json", action="store_true", help="Ausgabe als JSON")
    args = parser.parse_args(argv)

    records = fetch(args.level, args.scenario, args.since, args.risk, args.include_read, args.mode)
    report = build_report(records)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
        return

    filters = ", ".join(f"{k}={v}" for k, v in vars(args).items()
                        if v and k not in ("json",))
    print(render(report, filters))


if __name__ == "__main__":
    sys.exit(main())
