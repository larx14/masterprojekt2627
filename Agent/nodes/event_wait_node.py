"""
LangGraph node: wait for a business event before a step.

Runs after the condition evaluator and before the action preparer.
Deterministic, no LLM call. The decision whether to wait is in
Agent/waiting.py (stage_to_wait_for).

If the step does not wait, the node only passes on (status "ready").
If it waits, the graph pauses with interrupt(). The checkpointer keeps
the state; the next chat message resumes the graph here
(services/agent_service.py) with {"text": <message>}:

    confirmed ("erhalten", "received", "ja")  -> continue with the step;
                                                 the text is kept in
                                                 facts.employee_notes
                                                 (e.g. "only 18 kg")
    not yet / not understood                  -> wait again
    cancel ("abbrechen", "stop")              -> end the run (Finalizer)

Events the agent checks itself (raw materials in stock, "checked" in
Agent/waiting.py): the event source decides before every step of the
stage. "Ist da" in the chat only makes the agent look again.

The same on every autonomy level: waiting is part of the process,
not a governance decision.
"""

from datetime import datetime, timezone
from typing import Any, Literal

from langgraph.types import interrupt

from Agent.playbooks import playbook_for_state
from Agent.waiting import (
    answer_text, chat_confirm_refused, check_event_sources, checked_by_agent, explain_missing,
    new_documents, note_for, parse_wait_answer, stage_to_wait_for, wait_payload,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _current(state: dict[str, Any]) -> dict[str, Any] | None:
    plan = state.get("plan") or []
    index = state.get("current_step", 0)
    return plan[index] if isinstance(index, int) and 0 <= index < len(plan) else None


def _from_chat(answer: Any) -> bool:
    return not isinstance(answer, dict) or answer.get("source", "chat") == "chat"


def event_wait(state: dict[str, Any]) -> dict:

    step = _current(state)
    stage = stage_to_wait_for(state, step, playbook_for_state(state))

    if stage is None:
        return {"status": "ready"}

    # Interrupt until the employee confirms or cancels. On resume LangGraph
    # runs this node again from the start and interrupt() returns the
    # earlier answers in order, so the loop continues where it stopped.
    # Did another source already deliver the event (e.g. the invoice e-mail
    # came before the goods)? Then there is nothing to wait for.
    answer = check_event_sources(state, stage)
    kind = parse_wait_answer(answer, stage) if answer else None
    checked = checked_by_agent(stage)

    if checked and kind == "confirmed" and stage["id"] in (state.get("waited_stages") or []):
        return {"status": "ready"}               # next step of the stage: still true

    # What is missing, for the chat (raw materials: also starts the purchase)
    details = explain_missing(state, stage) if kind is None else ""

    told = []                                   # documents named in the wait message
    note = state.get("wait_note") or None       # e.g. "invoice not booked, clarify it"
    while kind not in ("confirmed", "cancel"):
        told = [d["name"] for d in new_documents(state)]
        answer = interrupt(wait_payload(state, stage, note, details))
        kind = parse_wait_answer(answer, stage)
        if chat_confirm_refused(answer, kind, stage):
            kind = "warehouse_only"              # only the warehouse page may confirm
        note = note_for(kind)
        if checked and kind == "confirmed" and _from_chat(answer):
            kind, note = "not_yet", details      # looked again above: still missing

    waits_for = stage.get("waits_for") or {}
    event = waits_for.get("event")
    text = answer_text(answer)
    source = answer.get("source", "chat") if isinstance(answer, dict) else "chat"
    # Who continued the wait (docs/autonomy_integration.md), e.g. the warehouse page
    trigger = answer.get("trigger_context") if isinstance(answer, dict) else None

    if kind == "cancel":
        return {
            "wait_note": "",
            "status": "wait_cancelled",
            "abort_reason": (
                f"Stopped by the employee while waiting before the {stage.get('document')} "
                f"({event})."
            ),
            "history": [{
                "event": "wait_cancelled", "stage": stage["id"], "wait_for": event,
                "step_id": (step or {}).get("id"), "answer": text, "timestamp": _now(),
            }],
        }

    # The confirmation can carry values for the next documents
    # ("received, only 18 kg", "invoice number KF-INV-4300"). The Action
    # Preparer reads them as KNOWN FACTS (employee_notes win, rule 2a).
    # What the agent checked itself is no note of the employee.
    facts = dict(state.get("facts") or {})
    if not checked:
        notes = dict(facts.get("employee_notes") or {})
        notes[stage["id"]] = text
        facts["employee_notes"] = notes

        # Structured data of the event (e.g. the parsed invoice) for the Action
        # Preparer and the hard rules: facts["invoice"]
        if isinstance(answer, dict) and answer.get("event_data"):
            facts[waits_for.get("fact") or event] = answer["event_data"]

    update = {
        "wait_note": "",
        "status": "event_confirmed",
        "waited_stages": [*(state.get("waited_stages") or []), stage["id"]],
        # Told in the wait message, not repeated at the next wait
        "announced_documents": [*(state.get("announced_documents") or []), *told],
        "facts": facts,
        "history": [{
            "event": "wait_confirmed", "stage": stage["id"], "wait_for": event,
            "step_id": (step or {}).get("id"), "answer": text, "source": source,
            **({"trigger_context": trigger} if trigger else {}),
            "timestamp": _now(),
        }],
    }
    if trigger:
        update["trigger_context"] = trigger
    return update


def route_after_wait(state: dict[str, Any]) -> Literal["prepare", "stop"]:
    if state.get("status") in ("ready", "event_confirmed"):
        return "prepare"
    return "stop"
