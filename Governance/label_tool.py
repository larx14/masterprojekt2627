"""
Label tool for the decision log (data for the calibration curve).

    python -m Governance.label_tool                      # label open decisions
    python -m Governance.label_tool --since 2026-12-05 --level L2
    python -m Governance.label_tool --relabel            # also show labelled ones
    python -m Governance.label_tool --auto               # label from stored human reactions

A label answers one question: was the agent's majority decision
(its proposal) right? How sure the agent was is logged separately.

Escalations are labelled automatically when the human answers
(human_review_node). This tool is for everything else, above all
decisions the agent executed on its own (decision 'auto').
--auto labels older records that already have a human reaction
(best effort, see Governance/labels.py: label_from_log).

Answers: j = right, n = wrong, s = skip, q = quit.
Read-only actions are never shown (they are not part of the curve).
"""

import argparse
import sys
from collections import Counter
from typing import Any, Callable

from Governance import decision_log
from Governance.chat_format import action_lines
from Governance.config import get_config
from Governance.fingerprint import INVALID
from Governance.labels import label_from_log, winner_key
from Governance.report import add_filter_args, build_where


FIELDS = (
    "id", "created_at", "autonomy_level", "risk", "tool", "decision", "reason",
    "conf_consistency", "conf_verbal", "n_samples", "human_action", "corrected",
    "correct", "instruction", "step_description", "chosen_action", "final_action",
    "distribution",
)

HUMAN_LABELS = {
    "approve": "freigegeben",
    "select": "Option gewählt",
    "edit": "bearbeitet",
    "reject": "abgelehnt",
    "provide_info": "Angaben ergänzt",
}

PROMPT = "Vorschlag richtig? [j]a / [n]ein / [s]kip / [q]uit: "


# ------------------------------------------------------------------ data

def fetch_records(level=None, scenario=None, since=None, risk=None,
                  relabel=False, only_reviewed=False, mode=None) -> list[dict[str, Any]]:
    """Load the decisions to label from Postgres (needs sql/003)."""

    from config.db_connection import db

    where, params = build_where(level, scenario, since, risk, include_read=False, mode=mode)
    if not relabel:
        where.append("correct IS NULL")
    if only_reviewed:
        where.append("human_action IS NOT NULL")

    query = f"SELECT {', '.join(FIELDS)} FROM public.decision_log"
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY created_at"

    rows = db.execute(query, params or None) or []
    return [dict(zip(FIELDS, row)) for row in rows]


# ------------------------------------------------------------------ display

def _time(value) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if hasattr(value, "strftime") else str(value or "–")


def _confidence(record: dict[str, Any]) -> str:
    conf, n = record.get("conf_consistency"), record.get("n_samples")
    if conf is None:
        return "–"
    votes = f" ({round(conf * n)}/{n})" if n else ""
    return f"{conf:.2f}{votes}"


def _action(action: dict[str, Any] | None) -> list[str]:
    lines = action_lines(action) if isinstance(action, dict) else []
    return [f"  - {line}" for line in lines] or ["  –"]


def case_text(record: dict[str, Any], position: int | None = None, total: int | None = None) -> str:
    """Everything needed to judge one decision, as text."""

    verbal = record.get("conf_verbal")
    head = [
        f"[{position}/{total}]" if position else "",
        _time(record.get("created_at")),
        record.get("autonomy_level") or "?",
        f"Risiko: {record.get('risk') or '?'}",
        f"Entscheidung: {record.get('decision') or '?'}",
        f"Konfidenz: {_confidence(record)}",
        f"Selbsteinschätzung: {verbal:.2f}" if verbal is not None else "",
    ]

    lines = ["=" * 72, "  ".join(p for p in head if p), "-" * 72]
    lines.append(f"Anfrage:  {record.get('instruction') or '–'}")
    lines.append(f"Schritt:  {record.get('step_description') or '–'}")
    lines.append(f"Grund:    {record.get('reason') or '–'}")

    if winner_key(record) == INVALID:
        lines.append("Hinweis:  Die meisten Samples waren ungültig.")

    if record.get("decision") == "needs_human":
        lines.append("Agent:    hat nach fehlenden Angaben gefragt. Richtig = die Rückfrage war berechtigt.")
        lines.append("Unvollständiger Vorschlag:")
    else:
        lines.append("Vorschlag des Agenten (Mehrheit):")
    lines += _action(record.get("chosen_action"))

    human = record.get("human_action")
    if human:
        lines.append(f"Mensch:   {HUMAN_LABELS.get(human, human)}")
        final = record.get("final_action")
        if isinstance(final, dict) and final != record.get("chosen_action"):
            lines.append("Ausgeführt:")
            lines += _action(final)

    if record.get("correct") is not None:
        lines.append(f"Aktuelles Label: {'richtig' if record['correct'] else 'falsch'}")

    return "\n".join(lines)


