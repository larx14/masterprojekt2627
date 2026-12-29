"""
Technical log of a process (chat) for the "technical log" view of the
chat page: GET /processes/{process_id}/log

Two sources:
- the decision history of the agent (state["history"] in the LangGraph
  checkpointer): runs, plans, conditions, gate decisions, executions,
  waiting points, results. Append-only over all runs of the chat.
- public.decision_log (Governance/decision_log.py): one row per gate
  decision, completed later by the human's answer and the label.

Gate events in the history carry the log_id of their decision_log row,
so the line of a gate decision also shows what the human did later.

Result:
    {"process_id": ..., "waiting": bool,
     "lines": [{"time": "18:06:12", "kind": "gate", "run": 2, "text": "..."}],
     "decisions": [rows of public.decision_log]}
Read-only, changes nothing.
"""

import json
import uuid
from datetime import datetime
from typing import Any

from config import clock
from config.business_time import select_list
from config.db_connection import db


DECISION_COLUMNS = (
    "id", "created_at", "step_id", "tool", "risk", "autonomy_level", "n_samples",
    "conf_consistency", "conf_verbal", "threshold", "rule_hits", "decision", "reason",
    "human_action", "corrected", "correct",
)


def _moment(event: dict[str, Any]) -> datetime | None:
    """Business time of an event (simulated clock), else its real timestamp."""
    for key in ("business_at", "timestamp"):
        value = event.get(key)
        if not value:
            continue
        try:
            return clock.local(value if isinstance(value, datetime) else datetime.fromisoformat(str(value)))
        except (TypeError, ValueError):
            continue
    return None


