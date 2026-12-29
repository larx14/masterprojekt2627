"""
Runs the LangGraph agent for one chat message and reports progress:
- status line (ActivityService) when a node starts
- chat message (notify) after every executed step
- a question in the chat when the graph pauses:
    human_review -> approval / missing information (Governance/chat_format.py)
    event_wait   -> waiting for goods or invoice (Agent/waiting.py)
- the next chat message resumes the paused run (Command(resume=...))

One chat = one process = one LangGraph thread (thread_id = process_id).
"""

import re
import uuid
from datetime import datetime, timezone

from langgraph.types import Command

from Agent.graph import get_graph, tool_registry
from Agent.playbooks import previous_playbook, select_for_run
from Agent.texts import t
from Agent.waiting import format_wait, quick_replies
from config.load_variables import CHAT_PROGRESS
from Governance.chat_format import format_escalation
from Governance.scenario import split_name
from config.db_connection import db
from services import material_supply  # noqa: F401  (registers the event "materials_available")
from services.activity_service import ActivityService
from services.process_service import ProcessService
from services.review_answer import parse_review_answer
from services.trigger_context import (
    TriggerContext,
    build_trigger_context,
)
from autonomy import wait_deadlines

# Status line (ActivityService) per node. Step nodes show the step's
# "speech" (a short sentence the Planner wrote in the chat language),
# the other nodes a fixed text (Agent/texts.py).
STEP_NODES = {
    "condition_evaluator", "skip_step", "action_preparer",
    "governance_gate", "executor", "evaluator",
}
NODE_TEXTS = {
    "investigator", "planner", "plan_validator", "replanner", "human_review",
    "event_wait", "finalizer", "responder",
}

# --------------------------------------------------
# RESET_FIELDS
# --------------------------------------------------
# A chat always uses the same thread in the checkpointer. A NEW run on
# this thread (a follow-up message) starts from the saved state. Without
# a reset, values of the last run would live on, e.g. step_results with
# "step1" (the executor would block: "already has an execution record"),
# an old current_step or the old answer.
# NOT reset (the process memory of the chat):
#   - history     appended per run (operator.add)
#   - facts       answers and notes of the employee
#   - documents   documents created in this chat (evaluator)
# chat_history, process_context, autonomy_level, scenario_id and playbook_id
# are set fresh for every run (_load_context, select_for_run).
RESET_FIELDS = {
    "situation": {},
    "playbook_fit": "",
    "deviation_reason": "",
    "goal": "",
    "proposed_steps": [],
    "plan": [],
    "current_step": 0,
    "missing_info": [],
    "abort_reason": "",
    "plan_valid": False,
    "validation_errors": [],
    "step_results": {},
    "condition_result": "",
    "condition_reason": "",
    "prepared_action": {},
    "status": "",
    "replan_count": 0,
    "replan_reason": "",
    "execution_error": "",
    "final_result": {},
    "response": "",
    "expected_state": {},
    "verification_result": {},
    "waited_stages": [],
    "announced_documents": [],
    "wait_note": "",
    "governance": {},
    "candidates": [],
    "n_requested": 0,
}

def _current_step(state: dict):
    plan = state.get("plan") or []
    index = state.get("current_step") or 0
    if 0 <= index < len(plan):
        return index, plan[index]
    return index, None


def _label(node: str | None, state: dict) -> str | None:
    """Status line text when a node starts, or None (no update)."""

    if node in NODE_TEXTS:
        return t(node)
    if node not in STEP_NODES:
        return None

    index, step = _current_step(state)
    if not step:
        return None
    speech = step.get("speech") or step.get("description") or ""
    return t("step", speech=speech.rstrip(". "), index=index + 1, total=len(state.get("plan") or []))


def _mail_message(tool: str | None, record: dict) -> str | None:
    """Chat text for a written draft (the whole e-mail) or a sent e-mail."""

    if record.get("status") != "completed" or tool not in ("mail_draft", "mail_send"):
        return None
    result = record.get("result") or {}

    if tool == "mail_send":
        return f"✉️ E-Mail #{result.get('name')} an {result.get('to')} wurde gesendet."

    try:
        from Mail import mail_store
        draft = mail_store.get_backend().get(result.get("name")) or {}
    except Exception:
        draft = {}
    if not draft:
        return f"✉️ Entwurf #{result.get('name')} angelegt."
    return (f"✉️ Entwurf #{draft['id']} an {draft.get('recipient')}\n"
            f"Betreff: {draft.get('subject')}\n\n"
            f"{draft.get('body')}\n\n"
            f"Zum Versenden: „Sende Entwurf {draft['id']}“ – vor dem Versand bekommst du die "
            f"Mail noch einmal zur Freigabe.")


