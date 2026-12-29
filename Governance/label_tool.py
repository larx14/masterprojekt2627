"""
Label tool for the decision log (data for the calibration curve).

    python -m Governance.label_tool                      # label open decisions
    python -m Governance.label_tool --since 2026-12-05 --level L2
    python -m Governance.label_tool --relabel            # also show labelled ones
    python -m Governance.label_tool --auto               # label from stored human reactions
    python -m Governance.label_tool --process "Werden" --all-correct   # a whole run at once

A label answers one question: was the agent's majority decision
(its proposal) right? How sure the agent was is logged separately, and it
is only shown after the label: a "5/5" would influence the answer, and
the calibration curve compares exactly these two.

What helps to judge a decision:
- the reports since the request (chat, warehouse, invoice), e.g. "only 380"
- the document in ERPNext, if the step only names it (submit, cancel);
  without ERPNext (VPN) only the link
- the business rules that fired

Escalations are labelled automatically when the human answers
(human_review_node). This tool is for everything else, above all
decisions the agent executed on its own (decision 'auto').
--auto labels older records that already have a human reaction
(best effort, see Governance/labels.py: label_from_log).

--all-correct labels everything the agent executed on its own in one test
run as right, after one confirmation. Only for runs whose documents were
checked in ERPNext and are all right; a run with a mistake is labelled one
by one. It needs --process (ID or part of the name) or --scenario, and
never touches blocked actions, open questions or existing labels.

Answers: j = right, n = wrong, s = skip, q = quit.
Read-only actions are never shown (they are not part of the curve).
"""

import argparse
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from Governance import decision_log
from Governance.chat_format import _label, _num, action_lines, document_lines, document_names, summarize_action
from Governance.config import get_config
from Governance.fingerprint import INVALID
from Governance.labels import INVOICE_MISMATCH, label_from_log, winner_key
from Governance.report import add_filter_args, build_where


FIELDS = (
    "id", "created_at", "autonomy_level", "risk", "tool", "decision", "reason",
    "conf_consistency", "conf_verbal", "n_samples", "human_action", "corrected",
    "correct", "instruction", "step_description", "chosen_action", "final_action",
    "distribution", "process_id", "scenario_id", "rule_hits",
)
PROCESS_NAME = "(SELECT p.name FROM public.process_list p WHERE p.id = decision_log.process_id)"

HUMAN_LABELS = {
    "approve": "freigegeben",
    "select": "Option gewählt",
    "edit": "bearbeitet",
    "revise": "Änderung verlangt",
    "reject": "abgelehnt",
    "cancel": "abgebrochen, ohne Urteil",
    "provide_info": "Angaben ergänzt",
}

DECISIONS = {
    "auto": "allein ausgeführt",
    "escalate": "Freigabe angefragt",
    "needs_human": "Rückfrage gestellt",
    "blocked": "blockiert, nicht ausgeführt",
}

PROMPT = "Vorschlag richtig? [j]a / [n]ein / [s]kip / [q]uit: "
PROMPT_ALL = "Alle in ERPNext geprüft und alle als richtig labeln? [j]a / [n]ein: "


# ------------------------------------------------------------------ data

def fetch_records(level=None, scenario=None, since=None, risk=None,
                  relabel=False, only_reviewed=False, mode=None, process=None) -> list[dict[str, Any]]:
    """Load the decisions to label from Postgres (needs sql/003).
    process: ID of a process or a part of its name."""

    from config.db_connection import db

    where, params = build_where(level, scenario, since, risk, include_read=False, mode=mode)
    if not relabel:
        where.append("correct IS NULL")
    if only_reviewed:
        where.append("human_action IS NOT NULL")
    if process:
        where.append("process_id IN (SELECT id FROM public.process_list "
                     "WHERE id::text = %s OR strpos(lower(name), lower(%s)) > 0)")
        params += [process, process]

    query = f"SELECT {', '.join(FIELDS)}, {PROCESS_NAME} FROM public.decision_log"
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY created_at"

    rows = db.execute(query, params or None) or []
    records = [dict(zip((*FIELDS, "process_name"), row)) for row in rows]
    # A supplier invoice that does not match is no proposal of the agent (labels.py)
    return [r for r in records if INVOICE_MISMATCH not in (r.get("rule_hits") or [])]


# ------------------------------------------------------------------ context

