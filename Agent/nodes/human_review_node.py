"""
LangGraph node: human review via interrupt().

The graph pauses here; the runner (see channels.py) sends the
payload to the escalation channel and resumes the graph with
Command(resume=answer). Requires a checkpointer.

Answer format:
    {"action": "approve"}
    {"action": "select", "index": 1}
    {"action": "edit",   "args": {...}}
    {"action": "revise", "change": "50 Kg"}     # step is prepared again with the change
    {"action": "reject", "comment": "..."}      # the proposal is wrong
    {"action": "cancel", "comment": "..."}      # just stop, no judgement of the proposal
    {"action": "provide_info", "info": {...}}   # adds facts, step is prepared again

revise and not edit is what the chat offers: the change runs through the
Action Preparer and the gate again (rules, units, required fields), and the
gate shows the new proposal on every level.

An invalid answer is not an error: the node asks again
(up to MAX_ATTEMPTS) and treats the step as rejected after that.

The human reaction is also the label for the calibration curve
(decision_log.correct, see Governance/labels.py).
"""

from datetime import datetime, timezone
from typing import Any, Literal

from langgraph.types import interrupt

from Governance import decision_log
from Governance.booking import judged_draft
from Governance.chat_format import NOT_CHANGEABLE, can_change, collect_names, collect_suggestions
from Governance.config import get_config
from Governance.fingerprint import INVALID, current_dependencies, find_reference
from Governance.labels import INVOICE_MISMATCH, label_review, same_as_proposal, was_corrected, winner_key
from Governance.rules import has_blocking_rule_hit


ANSWERS = ("approve", "select", "edit", "revise", "reject", "cancel", "provide_info")
MAX_ATTEMPTS = 3


def validate_answer(answer: Any, g: dict[str, Any]) -> str | None:
    """Return an error message, or None if the answer is usable."""

    if not isinstance(answer, dict) or answer.get("action") not in ANSWERS:
        return f"Unknown answer. Allowed: {', '.join(ANSWERS)}."

    kind = answer["action"]

    # Non-overridable business constraints cannot be
    # bypassed by human approval or modification.
    if (
        g.get("decision") == "blocked"
        or has_blocking_rule_hit(g.get("rule_hits") or [], g.get("autonomy_level"), get_config())
    ):
        if kind not in ("reject", "cancel"):
            return (
                "The action violates a non-overridable "
                "business policy and cannot be approved."
            )

    # Incomplete proposals must not be executed unchanged.
    if g.get("decision") == "needs_human" and kind in ("approve", "select", "revise"):
        return "Information is missing: use provide_info, edit, reject or cancel."

    if kind == "approve" and winner_key(g) == INVALID:
        return "There is no valid proposal to approve."

    if kind == "revise":
        if not can_change(g):
            return NOT_CHANGEABLE
        if not isinstance(answer.get("change"), str) or not answer["change"].strip():
            return "revise requires 'change' as text."

    if kind == "select":
        options = g.get("options", [])
        index = answer.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(options):
            return f"Invalid option index {index!r}."
        if not options[index].get("executable", True):
            return "The selected option is not an executable action."

    if kind == "edit" and not isinstance(answer.get("args"), dict):
        return "edit requires 'args' as an object."

    if kind == "provide_info" and not isinstance(answer.get("info"), dict):
        return "provide_info requires 'info' as an object."

    return None