def _executor_message(update: dict, state: dict) -> str | None:
    """Text für die Chatnachricht nach einem Executor-Lauf."""

    _, step = _current_step(state)
    if not step:
        return None

    record = (update.get("step_results") or {}).get(step.get("id"))
    if not record:
        return None  # z. B. execution_blocked: kein Ergebnis

    # E-mails are always shown in the chat (drafts to read, sent ones to know).
    mail_text = _mail_message(step.get("tool"), record)
    if mail_text:
        return mail_text

    # Only with CHAT_PROGRESS=on (default off: the status line shows the
    # progress, the chat keeps only questions and the answer).
    if CHAT_PROGRESS != "on":
        return None

    description = step.get("speech") or step.get("description") or step.get("tool")

    if record.get("status") == "completed":
        return f"✓ {description}"

    # Fehlertext kürzen: Bei ERPNext-Fehlern steckt im reason der komplette
    # HTTP-Body mit Traceback. Wir zeigen nur die eigentliche Meldung, z. B.
    # "ERPNext: Please enter Reqd by Date".
    reason = record.get("reason") or "unknown error"
    match = re.search(r'"exception":\s*"([^"]+)"', reason)
    if match:
        reason = "ERPNext: " + match.group(1).split(": ", 1)[-1]

    return f"✗ {description} (failed: {reason[:200]})"


def _final_text(state: dict) -> str:
    """Abschlussnachricht (Text des Responder-Nodes)."""

    if state.get("response"):
        return state["response"]

    final = state.get("final_result") or {}
    return final.get("message") or "The request has been processed."


# Wie viele Chatnachrichten der Planner als Verlauf sieht. Fortschritts-
# zeilen ("✓ ...", "✗ ...") zählen nicht mit: Sie stehen bei jedem Schritt
# im Chat und würden bei einem schrittweisen Prozess (erst Materialanforderung,
# dann Bestellung, dann Wareneingang ...) die eigentlichen Angaben wie
# Lieferant, Preis und Belegnummern aus dem Verlauf verdrängen.
MAX_HISTORY = 20
PROGRESS_PREFIXES = ("✓ ", "✗ ")


def _process_fields(process) -> dict:
    """
    State fields from the row of process_list:
    (id, name, description, status, created_at, autonomy_level, ...).

    "T01 Filiale Werden" is a test run (Governance/scenario.py): the number
    goes into the decision log, the LLM gets the name without it.
    """

    scenario_id, name = split_name(process[1] if process else None)

    return {
        "process_context": {
            "name": name,
            "description": process[2] if process else None,
        },
        "autonomy_level": (process[5] if process else None) or "L1",
        "scenario_id": scenario_id,
    }


def _load_context(process_id: str | None) -> dict:
    """Chatverlauf und Prozessdaten für den State laden."""

    if not process_id:
        return {}

    rows = db.execute(
        """
        SELECT role, content
        FROM public.chat_messages
        WHERE process_id = %s
        ORDER BY created_at DESC
        LIMIT %s
        """,
        (process_id, (MAX_HISTORY + 1) * 4),
    ) or []

    # Fortschrittszeilen weglassen, dann die neuesten MAX_HISTORY + 1 behalten
    rows = [r for r in rows if not (r[1] or "").startswith(PROGRESS_PREFIXES)][: MAX_HISTORY + 1]

    # Neueste zuerst -> umdrehen; die letzte ist die aktuelle Nachricht
    # (wurde vor dem Start schon gespeichert) und steckt bereits in "instruction".
    history = [{"role": r[0], "content": r[1]} for r in reversed(rows)][:-1]

    return {
        "chat_history": history,
        **_process_fields(ProcessService.get_process(process_id)),
    }


def _pending_interrupt(graph, config: dict):
    """
    The payload of the node this thread is waiting in, or None.

    human_review (approval, missing information) and event_wait (goods /
    invoice) pause with interrupt(payload). The checkpointer stores it:
    snapshot.next is not empty and one task has interrupts; its .value is
    the payload. An empty snapshot.next means the last run reached END
    (or there was no run yet): a new run can start.
    """

    snapshot = graph.get_state(config)

    # Kein offener Node -> Lauf abgeschlossen, neuer Lauf möglich
    if not snapshot.next:
        return None

    # Den Task suchen, der durch interrupt() angehalten wurde
    for task in snapshot.tasks or []:
        if task.interrupts:
            return task.interrupts[0].value

    return None


