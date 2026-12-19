"""
Waiting for business events (goods arrived, invoice arrived).

In a real company the Purchase-to-Pay process does not run in one go:
after the Purchase Order the bakery waits for the delivery, after the
goods receipt for the supplier's invoice. The playbook marks these
stages with "waits_for". Before the first write step of such a stage
the agent pauses (interrupt in Agent/nodes/event_wait_node.py) and asks
the employee in the chat. The employee answers e.g. "hab ich erhalten"
and the run continues exactly where it stopped.

The agent only waits if it has already written something in this run
(e.g. submitted the Purchase Order a moment ago). If the employee starts
a run with the goods receipt ("the flour has arrived, book it"), the
message itself is the confirmation and there is nothing to wait for.

Answers are read with simple word rules instead of an LLM (fast, free
and traceable), like services/review_answer.py.
"""

import re
from typing import Any

from Agent.playbooks import stage_for_step
from Agent.texts import doctype_name, join_words, localized, t



CONFIRM_WORDS = frozenset({
    # English
    "received", "receive", "arrived", "arrive", "delivered", "here", "got",
    "yes", "yep", "ok", "okay", "done", "came", "continue", "go",
    "agreed", "confirmed", "finished", "paid", "shipped", "release",
    # German
    "erhalten", "bekommen", "angekommen", "geliefert", "eingetroffen",
    "da", "ja", "jo", "passt", "weiter", "liegt", "vor", "eingegangen",
    "gekommen", "freigeben", "freigabe", "freigegeben",
    "zugesagt", "zusage", "bestätigt", "ausgeliefert", "raus", "fertig", "bezahlt", "gezahlt",
})

CANCEL_WORDS = frozenset({
    "cancel", "abort", "stop", "abbrechen", "abbruch", "stopp",
    "storno", "stornieren", "beenden",
})

# "not yet", "noch nicht", "nein": keep waiting
NOT_YET_WORDS = frozenset({"not", "nicht", "no", "nein", "nope", "kein", "keine"})

# Phrases with a negation word that mean the opposite
APPROVING_PHRASES = ("no problem", "kein problem", "keine sorge")


def _words(text: str) -> list[str]:
    lowered = (text or "").lower()
    for phrase in APPROVING_PHRASES:
        lowered = lowered.replace(phrase, " ")
    return re.findall(r"[\wäöüß]+", lowered)


def _reply_texts(stage: dict[str, Any] | None) -> set[str]:
    """The message(s) the confirm button of a stage sends, in every language."""
    reply = ((stage or {}).get("waits_for") or {}).get("reply")
    values = reply.values() if isinstance(reply, dict) else [reply]
    return {" ".join(_words(str(v))) for v in values if v}


def parse_wait_answer(answer: Any, stage: dict[str, Any] | None = None) -> str:
    """
    "confirmed" | "not_yet" | "cancel" | "unclear"

    The answer is the chat text (or {"text": ...} from the AgentService).
    The text of the stage's button (waits_for.reply) is always a confirmation.
    Order: button text > cancel > negation (not yet) > confirmation > unclear.
    """

    # Event from another source (e.g. the invoice e-mail, Mail/): always a confirmation
    if isinstance(answer, dict) and answer.get("event_data"):
        return "confirmed"

    text = answer.get("text", "") if isinstance(answer, dict) else str(answer or "")
    if " ".join(_words(text)) in _reply_texts(stage):
        return "confirmed"
    words = set(_words(text))

    if words & CANCEL_WORDS:
        return "cancel"
    if words & NOT_YET_WORDS:
        return "not_yet"
    if words & CONFIRM_WORDS:
        return "confirmed"
    return "unclear"


def answer_text(answer: Any) -> str:
    return (answer.get("text", "") if isinstance(answer, dict) else str(answer or "")).strip()


# ------------------------------------------------------------ event sources
# Other sources than the chat can confirm a waiting point, e.g. the
# invoice e-mail (Mail/invoice_service.py registers itself here). Before
# the agent asks, the waiting point checks them: an invoice that arrived
# before the goods ("parked") lets the process continue at once.
# A source returns {"text", "source", "event_data"} or None.

EVENT_SOURCES: dict[str, Any] = {}


def register_event_source(event: str, source) -> None:
    EVENT_SOURCES[event] = source