def human_review(state: dict[str, Any]) -> dict:

    g = state.get("governance", {})
    proposal = g.get("proposal", {})

    # ERPNext draft of this document (if it was prepared with erp_map)
    reference = find_reference(
        state.get("step_results"), ((proposal or {}).get("args") or {}).get("doctype"),
        current_dependencies(state),
    )

    payload = {
        "type": g.get("decision"),           # escalate | needs_human
        "trigger": state.get("trigger"),
        "process_id": state.get("process_id"),
        "step_id": g.get("step_id"),
        "reason": g.get("reason"),
        "confidence": g.get("conf_consistency"),
        "risk": g.get("risk"),
        "autonomy_level": g.get("autonomy_level"),
        "rule_hits": g.get("rule_hits", []),
        "rule_details": g.get("rule_details", []),
        "step_description": g.get("step_description"),
        "proposal": proposal,
        "options": g.get("options", []),
        "missing_info": state.get("missing_info", []),
        # Names to the IDs found in this run, e.g. RM-001 -> Wheat Flour Type 550
        "names": collect_names(state.get("step_results")),
        # ERPNext draft of this document (if it was prepared with erp_map)
        "reference": reference,
        # Booking a draft of this run: its confidence and its content
        "draft": g.get("draft"),
        "document": g.get("document"),
    }

    # Bei fehlenden Angaben echte Datensätze aus den Suchschritten mitgeben,
    # damit die Rückfrage Beispiele zeigen kann (z. B. Artikel-IDs).
    if g.get("decision") == "needs_human":
        payload["suggestions"] = collect_suggestions(
            state.get("step_results"), payload["missing_info"]
        )

    answer, error, no_answer = None, None, False

    for _ in range(MAX_ATTEMPTS):
        answer = interrupt({**payload, "error": error} if error else payload)
        error = validate_answer(answer, g)
        if error is None:
            break
    else:
        # Not a judgement of the proposal: no label (see labels.py).
        no_answer = True
        answer = {"action": "reject", "comment": f"No valid answer: {error}"}

    kind = answer["action"]
    action, facts = None, None

    if kind == "approve":
        action = proposal
    elif kind == "select":
        action = g["options"][answer["index"]]["action"]
    elif kind == "edit":
        action = {**proposal, "args": answer["args"]}
    elif kind == "provide_info":
        facts = {**state.get("facts", {}), **answer["info"]}
    elif kind == "revise":
        # Kept for the later steps too: the message of the employee still
        # names the old value ("order 25 kg"), the change is newer.
        known = state.get("facts") or {}
        facts = {**known, "employee_changes": [
            *(known.get("employee_changes") or []),
            {"step": g.get("step_description"), "change": answer["change"].strip()},
        ]}

    # Label for the calibration curve: was the agent's proposal right?
    # select is compared by cluster key (not by the number shown in the chat).
    winning = winner_key(g)
    same = same_as_proposal(
        kind,
        proposal,
        action,
        selected_key=g["options"][answer["index"]].get("key") if kind == "select" else None,
        winning_key=winning,
        reference=reference,
        ignore_fields=get_config().get("ignore_fields", []),
    )
    correct = label_review(g.get("decision"), kind, winning_key=winning,
                           same=same, no_answer=no_answer, rule_hits=g.get("rule_hits"))

    # corrected: the human changed or rejected the proposal (option 1 = the
    # proposal, so selecting it is no correction). None = no judgement.
    corrected = was_corrected(g.get("decision"), kind, same=same,
                              no_answer=no_answer, rule_hits=g.get("rule_hits"))

    # The review must not fail because of the log, but the error stays visible.
    log_update_error = None
    if g.get("log_id"):
        try:
            decision_log.update(g["log_id"], decision_log.to_json({
                "human_action": kind,
                "corrected": corrected,
                "correct": correct,
                "final_action": action,
            }))
            # Booking a draft: the human saw its content, the answer also judges the draft
            draft_log_id = judged_draft(g, kind, correct)
            if draft_log_id:
                decision_log.update(draft_log_id, {
                    "human_action": "approve" if correct else "reject",
                    "corrected": not correct,
                    "correct": correct,
                })
        except Exception as exc:
            log_update_error = f"{type(exc).__name__}: {exc}"

    # Rejected supplier invoice (three-way match): not the end of the
    # process. Nothing is booked, the employee clarifies it with the
    # supplier and the agent waits for a corrected invoice.
    disputed = (action is None and facts is None
                and INVOICE_MISMATCH in (g.get("rule_hits") or []))

    if action is not None:
        status = "approved"
    elif kind == "revise":
        status = "change_requested"
    elif facts is not None:
        status = "info_provided"
    elif disputed:
        status = "invoice_disputed"
    elif kind == "cancel":
        status = "review_cancelled"
    else:
        status = "rejected"

    update = {
        "prepared_action": action or {},
        "governance": {**g, "human_action": kind, "corrected": corrected,
                       "correct": correct,
                       "human_comment": answer.get("comment"),
                       "final_action": action,
                       # The employee's answer to missing information (e.g.
                       # {"item_code": "RM-001"}); the Action Preparer applies
                       # it to this step (Agent/employee_choices.py)
                       "provided_info": answer.get("info") if kind == "provide_info" else None,
                       # What the employee wants changed; the Action Preparer
                       # prepares this step again with it (change_for_step)
                       "change_request": answer["change"].strip() if kind == "revise" else None,
                       "log_update_error": log_update_error},
        "status": status,
        "history": [{
            "event": "human_review",
            "step_id": g.get("step_id"),
            "answer": kind,
            "correct": correct,
            "log_update_error": log_update_error,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }],
    }

    if facts is not None:
        update.update({"facts": facts, "candidates": [], "missing_info": []})

    if disputed:
        update.update(_dispute(state))

    return update


def _dispute(state: dict[str, Any]) -> dict[str, Any]:
    """Back to the waiting point of the invoice, without the rejected invoice."""

    from Agent.playbooks import playbook_for_state, stage_for_step
    from Agent.texts import t

    facts = dict(state.get("facts") or {})
    invoice = facts.pop("invoice", None) or {}
    plan, index = state.get("plan") or [], state.get("current_step", 0)
    stage = stage_for_step(playbook_for_state(state), plan[index] if 0 <= index < len(plan) else None)

    return {
        "facts": facts,
        "waited_stages": [s for s in state.get("waited_stages") or [] if not stage or s != stage["id"]],
        "wait_note": t("invoice_disputed", bill_no=invoice.get("bill_no") or ""),
        "candidates": [],
        "n_requested": 0,
        "prepared_action": {},
    }


def route_after_review(
    state: dict[str, Any]
) -> Literal["execute", "prepare", "wait", "stop"]:

    status = state.get("status")

    if status == "approved":
        return "execute"
    if status in ("info_provided", "change_requested"):
        return "prepare"
    if status == "invoice_disputed":
        return "wait"                  # back to the waiting point (corrected invoice)
    return "stop"