def _previous_playbook(graph, config: dict) -> str | None:
    """The playbook of the last run of this chat (a short answer keeps it)."""
    try:
        return previous_playbook((graph.get_state(config).values or {}).get("history"))
    except Exception:                    # only a hint for the selection
        return None


def _new_run_input(instruction: str, process_id: str | None, trigger_context: TriggerContext | None = None,
                   previous: str | None = None, writer: dict | None = None) -> dict:
    """Start state of a new run on the thread of this chat.
    previous: the playbook of the last run (_previous_playbook).
    writer: who wrote the message (services/user_service.py), {} if no person did."""

    writer = writer or {}

    state = {
        **RESET_FIELDS,
        "instruction": instruction,
        "process_id": process_id,
        "available_tools": tool_registry.get_specs(),
        "writer": writer,
        **_load_context(process_id),
    }
    context = (
        trigger_context
        or build_trigger_context("human")
    )

    state["trigger"] = context.source

    state["trigger_context"] = context.model_dump(
        mode="json"
    )

    # The process playbook is chosen once per run, all nodes use it.
    playbook_id, how = select_for_run(state, previous)
    state["playbook_id"] = playbook_id
    state["history"] = [{"event": "run_started", "playbook_id": playbook_id,
                         "playbook_selection": how,
                         "autonomy_level": state.get("autonomy_level"),
                         "timestamp": datetime.now(timezone.utc).isoformat(), "trigger": context.source,
                         "trigger_type": context.trigger_type,
                         "event_type": context.event_type,
                         "event_id": context.event_id,
                         "writer": writer.get("name"), "writer_role": writer.get("role"), }]
    return state


def _resume_value(instruction: str, payload: dict):
    """The chat message as answer for the paused node."""

    if payload.get("type") == "wait":
        return {"text": instruction}                      # event_wait_node
    return parse_review_answer(instruction, payload)      # human_review_node


def _question(payload: dict) -> str:
    """Chat text for a pause."""

    if payload.get("type") == "wait":
        return format_wait(payload)
    return format_escalation(payload)


def _stream(graph, graph_input, config: dict, state: dict, process_id: str | None, notify) -> dict:
    """Runs the graph until END or the next pause and builds the result."""

    interrupt_payload = None

    # stream_mode:
    #   "values"  -> complete state after every step
    #   "tasks"   -> a node starts
    #   "updates" -> changes of a node, or "__interrupt__" when it pauses
    for mode, chunk in graph.stream(
        graph_input,
        config=config,
        stream_mode=["tasks", "updates", "values"],
    ):
        if mode == "values":
            state = chunk

        elif mode == "tasks" and "input" in chunk:
            label = _label(chunk.get("name"), state)
            if label and process_id:
                ActivityService.update(process_id, label)

        elif mode == "updates" and "__interrupt__" in chunk:
            # The node called interrupt(payload): the state is saved, the
            # stream ends normally. The next message resumes it.
            interrupt_payload = chunk["__interrupt__"][0].value

        elif mode == "updates" and notify and "executor" in chunk:
            text = _executor_message(chunk["executor"] or {}, state)
            if text:
                notify(text)

    thread_id = config["configurable"]["thread_id"]

    if process_id and wait_deadlines.enabled():

        try:

            snapshot = graph.get_state(config)

            wait_deadlines.sync_wait_deadline(
                process_id,
                snapshot,
            )

        except Exception:

            wait_deadlines.logger.exception(
                "Wait deadline synchronization failed "
                "for process %s.",
                process_id,
            )

    if interrupt_payload is not None:
        return {
            "message": _question(interrupt_payload),
            "status": "waiting_for_event" if interrupt_payload.get("type") == "wait"
                      else "waiting_for_human",
            "waiting": quick_replies(interrupt_payload),
            "thread_id": thread_id,
        }

    return {
        "message": _final_text(state),
        "status": state.get("status"),
        "plan": state.get("plan", []),
        "step_results": state.get("step_results", {}),
        "missing_info": state.get("missing_info"),
        "abort_reason": state.get("abort_reason"),
        "thread_id": thread_id,
    }