def check_event_sources(state: dict[str, Any], stage: dict[str, Any]) -> dict[str, Any] | None:
    source = EVENT_SOURCES.get((stage.get("waits_for") or {}).get("event"))
    if source is None:
        return None
    try:
        return source(state, stage)
    except Exception as exc:              # a broken source must not stop the process
        print(f"event source {stage.get('id')}: {type(exc).__name__}: {exc}")
        return None


def _risk(state: dict[str, Any], tool: str | None) -> str | None:
    spec = next(
        (t for t in state.get("available_tools") or [] if isinstance(t, dict) and t.get("name") == tool),
        None,
    )
    return (spec or {}).get("risk")


def is_write_step(state: dict[str, Any], step: dict[str, Any] | None) -> bool:
    return bool(step) and _risk(state, step.get("tool")) not in (None, "read")


# Steps that create or book a document of a stage. Only these wait for the
# event of the stage and are announced as "created": changing, cancelling or
# deleting a document (erp_update*, erp_cancel, erp_delete) or sending an
# e-mail does not move the process to the next stage.
STAGE_TOOLS = frozenset({"erp_create", "erp_submit"})


def is_stage_step(state: dict[str, Any], step: dict[str, Any] | None) -> bool:
    return is_write_step(state, step) and step.get("tool") in STAGE_TOOLS


def wrote_in_this_run(state: dict[str, Any], playbook: dict[str, Any] | None = None,
                      stage: dict[str, Any] | None = None) -> bool:
    """True if a write step of this run was executed successfully.
    With a stage: only writes of OTHER stages count (creating the draft of a
    stage and then submitting it is one stage, started by the employee)."""

    results = state.get("step_results") or {}
    for step in state.get("plan") or []:
        if (results.get(step.get("id")) or {}).get("status") != "completed" or not is_write_step(state, step):
            continue
        if stage is not None and (stage_for_step(playbook, step) or {}).get("id") == stage.get("id"):
            continue
        return True
    return False