# Reports from outside the chat are saved as messages of the agent
# (services/warehouse_service.py, Mail/invoice_service.py: announcement)
EVENT_TEXTS = ("📥", "📤", "Die Rechnung ")
APPROVALS = ("approve", "approved", "ja", "ok", "freigeben", "freigegeben")
MAX_REPORTS = 4


def fetch_messages(records: list[dict[str, Any]]) -> dict[str, list[tuple]]:
    """The chats of these processes: {process_id: [(created_at, role, content), ...]}."""

    from config.db_connection import db

    ids = sorted({str(r["process_id"]) for r in records if r.get("process_id")})
    chats: dict[str, list[tuple]] = {}
    for process_id, *message in db.execute(
        "SELECT process_id, created_at, role, content FROM public.chat_messages "
        "WHERE process_id::text = ANY(%s) ORDER BY created_at", (ids,)
    ) or []:
        chats.setdefault(str(process_id), []).append(tuple(message))
    return chats


def _utc(value: Any) -> datetime:
    """chat_messages has timestamps without a zone (UTC), the decision log with one."""
    value = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def reports_since_request(record: dict[str, Any], messages: Iterable[tuple]) -> list[str]:
    """
    What the employee, the warehouse and the supplier reported between the
    request of this run and the decision ("the production is finished, only
    380"). The request alone would make the right quantity look wrong.
    """

    texts = [
        " ".join(text.split()) for created_at, role, text in messages
        if text and _utc(created_at) <= _utc(record["created_at"])
        and (role == "user" or text.startswith(EVENT_TEXTS))
    ]
    request = " ".join((record.get("instruction") or "").split())
    if request in texts:
        texts = texts[len(texts) - texts[::-1].index(request):]      # after its last occurrence
    return [t for t in texts if t.lower().rstrip(".!") not in APPROVALS][-MAX_REPORTS:]


def document_of(action: dict[str, Any] | None) -> tuple[str, str] | None:
    """(DocType, name) if the step works on an existing document (submit, cancel, change)."""

    args = (action or {}).get("args") or {}
    if args.get("doctype") and isinstance(args.get("name"), str) and args["name"]:
        return args["doctype"], args["name"]
    for key, doctype in (("purchase_order", "Purchase Order"), ("sales_order", "Sales Order")):
        if isinstance(args.get(key), str) and args[key]:
            return doctype, args[key]
    return None


class Erp:
    """Documents from ERPNext for the display (read only, each one once)."""

    def __init__(self, get_doc: Callable[[str, str], dict | None] | None = None, url: str | None = None):
        if get_doc is None:
            from Agent.tools.erpnext_client import get_doc
        self._get_doc, self._docs = get_doc, {}
        self.url = (url or os.getenv("ERPNEXT_URL") or "").rstrip("/")
        self.offline = False

    def _content(self, doctype: str, name: str) -> list[str]:
        if self.offline:
            return ["ERPNext ist nicht erreichbar (VPN an?)."]
        try:
            doc = self._get_doc(doctype, name)
        except Exception as exc:
            if str(exc).startswith("HTTP "):             # ERPNext answered, e.g. 403 no permission
                return [f"Beleg konnte nicht geladen werden ({str(exc)[:80]})."]
            self.offline = True                          # do not wait for every document
            return ["ERPNext ist nicht erreichbar (VPN an?)."]
        return document_lines(doctype, doc) if doc else ["Gibt es in ERPNext nicht (mehr)."]

    def lines(self, action: dict[str, Any] | None) -> list[str]:
        """Link and content of the document the step works on, else []."""

        found = document_of(action)
        if not found:
            return []
        if found not in self._docs:
            doctype, name = found
            link = f"{self.url}/app/{doctype.lower().replace(' ', '-')}/{name}" if self.url else f"{doctype} {name}"
            self._docs[found] = [f"Beleg:    {link}", *(f"  - {line}" for line in self._content(doctype, name))]
        return self._docs[found]


# ------------------------------------------------------------------ display

def _time(value) -> str:
    """Local time of this computer (the database returns UTC)."""
    if not isinstance(value, datetime):
        return str(value or "–")
    return (value.astimezone() if value.tzinfo else value).strftime("%Y-%m-%d %H:%M")