def _config(thread_id: str) -> dict:
    # Six nodes per plan step: an order with several items that have to be baked
    # has more than 30 steps before the first pause.
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 600}


class AgentService:

    @staticmethod
    def pending_wait(process_id: str) -> dict | None:
        """Quick replies if this chat's run waits for an event (after a restart)."""
        return quick_replies(_pending_interrupt(get_graph(), _config(process_id)))

    @staticmethod
    def activity(process_id: str) -> dict:
        """
        Status of one chat for the page (GET .../activity). After a server
        restart the in-memory status is empty: read once from the
        checkpointer whether the chat waits (goods, invoice, approval).
        """
        if not ActivityService.is_known(process_id):
            try:
                ActivityService.finish(process_id, AgentService.pending_wait(process_id))
            except Exception:
                ActivityService.finish(process_id)
        return ActivityService.get(process_id)

    @staticmethod
    def state_of(process_id: str) -> dict:
        """The saved state of this chat (plan, step results, documents ...)."""
        return dict(get_graph().get_state(_config(process_id)).values or {})

    @staticmethod
    def pending_interrupt(process_id: str) -> dict | None:
        """Payload of the pause this chat waits in (wait / approval), or None."""
        return _pending_interrupt(get_graph(), _config(process_id))

    @staticmethod
    def waits_for(process_id: str, event: str) -> bool:
        """True if the chat's run is paused at a waiting point for this event."""
        payload = _pending_interrupt(get_graph(), _config(process_id))
        return bool(payload) and payload.get("type") == "wait" and payload.get("event") == event

    @staticmethod
    def process_instruction(
        instruction: str,
        process_id: str | None = None,
        notify=None,
        new_run: bool = False,
        trigger_context: TriggerContext | None = None,
        writer: dict | None = None,
    ):
        """
        Start a new run or resume an interrupted process.
        writer: who wrote this message (services/user_service.py). An answer
        can come from another person than the request.
        """

        if not instruction or not instruction.strip():
            raise ValueError("Instruction must not be empty.")

        graph = get_graph()

        config = _config(
            process_id or f"no-process:{uuid.uuid4()}"
        )

        payload = None if new_run else _pending_interrupt(
            graph,
            config,
        )

        if payload is not None:

            # Resume the existing interrupted run.
            graph_input = Command(
                resume=_resume_value(instruction, payload),
                update={"writer": writer} if writer else None,
            )

            state = dict(
                graph.get_state(config).values
            )

        else:

            # Create a new run with trigger metadata.
            if trigger_context is None:

                graph_input = _new_run_input(
                    instruction,
                    process_id,
                    previous=_previous_playbook(graph, config),
                    writer=writer,
                )

            else:

                graph_input = _new_run_input(
                    instruction,
                    process_id,
                    trigger_context=trigger_context,
                    previous=_previous_playbook(graph, config),
                    writer=writer,
                )

            state = dict(graph_input)

        return _stream(
            graph,
            graph_input,
            config,
            state,
            process_id,
            notify,
        )

    @staticmethod
    def current_wait_key(process_id: str) -> str | None:
        """Return the identity of the current waiting point."""

        snapshot = get_graph().get_state(
            _config(process_id)
        )

        wait = wait_deadlines.extract_wait(
            snapshot
        )

        return wait["wait_key"] if wait else None

    @staticmethod
    def resume_with_event(process_id: str, event: str, value: dict, notify=None) -> dict:
        """
        Continues a run that waits for an event with data from another
        source than the chat, e.g. the invoice e-mail (Mail/):
        value = {"text", "source", "event_data"}.
        """

        graph = get_graph()
        config = _config(process_id)
        payload = _pending_interrupt(graph, config)

        if not payload or payload.get("type") != "wait" or payload.get("event") != event:
            raise RuntimeError(f"Process {process_id} is not waiting for {event}.")

        state = dict(graph.get_state(config).values)
        return _stream(graph, Command(resume=value), config, state, process_id, notify)

    @staticmethod
    def has_completed_run(process_id: str) -> bool:
        """Check whether the latest graph run completed successfully."""

        graph = get_graph()

        snapshot = graph.get_state(
            _config(process_id)
        )

        if snapshot.next:

            return False

        state = snapshot.values or {}

        final_result = state.get("final_result") or {}

        return (
            state.get("status") == "process_completed"
            and final_result.get("outcome") == "completed"
        )