def _short(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + " …"


def _conf(value: Any) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "-"


def load_decisions(process_id: str) -> list[dict[str, Any]]:
    rows = db.execute(
        f"SELECT {select_list(DECISION_COLUMNS, 'decision_log')} FROM public.decision_log "
        "WHERE process_id = %s ORDER BY created_at",
        (process_id,),
    ) or []
    return [
        {column: (str(value) if column in ("id", "created_at") and value is not None else value)
         for column, value in zip(DECISION_COLUMNS, row)}
        for row in rows
    ]


def _step_text(steps: dict[str, dict], step_id: Any) -> str:
    step = steps.get(step_id) or {}
    description = step.get("speech") or step.get("description")
    return f"{step_id} ({_short(description, 70)})" if description else str(step_id or "-")


_ROLES = {"admin": "Admin", "employee": "Mitarbeiter"}      # services/user_service.py


def format_event(event: dict[str, Any], steps: dict[str, dict], decisions: dict[str, dict]) -> tuple[str, str] | None:
    """(kind, text) for one history event, or None (not shown)."""

    name = event.get("event")
    sid = event.get("step_id")

    if name == "run_started":
        writer = f"von {event['writer']} ({_ROLES.get(event.get('writer_role'), '-')}) · " if event.get("writer") else ""
        return "run", (f"Neuer Lauf · {writer}Autonomie {event.get('autonomy_level') or '-'} · "
                       f"Playbook {event.get('playbook_id') or 'keins'} · Auswahl: {event.get('playbook_selection') or '-'}")

    if name in ("investigation", "investigation_failed"):
        calls = event.get("steps") or []
        tools = ", ".join(f"{c.get('tool')}{'' if c.get('ok') else ' ✗'}" for c in calls) or "keine Abfragen"
        situation = event.get("situation") or {}
        text = f"Lage geprüft ({len(calls)} Abfragen: {tools})"
        if situation.get("summary"):
            text += f" – {_short(situation['summary'], 200)}"
        if situation.get("is_exception"):
            text += " · Ausnahme"
        if name == "investigation_failed":
            return "error", text + f" · abgebrochen: {_short(event.get('reason'))}"
        return "plan", text

    if name == "plan_created":
        steps_count = len(event.get("forwarded_steps") or [])
        text = f"Plan: {steps_count} Schritte – {_short(event.get('goal'), 120)}"
        if event.get("playbook_fit") == "deviation":
            text += f" · ABWEICHUNG vom Playbook: {_short(event.get('deviation_reason'), 160)}"
        if event.get("missing_info"):
            text += f" · fehlt: {_short(event['missing_info'])}"
        if event.get("abort_reason"):
            text += f" · Abbruch: {_short(event['abort_reason'])}"
        return "plan", text

    if name == "plan_failed":
        return "error", f"Planung fehlgeschlagen: {_short(event.get('reason'))}"

    if name == "plan_validated":
        if event.get("valid"):
            return "plan", f"Plan geprüft: ok ({event.get('step_count')} Schritte)"
        return "error", f"Plan ungültig: {_short(event.get('errors'))}"

    if name == "condition_evaluated":
        if event.get("result") == "true":
            return None                                     # the normal case, only noise
        return "step", f"{_step_text(steps, sid)}: Bedingung {event.get('result')} – {_short(event.get('reason'))}"

    if name == "step_skipped":
        return "step", f"{_step_text(steps, sid)}: übersprungen – {_short(event.get('reason'))}"

    if name == "candidates_prepared":
        n, total = event.get("n"), event.get("total_candidates")
        if isinstance(n, int) and isinstance(total, int) and total > n:
            # Re-sampling: the valid count is about the new variants only
            text = (f"{_step_text(steps, sid)}: {n} weitere Varianten vorbereitet "
                    f"(insgesamt {total}), {event.get('valid_candidates')} davon gültig")
        else:
            text = (f"{_step_text(steps, sid)}: {total} Varianten vorbereitet, "
                    f"{event.get('valid_candidates')} gültig")
        if event.get("models") and len(set(event["models"])) > 1:
            text += f" · Modelle: {', '.join(event['models'])}"
        errors = event.get("errors_by_model") or {}
        if errors:
            text += " · Fehler: " + "; ".join(f"{m}: {_short(e, 120)}" for m, e in errors.items())
            return "error", text
        return "prep", text

    if name == "booking_prepared":
        return "prep", f"{_step_text(steps, sid)}: bucht den Entwurf {event.get('document')}, kein Modell gefragt"

    if name == "governance_more_samples":
        return "gate", (f"{_step_text(steps, sid)}: Gate – Varianten uneinig "
                        f"(Konfidenz {_conf(event.get('conf_consistency'))} bei {event.get('n')} Samples), "
                        f"weitere Samples")

    if name == "governance_decision":
        row = decisions.get(str(event.get("log_id"))) or {}
        # Booking a draft of this run: no samples, the reason names the confidence of the draft
        confidence = ("Konfidenz vom Entwurf" if event.get("n_samples") == 0 else
                      f"Konfidenz {_conf(event.get('conf_consistency'))} ({event.get('n_samples')} Samples)")
        text = f"{_step_text(steps, sid)}: Gate [{event.get('risk')}] → {event.get('decision')} · {confidence}"
        if event.get("threshold") is not None:
            text += f" · Schwelle {_conf(event.get('threshold'))}"
        if event.get("rule_hits"):
            text += f" · Regeln: {', '.join(map(str, event['rule_hits']))}"
        text += f" – {_short(event.get('reason'), 140)}"
        if row.get("human_action"):
            text += f" · Mensch: {row['human_action']}"
        if row.get("correct") is not None:
            text += f" · Label: {'richtig' if row['correct'] else 'falsch'}"
        action = event.get("chosen_action") or {}
        if action.get("args"):
            text += f" · Aktion: {action.get('tool')} {_short(action['args'], 220)}"
        if event.get("log_error"):
            text += f" · Log-Fehler: {_short(event['log_error'], 80)}"
        return "gate", text

    if name == "governance_error":
        return "error", f"{_step_text(steps, sid)}: Gate-Fehler – {_short(event.get('reason'))}"

    if name == "human_review":
        return "human", f"{_step_text(steps, sid)}: Antwort Mitarbeiter → {event.get('status')}"

    if name == "tool_executed":
        return "step", f"{_step_text(steps, sid)}: ausgeführt ({event.get('tool')})"

    if name == "tool_execution_failed":
        return "error", f"{_step_text(steps, sid)}: Fehler bei {event.get('tool')} – {_short(event.get('error'), 200)}"

    if name == "execution_blocked":
        return "error", f"Ausführung blockiert – {_short(event.get('reason'))}"

    if name == "verification_completed":
        if event.get("risk") == "read":
            return None
        return "step", f"{_step_text(steps, sid)}: in ERPNext geprüft – {_short(event.get('result'), 80)}"

    if name == "write_check_failed":
        return "error", f"{_step_text(steps, sid)}: Schreibprüfung fehlgeschlagen"

    if name == "plan_replanned":
        return "plan", (f"Plan angepasst (Versuch {event.get('attempt')}): {_short(event.get('reason'))} · "
                        f"neue Schritte {event.get('new_steps')}")

    if name == "replan_failed":
        return "error", f"Neuplanung fehlgeschlagen: {_short(event.get('reason'))}"

    if name == "wait_confirmed":
        return "wait", f"Gewartet auf {event.get('wait_for')} – Antwort: „{_short(event.get('answer'), 80)}“"

    if name == "wait_cancelled":
        return "wait", f"Beim Warten auf {event.get('wait_for')} abgebrochen – „{_short(event.get('answer'), 80)}“"

    if name == "process_finalized":
        reason = f" – {_short(event.get('reason'))}" if event.get("reason") else ""
        return "result", f"Ergebnis: {event.get('outcome')}{reason}"

    return "other", f"{name}: {_short({k: v for k, v in event.items() if k not in ('event', 'timestamp')})}"


class LogService:

    @staticmethod
    def get_log(process_id: str) -> dict[str, Any]:
        uuid.UUID(str(process_id))           # ValueError -> 400 in the route

        from Agent.graph import get_graph    # imported here: builds the graph only when needed

        snapshot = get_graph().get_state({"configurable": {"thread_id": process_id}})
        history = (snapshot.values or {}).get("history") or []

        try:
            decision_rows = load_decisions(process_id)
            decision_error = None
        except Exception as exc:
            decision_rows, decision_error = [], f"{type(exc).__name__}: {exc}"
        decisions = {row["id"]: row for row in decision_rows}

        # Step texts per run from plan_created. Steps added by the
        # replanner are only in the current plan (last run).
        current_plan = {s.get("id"): s for s in (snapshot.values or {}).get("plan") or []}
        runs_total = sum(1 for e in history if e.get("event") == "run_started")

        lines, steps, run, last_day = [], {}, 0, None
        for event in history:
            if event.get("event") == "run_started":
                run += 1
            if event.get("event") == "plan_created":
                steps = {s.get("id"): s for s in event.get("proposed_steps") or []}
                if run == runs_total:
                    steps = {**current_plan, **steps}
            formatted = format_event(event, steps, decisions)
            if formatted:
                kind, text = formatted
                # business time; the date only where the day changes
                moment = _moment(event)
                shown = ""
                if moment:
                    shown = moment.strftime("%H:%M:%S")
                    if moment.date() != last_day:
                        shown = moment.strftime("%d.%m. ") + shown
                        last_day = moment.date()
                lines.append({"time": shown, "kind": kind, "run": run, "text": text})

        waiting = bool(snapshot.next)
        if waiting:
            lines.append({"time": "", "kind": "wait", "run": run,
                          "text": f"Wartet gerade in: {', '.join(snapshot.next)}"})
        if decision_error:
            lines.append({"time": "", "kind": "error", "run": run,
                          "text": f"decision_log nicht lesbar: {_short(decision_error)}"})

        return {"process_id": process_id, "waiting": waiting,
                "lines": lines, "decisions": decision_rows}