def _confidence(record: dict[str, Any]) -> str:
    conf, n = record.get("conf_consistency"), record.get("n_samples")
    if conf is None:
        return "–"
    votes = f" ({round(conf * n)}/{n})" if n else ""
    return f"{conf:.2f}{votes}"


def _action(action: dict[str, Any] | None) -> list[str]:
    if not isinstance(action, dict):
        return ["  –"]
    args = action.get("args") or {}
    names = document_names(args["data"] if isinstance(args.get("data"), dict) else args)
    return [f"  - {line}" for line in action_lines(action, names=names, max_items=None)] or ["  –"]


def _process(record: dict[str, Any]) -> str:
    """'T01 Einkauf: Wheat Flour'"""
    name = record.get("process_name") or str(record.get("process_id") or "–")
    scenario = record.get("scenario_id")
    return f"{name} ({scenario})" if scenario and not name.startswith(scenario) else name


def case_text(
    record: dict[str, Any],
    position: int | None = None,
    total: int | None = None,
    reports: Iterable[str] = (),
    document: Iterable[str] = (),
) -> str:
    """
    Everything needed to judge one decision, as text. Not how sure the agent
    was (also not the reason of the gate, it names the confidence): see
    reveal_text.
    """

    decision = record.get("decision")
    head = [
        f"[{position}/{total}]" if position else "",
        _time(record.get("created_at")),
        record.get("autonomy_level") or "?",
        f"Risiko: {record.get('risk') or '?'}",
        DECISIONS.get(decision, decision or "?"),
    ]

    lines = ["=" * 72, "  ".join(p for p in head if p), "-" * 72]
    lines.append(f"Prozess:  {_process(record)}")
    lines.append(f"Anfrage:  {record.get('instruction') or '–'}")
    lines += [("Danach:   " if i == 0 else " " * 10) + text for i, text in enumerate(reports)]
    lines.append(f"Schritt:  {record.get('step_description') or '–'}")
    if record.get("rule_hits"):
        lines.append("Regeln:   " + ", ".join(str(hit).replace("_", " ") for hit in record["rule_hits"]))

    if winner_key(record) == INVALID:
        lines.append("Hinweis:  Die meisten Samples waren ungültig.")

    if decision == "blocked":
        lines.append("Hinweis:  Falsch = der Vorschlag verstößt wirklich gegen die Regel.")

    if decision == "needs_human":
        lines.append("Agent:    hat nach fehlenden Angaben gefragt. Richtig = die Rückfrage war berechtigt.")
        lines.append("Unvollständiger Vorschlag:")
    else:
        lines.append("Vorschlag des Agenten (Mehrheit):")
    lines += _action(record.get("chosen_action"))
    lines += document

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


def _field(path: str, fields: dict[str, Any]) -> str:
    """'data.items[0].qty' -> 'Qty (RM-001)'"""

    label = _label(path.split(".")[-1])
    row = re.match(r"(.*items\[(\d+)\])\.", path)
    if not row:
        return label
    item = fields.get(f"{row[1]}.item_code")
    return f"{label} ({str(item).upper() if item else f'Position {int(row[2]) + 1}'})"


def other_proposals(record: dict[str, Any], max_fields: int = 4) -> list[str]:
    """What the other samples proposed: '1× Qty (RM-001): 625 statt 25'."""

    from services.dashboard_service import _variants          # the same comparison as in the dashboard

    variants = _variants(record.get("distribution"), record.get("autonomy_level"), record.get("n_samples"))
    chosen = next((v for v in variants if v["chosen"]), None)
    lines = []

    for v in variants:
        if v is chosen:
            continue
        if v["kind"] != "action":
            text = "eine Angabe fehlt" if v["kind"] == "missing" else "kein gültiger Vorschlag"
        else:
            parts = []
            for path in v["diff"]:
                own, other = v["fields"].get(path), chosen["fields"].get(path)
                parts.append(f"{_field(path, {**chosen['fields'], **v['fields']})}: "
                             f"{'–' if own is None else _num(own)}"
                             + (f" statt {'–' if other is None else _num(other)}" if chosen["kind"] == "action" else ""))
            text = ", ".join(parts[:max_fields]) + (f" (+{len(parts) - max_fields})" if len(parts) > max_fields else "")
        models = [m for m in v["models"] or {} if m != "unknown"]
        lines.append(f"{v['count']}× {text}" + (f" [{', '.join(models)}]" if models else ""))
    return lines