def stage_to_wait_for(
    state: dict[str, Any],
    step: dict[str, Any] | None,
    playbook: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """
    The playbook stage the agent has to wait for before this step, or None.

    Waits if all hold:
    - the step creates or books a document (erp_create, erp_submit; lookups,
      changes, cancelling and deleting never wait),
    - it belongs to a stage with waits_for (goods receipt, invoice),
    - the event of this stage was not confirmed in this run yet,
    - something of an EARLIER stage was already written in this run
      (otherwise the employee started this stage himself, e.g. "the money
      has arrived" or a payment from the order portal, see module docstring).

    Exception: a stage only the warehouse may confirm (waits_for.manual false,
    goods receipt / goods issue) ALWAYS waits, also if the run starts with it
    ("continue with the delivery" in the chat must not book the Delivery Note
    without the warehouse). Only a run started by the warehouse report itself
    (trigger context channel warehouse_portal, event type = this event) is
    the confirmation and goes on.
    """

    if not is_stage_step(state, step):
        return None

    stage = stage_for_step(playbook, step)
    if not stage or not isinstance(stage.get("waits_for"), dict):
        return None

    if stage["id"] in (state.get("waited_stages") or []):
        return None

    if not wrote_in_this_run(state, playbook, stage):
        if not warehouse_only(stage) or started_by_warehouse(state, stage):
            return None

    return stage


def warehouse_only(stage: dict[str, Any]) -> bool:
    """Only the warehouse page may confirm this stage (manual: false)."""
    return (stage.get("waits_for") or {}).get("manual", True) is False


def started_by_warehouse(state: dict[str, Any], stage: dict[str, Any]) -> bool:
    """This run was started by the warehouse report of exactly this event
    (services/warehouse_service.py, process not waiting at that moment)."""
    trigger = state.get("trigger_context") or {}
    event = (stage.get("waits_for") or {}).get("event")
    return trigger.get("channel") == "warehouse_portal" and bool(event) and trigger.get("event_type") == event


def new_documents(state: dict[str, Any]) -> list[dict[str, str]]:
    """
    Documents written in this run that the employee has not been told
    about yet (not in announced_documents), in plan order, one per DocType.
    """

    announced = set(state.get("announced_documents") or [])
    results = state.get("step_results") or {}
    found: dict[str, str] = {}
    for step in state.get("plan") or []:
        record = results.get(step.get("id")) or {}
        result = record.get("result")
        if (record.get("status") == "completed" and is_stage_step(state, step)
                and isinstance(result, dict) and result.get("doctype") and result.get("name")
                and result["name"] not in announced):
            found[result["doctype"]] = result["name"]
    return [{"doctype": d, "name": n} for d, n in found.items()]


def wait_payload(state: dict[str, Any], stage: dict[str, Any], note: str | None = None) -> dict[str, Any]:
    """What the interrupt sends to the chat (formatted by format_wait)."""

    waits_for = stage.get("waits_for") or {}
    return {
        "type": "wait",
        "process_id": state.get("process_id"),
        "stage": stage["id"],
        "document": stage.get("document"),
        "event": waits_for.get("event"),
        "say": localized(waits_for.get("say") or waits_for.get("ask")),
        "created": new_documents(state),
        "note": note,
        "button": localized(waits_for.get("button")),
        "reply": localized(waits_for.get("reply")),
        # "email": continues by itself when the invoice e-mail arrives,
        # "warehouse": when the warehouse page releases the goods movement
        "auto": waits_for.get("source"),
        "manual": waits_for.get("manual", True) is not False,
    }


def format_wait(payload: dict[str, Any]) -> str:
    """
    Short chat message while the agent waits, e.g.
    "Ich habe die Materialanforderung MAT-MR-2026-00131 und die Bestellung
    PUR-ORD-2026-00117 angelegt. Sag mir Bescheid, wenn die Ware eingetroffen ist."
    Plain text (the frontend shows text, the phone function reads it aloud).
    """

    parts = []
    if payload.get("note"):
        parts.append(payload["note"])
    else:
        docs = [f"{_article(d['doctype'])}{doctype_name(d['doctype'])} {d['name']}"
                for d in payload.get("created") or []]
        if docs:
            parts.append(t("created_one", docs=join_words(docs)))
    if payload.get("say"):
        parts.append(payload["say"])
    return " ".join(parts)


# German articles for "Ich habe die Bestellung ... angelegt"
_ARTICLES_DE = {"Purchase Receipt": "den ", "Payment Entry": "die ", "Supplier": "den ", "Item": "den "}


def _article(doctype: str) -> str:
    from Agent.texts import LANG
    if LANG != "de":
        return "the "
    return _ARTICLES_DE.get(doctype, "die ")


def note_for(kind: str) -> str:
    """Text when the answer did not confirm the event."""
    if kind == "warehouse_only":
        return t("warehouse_only")
    return t("keep_waiting") if kind == "not_yet" else t("not_understood")


def manual_allowed(stage: dict[str, Any] | None) -> bool:
    """waits_for.manual: false -> the chat cannot confirm this waiting point,
    only its source can (e.g. the warehouse page); the chat can still cancel."""
    return (((stage or {}).get("waits_for") or {}).get("manual", True)) is not False


def chat_confirm_refused(answer: Any, kind: str, stage: dict[str, Any] | None) -> bool:
    """A confirmation typed or clicked in the chat at a waiting point that only
    its source (warehouse) may confirm."""
    source = answer.get("source", "chat") if isinstance(answer, dict) else "chat"
    return kind == "confirmed" and source == "chat" and not manual_allowed(stage)


def quick_replies(payload: dict[str, Any] | None) -> dict[str, Any] | None:
    """
    What the chat page shows as buttons while the agent waits, or None.
    A button only sends its "message" as a normal chat message, so the
    answer is read like a typed one (parse_wait_answer).
    """

    if not payload:
        return None
    if payload.get("type") != "wait":
        # Approval or missing information (human_review): no buttons here
        # (the approval card has its own), only the state for the process list.
        return {"kind": "approval", "actions": []}

    confirm = {
        "label": payload.get("button") or "OK",
        "message": payload.get("reply") or "received",
        "kind": "confirm",
    }
    cancel = {"label": t("cancel_button"), "message": t("cancel_reply"), "kind": "cancel"}
    # Only the warehouse may confirm: no "goods arrived" button in the chat
    actions = [confirm, cancel] if payload.get("manual", True) else [cancel]
    return {
        "kind": "event",
        "stage": payload.get("stage"),
        "event": payload.get("event"),
        "document": payload.get("document"),
        "auto": payload.get("auto"),           # e.g. "email": the page shows an info card
        "info": payload.get("say"),
        "actions": actions,
    }
