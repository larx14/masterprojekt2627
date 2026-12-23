"""
Labels for the calibration curve.

A label answers one question: was the agent's majority decision
(chosen_action = representative of the winning cluster) right?
How sure the agent was is logged separately (conf_consistency,
conf_verbal). The calibration curve compares both.

Sources of labels:
- the human reaction to an escalation (human_review_node, automatic)
- manual labelling of all other records (Governance/label_tool.py)

Rules (correct = True / False / None = no label):
- no valid answer after MAX_ATTEMPTS (automatic reject)  -> None
- winning cluster INVALID (most samples unusable)        -> False
- needs_human + provide_info or edit                     -> True  (asking was justified)
- needs_human + reject                                   -> False
- approve                                                -> True
- select                                                 -> True if the winning cluster was chosen
- edit                                                   -> True if the edited action equals the proposal
- revise (change: "50 Kg")                               -> False (the new proposal is a new record)
- reject                                                 -> False
- cancel (just stop, no judgement)                       -> None
- supplier invoice that does not match (invoice_mismatch) -> None (the human decides about the
  invoice as billed, not about a proposal of the agent)
- provide_info on an escalation (not needs_human)        -> False (proposal not taken over)
- auto (no human)                                        -> no label here, see label_tool
- auto, but judged when the draft was booked             -> the label of the booking
  (Governance/booking.py: judged_draft; the record then has a human_action)

The correction rate (Governance/report.py) uses was_corrected: did the
human have to change or reject the proposal? None = no judgement.
"""

from typing import Any, Iterable

from Governance.fingerprint import INVALID, fingerprint


# rule_hits entry of a proposal the gate shows again after a change by the
# employee. It belongs to the first proposal of the step and is not counted
# a second time in the correction rate.
EMPLOYEE_CHANGE = "employee_change"
INVOICE_MISMATCH = "invoice_mismatch"


def winner_key(governance: dict[str, Any] | None) -> str | None:
    """Fingerprint key of the winning cluster (from the gate result or log)."""

    g = governance or {}
    if g.get("winner_key"):
        return g["winner_key"]

    distribution = g.get("distribution") or []
    first = distribution[0] if distribution else None
    return first.get("key") if isinstance(first, dict) else None


def same_as_proposal(
    human_action: str | None,
    proposal: dict[str, Any] | None = None,
    executed: dict[str, Any] | None = None,
    *,
    selected_key: str | None = None,
    winning_key: str | None = None,
    reference: dict[str, Any] | None = None,
    ignore_fields: Iterable[str] = (),
) -> bool:
    """
    True if the human let the agent's proposal run unchanged:
    approve, select of the winning cluster, or an edit without
    a business change (same fingerprint as the proposal).
    """

    if human_action == "approve":
        return True

    if human_action == "select":
        # Compared by cluster key, not by the option number shown in the chat.
        return selected_key is not None and selected_key == winning_key

    if human_action == "edit":
        if not isinstance(proposal, dict) or not isinstance(executed, dict):
            return False
        ignore = list(ignore_fields)
        return fingerprint(executed, ignore, reference) == fingerprint(proposal, ignore, reference)

    return False


def is_judgement(
    human_action: str | None,
    no_answer: bool = False,
    rule_hits: Iterable[str] | None = None,
) -> bool:
    """Does this reaction say whether the agent's proposal was right?"""

    return (bool(human_action) and not no_answer and human_action != "cancel"
            and INVOICE_MISMATCH not in (rule_hits or ()))


def was_corrected(
    decision: str | None,
    human_action: str | None,
    *,
    same: bool = False,
    no_answer: bool = False,
    rule_hits: Iterable[str] | None = None,
) -> bool | None:
    """
    decision_log.corrected: the human changed or rejected the proposal.
    None = no judgement; also for a question of the agent (needs_human),
    there is no proposal yet that could be corrected.
    """

    if decision == "needs_human" or not is_judgement(human_action, no_answer, rule_hits):
        return None
    return not same


def label_review(
    decision: str | None,
    human_action: str | None,
    *,
    winning_key: str | None = None,
    same: bool = False,
    no_answer: bool = False,
    rule_hits: Iterable[str] | None = None,
) -> bool | None:
    """Label of one escalated decision from the human reaction (see module doc)."""

    if not is_judgement(human_action, no_answer, rule_hits):
        return None

    if winning_key == INVALID:
        return False

    if decision == "needs_human":
        if human_action in ("provide_info", "edit"):
            return True
        if human_action == "reject":
            return False
        return None

    if human_action in ("revise", "reject", "provide_info"):
        return False

    if human_action in ("approve", "select", "edit"):
        return same

    return None


def label_from_log(
    record: dict[str, Any],
    ignore_fields: Iterable[str] = (),
) -> bool | None:
    """
    Label for an existing decision_log record that has a human reaction.

    Best effort for old records: the log stores neither the option index
    nor the ERPNext draft (reference), so select/edit are compared by the
    fingerprints of final_action and chosen_action. Automatic rejects
    (no valid answer) cannot be told apart from real ones here.
    """

    human = record.get("human_action")
    if not human:
        return None

    same = human == "approve"
    if human in ("select", "edit"):
        chosen, final = record.get("chosen_action"), record.get("final_action")
        if isinstance(chosen, dict) and isinstance(final, dict):
            ignore = list(ignore_fields)
            same = fingerprint(final, ignore) == fingerprint(chosen, ignore)

    return label_review(
        record.get("decision"),
        human,
        winning_key=winner_key(record),
        same=same,
        rule_hits=record.get("rule_hits"),
    )