def reveal_text(record: dict[str, Any]) -> str:
    """Shown after the label: how sure the agent was and what else was proposed."""

    verbal = record.get("conf_verbal")
    lines = [f"  → Konfidenz war {_confidence(record)}"
             + (f", Selbsteinschätzung {verbal:.2f}" if verbal is not None else "")
             + f". {record.get('reason') or ''}".rstrip()]
    others = other_proposals(record)
    if others:
        lines.append("  → Andere Vorschläge (Mengen und Preise je Lagereinheit):")
        lines += [f"     {line}" for line in others]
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
    messages: dict[str, list[tuple]] | None = None,
    erp: Erp | None = None,
) -> Counter:
    """
    Ask for a label per record and write it immediately. messages and erp:
    chats and ERPNext documents for the display (fetch_messages, Erp).
    """

    update = update or decision_log.update
    counts = Counter()

    for position, record in enumerate(records, start=1):
        out("")
        out(case_text(
            record, position, len(records),
            reports=reports_since_request(record, (messages or {}).get(str(record.get("process_id")), [])),
            document=erp.lines(record.get("chosen_action")) if erp else (),
        ))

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
        out(reveal_text(record))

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


def run_all_correct(
    records: list[dict[str, Any]],
    ask: Callable[[str], str] = input,
    update: Callable[[str, dict], None] | None = None,
    out: Callable[[str], None] = print,
) -> Counter:
    """
    Label all actions the agent executed on its own as right, after one
    confirmation. Everything else (blocked, not answered) stays open.
    """

    update = update or decision_log.update
    executed = [r for r in records if r.get("decision") == "auto" and r.get("correct") is None]
    counts = Counter()

    if not executed:
        out("Keine offenen Entscheidungen, die der Agent allein ausgeführt hat.")
        return counts

    process = None
    for record in executed:
        if _process(record) != process:
            process = _process(record)
            out(f"\n{process}, {record.get('autonomy_level') or '?'}")
        out(f"  {_time(record.get('created_at'))}  {summarize_action(record.get('chosen_action'))}")

    left = Counter(r.get("decision") or "?" for r in records if r not in executed)
    out(f"\n{len(executed)} Entscheidungen."
        + (f" Bleiben offen: {_summary(left)}." if left else ""))

    try:
        answer = parse_answer(ask(PROMPT_ALL))
    except EOFError:
        answer = None
    if answer is not True:
        return counts

    for record in executed:
        update(str(record["id"]), {"correct": True})
        counts["richtig"] += 1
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
    parser.add_argument("--process", help="nur dieser Prozess: ID oder Teil des Namens")
    parser.add_argument("--all-correct", action="store_true",
                        help="alles, was der Agent in einem geprüften Lauf allein ausgeführt hat, "
                             "auf einmal als richtig labeln (mit --process oder --scenario)")
    args = parser.parse_args(argv)

    if args.all_correct and (args.auto or args.relabel):
        parser.error("--all-correct geht nicht zusammen mit --auto oder --relabel.")
    if args.all_correct and not (args.process or args.scenario):
        parser.error("--all-correct braucht --process oder --scenario (ein Testlauf).")

    records = fetch_records(args.level, args.scenario, args.since, args.risk,
                            relabel=args.relabel, only_reviewed=args.auto, mode=args.mode,
                            process=args.process)

    if args.all_correct and args.scenario:
        # --scenario is a prefix everywhere else: here only exactly this test case
        records = [r for r in records if r.get("scenario_id") == args.scenario]

    if not records:
        print("Keine passenden Entscheidungen.")
        return 0

    if args.all_correct:
        levels = sorted({r.get("autonomy_level") or "?" for r in records})
        if len(levels) > 1:
            parser.error(f"Läufe auf mehreren Stufen ({', '.join(levels)}): bitte --level angeben.")
        print("Ergebnis: " + _summary(run_all_correct(records)))
        return 0

    if args.auto:
        print(f"{len(records)} Entscheidungen mit Reaktion des Menschen.")
        print("Ergebnis: " + _summary(run_auto(records)))
        return 0

    print(f"{len(records)} Entscheidungen zu labeln. Leere Eingabe = skip.")
    print("Ergebnis: " + _summary(run_interactive(records, messages=fetch_messages(records), erp=Erp())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
