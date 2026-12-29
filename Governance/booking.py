"""
Booking a draft without asking a model (config.yaml sampling.submit_from_draft).

"Submit MAT-STE-2026-00080" leaves nothing to decide: all samples name the
same document, so their agreement is always 100 % and says nothing about its
content. The decision was made when the draft was created. So the Action
Preparer builds the action itself and the gate uses the confidence of the
draft (Agent/nodes/action_preparer_node.py, governance_gate_node.py).

Only for a draft of this run the step depends on (depends_on, there can be two
Work Orders). Everything else ("submit MAT-MR-2026-00012") is sampled as before.

If a human is asked, the approval shows the content of the draft. So the answer
also judges the draft (judged_draft): its record in the decision log has the
confidence, the one of the booking has none.
"""

from typing import Any


def _document(record: Any) -> tuple[str, str] | None:
    """(DocType, name) of a completed step."""

    if not isinstance(record, dict) or record.get("status") != "completed":
        return None
    result = record.get("result") or {}
    return (result["doctype"], result["name"]) if result.get("doctype") and result.get("name") else None


def _decisions(history: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """
    {step id: {"confidence", "votes", "approved", "log_id"}} of the current run: the last
    decision of the gate per step and whether a human approved it. The history
    holds the whole chat and the step ids repeat, so only after run_started.
    """

    events = history or []
    start = max((i for i, e in enumerate(events) if e.get("event") == "run_started"), default=-1)

    decisions: dict[str, dict[str, Any]] = {}
    for event in events[start + 1:]:
        step_id = event.get("step_id")
        if event.get("event") == "governance_decision":
            distribution, n = event.get("distribution") or [], event.get("n_samples")
            decisions[step_id] = {
                "confidence": event.get("conf_consistency"),
                "votes": f"{distribution[0]['count']}/{n}" if distribution and n else None,
                "approved": False,
                "log_id": event.get("log_id"),
            }
        elif event.get("event") == "human_review" and step_id in decisions:
            decisions[step_id]["approved"] = event.get("status") == "approved"
    return decisions


def draft_to_submit(state: dict[str, Any]) -> dict[str, Any] | None:
    """
    The draft the current erp_submit step books, or None if it is not clear:

        {"doctype", "name", "confidence": 0.6, "votes": "3/5", "approved": False, "log_id"}

    confidence: of the step that created the draft or changed it (erp_update),
    the lowest counts. What a human approved needs no confidence any more:
    approved is True if a human approved every one of these steps.
    log_id: the record an answer to the booking judges, None if a human already
    approved the draft or if it was changed (which step was wrong is not clear).
    """

    plan, index = state.get("plan") or [], state.get("current_step", 0)
    step = plan[index] if isinstance(index, int) and 0 <= index < len(plan) else {}
    if step.get("tool") != "erp_submit":
        return None

    # Document -> the steps of this run that wrote it
    created, written, closed = set(), {}, set()
    for step_id, record in (state.get("step_results") or {}).items():
        document, result = _document(record), (record or {}).get("result") or {}
        if document is None:
            continue
        if result.get("created"):
            created.add(document)
        if result.get("created") or result.get("updated"):
            written.setdefault(document, []).append(step_id)
        if result.get("submitted") or result.get("cancelled") or result.get("deleted"):
            closed.add(document)

    depends_on = set(step.get("depends_on") or [])
    drafts = [d for d in created - closed if depends_on & set(written[d])]
    if len(drafts) != 1:
        return None

    decisions = _decisions(state.get("history"))
    steps = [decisions.get(step_id) or {} for step_id in written[drafts[0]]]
    if any(s.get("confidence") is None for s in steps):
        return None

    doctype, name = drafts[0]
    lowest = min([s for s in steps if not s["approved"]] or steps, key=lambda s: s["confidence"])
    log_id = lowest["log_id"] if len(steps) == 1 and not lowest["approved"] else None
    return {"doctype": doctype, "name": name, **lowest, "log_id": log_id}


def judged_draft(governance: dict[str, Any], human_action: str, correct: bool | None) -> str | None:
    """
    log_id of the draft the answer to this booking judges, too, or None: no
    judgement (cancel), the content was not shown or it is no longer the one
    the agent created (changed in ERPNext).
    """
    if (correct is None or human_action not in ("approve", "select", "reject")
            or not governance.get("document") or not governance.get("rules_checked_at_creation")):
        return None
    return (governance.get("draft") or {}).get("log_id")


def draft_note(draft: dict[str, Any]) -> str:
    """For the reason in the decision log, whose confidence stays empty for a booking."""
    return f"Confidence {draft['confidence']:.2f} taken from draft {draft['name']}."