# ------------------------------------------------------------------ labelling

def parse_answer(text: str | None):
    """True / False / 'skip' / 'quit', or None for an unknown answer."""

    t = (text or "").strip().lower()
    if t in ("j", "ja", "y", "yes", "r", "richtig"):
        return True
    if t in ("n", "nein", "no", "f", "falsch"):
        return False
    if t in ("", "s", "skip"):
        return "skip"
    if t in ("q", "quit", "exit"):
        return "quit"
    return None


def run_interactive(
    records: list[dict[str, Any]],
    ask: Callable[[str], str] = input,
    update: Callable[[str, dict], None] | None = None,
    out: Callable[[str], None] = print,
) -> Counter:
    """Ask for a label per record and write it immediately."""

    update = update or decision_log.update
    counts = Counter()

    for position, record in enumerate(records, start=1):
        out("")
        out(case_text(record, position, len(records)))

        while True:
            try:
                answer = parse_answer(ask(PROMPT))
            except EOFError:
                answer = "quit"
            if answer is not None:
                break
            out("Bitte j, n, s oder q eingeben.")

        if answer == "quit":
            break
        if answer == "skip":
            counts["übersprungen"] += 1
            continue

        update(str(record["id"]), {"correct": answer})
        counts["richtig" if answer else "falsch"] += 1

    return counts


def run_auto(
    records: list[dict[str, Any]],
    update: Callable[[str, dict], None] | None = None,
    ignore_fields: list[str] | None = None,
) -> Counter:
    """Label records from their stored human reaction (labels.label_from_log)."""

    update = update or decision_log.update
    ignore = ignore_fields if ignore_fields is not None else get_config().get("ignore_fields", [])
    counts = Counter()

    for record in records:
        label = label_from_log(record, ignore)
        if label is None:
            counts["ohne Label"] += 1
            continue
        update(str(record["id"]), {"correct": label})
        counts["richtig" if label else "falsch"] += 1

    return counts


# ------------------------------------------------------------------ cli

def _summary(counts: Counter) -> str:
    return ", ".join(f"{k}: {v}" for k, v in counts.items()) or "nichts gelabelt"


def main(argv=None):
    parser = argparse.ArgumentParser(description="Entscheidungen im decision_log labeln")
    add_filter_args(parser, include_read=False)
    parser.add_argument("--relabel", action="store_true",
                        help="auch bereits gelabelte Entscheidungen zeigen bzw. überschreiben")
    parser.add_argument("--auto", action="store_true",
                        help="nur aus gespeicherten Reaktionen des Menschen labeln (ohne Rückfrage)")
    args = parser.parse_args(argv)

    records = fetch_records(args.level, args.scenario, args.since, args.risk,
                            relabel=args.relabel, only_reviewed=args.auto, mode=args.mode)

    if not records:
        print("Keine passenden Entscheidungen.")
        return 0

    if args.auto:
        print(f"{len(records)} Entscheidungen mit Reaktion des Menschen.")
        print("Ergebnis: " + _summary(run_auto(records)))
        return 0

    print(f"{len(records)} Entscheidungen zu labeln. Leere Eingabe = skip.")
    print("Ergebnis: " + _summary(run_interactive(records)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
