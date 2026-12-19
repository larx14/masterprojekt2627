"""
Hands new information from outside the chat to a process: a supplier
e-mail (Mail/router.py) or a due follow-up (autonomy/agenda.py).

    deliver(process_id, message, source) -> "delivered" | "busy" | "waiting_review"

What happens, depending on what the process is doing right now:

    running (a run is active)        -> "busy": the caller tries again later
    waiting for an approval/question -> "waiting_review": not interrupted,
                                        the caller tries again after the answer
    waiting for goods / invoice      -> new run with the message (the wait is
                                        dropped; the agent looks at the situation
                                        again and waits again if still needed)
    idle                             -> new run with the message

The message is saved in the chat (so the employee sees why the agent
works) and the agent runs in a background thread like a chat message.
Tests replace the runner with set_runner().
"""

import threading
from typing import Callable

from services.activity_service import ActivityService
import logging

from services.trigger_context import (
    TriggerContext,
    build_trigger_context,
)
from autonomy import kill_switch


logger = logging.getLogger(__name__)


STATUS_TEXT = {"mail": "E-Mail eingegangen …", "followup": "Wiedervorlage …", "human": "Neue Nachricht …",  "goal": "Unternehmensziel überprüfen …", "web": "Neue Anfrage eingegangen …", "external": "Externes Ereignis eingegangen …",
               "portal": "Bestellportal …", "warehouse": "Lager …",
}
CHANNEL_TEXT = {"customer_portal": "Bestellportal …", "supplier_portal": "Lieferantenportal …",
                "warehouse_portal": "Lager …"}

# runner(process_id, message): runs the agent (default: background thread)
#Runner = Callable[[str, str], None]
Runner = Callable[ [str, str, TriggerContext],  None,]

"""def _run_in_background(process_id: str, message: str) -> None:
    from services.chat_service import ChatService
    threading.Thread(
        target=ChatService.run_agent,
        args=(process_id, message),
        kwargs={"new_run": True},
        daemon=True,
    ).start()
    """

def _run_in_background(
    process_id: str,
    message: str,
    trigger_context: TriggerContext,
) -> None:

    from services.chat_service import ChatService

    threading.Thread(
        target=ChatService.run_agent,
        args=(process_id, message),
        kwargs={
            "new_run": True,
            "trigger_context": trigger_context,
        },
        daemon=True,
    ).start()


def _save_message(process_id: str, message: str) -> None:
    from services.chat_service import ChatService
    ChatService.save_message(process_id, "user", message)


def _pending(process_id: str) -> dict | None:
    from services.agent_service import AgentService
    return AgentService.pending_interrupt(process_id)


_runner: Runner = _run_in_background
_saver: Callable[[str, str], None] = _save_message
_pending_lookup: Callable[[str], dict | None] = _pending


"""def set_runner(runner: Runner | None = None, saver=None, pending=None) -> None:
    #Tests: replace how the agent is run, the chat message saved and the pause read.
    global _runner, _saver, _pending_lookup
    _runner = runner or _run_in_background
    _saver = saver or _save_message
    _pending_lookup = pending or _pending""" 

def set_runner(
    runner=None,
    saver=None,
    pending=None,
    *,
    runner_with_context=None,
) -> None:
    """Replace trigger dependencies in tests."""

    global _runner, _saver, _pending_lookup

    if runner_with_context is not None:

        _runner = runner_with_context

    elif runner is not None:

        # Preserve the existing two-argument test interface.
        _runner = (
            lambda process_id, message, context:
            runner(process_id, message)
        )

    else:

        _runner = _run_in_background

    _saver = saver or _save_message

    _pending_lookup = pending or _pending

"""def deliver(process_id: str, message: str, source: str = "mail") -> str:
    # Exactly one run per process (like the chat and the invoice e-mail).
    if not ActivityService.try_start(process_id, STATUS_TEXT.get(source, "Starte …")):
        return "busy"

    try:
        payload = _pending_lookup(process_id)
    except Exception:
        payload = None

    if payload is not None and payload.get("type") != "wait":
        # An approval or question is open: the employee answers first.
        ActivityService.finish(process_id)
        return "waiting_review"

    _saver(process_id, message)
    _runner(process_id, message)
    return "delivered"
    """ 

def deliver(
    process_id: str,
    message: str,
    source: str | None = None,
    *,
    trigger_context: TriggerContext | None = None,
    expected_wait_key: str | None = None,
) -> str:
    """Deliver new information to an existing agent process."""

    context = trigger_context or build_trigger_context(
        source or "mail"
    )

    if source is not None and source != context.source:
        raise ValueError("Conflicting trigger sources.")

    if not message or not message.strip():
        raise ValueError("Trigger message must not be empty.")

    if kill_switch.is_stopped():

        return "busy"

    if not ActivityService.try_start(
        process_id,
        CHANNEL_TEXT.get(context.channel or "") or STATUS_TEXT.get(context.source, "Starte …"),
    ):
        return "busy"

    try:

        try:

            payload = _pending_lookup(process_id)
            if expected_wait_key is not None:

                from services.agent_service import AgentService

                try:

                    current_key = AgentService.current_wait_key(
                        process_id
                    )

                except Exception:

                    ActivityService.finish(process_id)

                    return "busy"

                if current_key != expected_wait_key:

                    ActivityService.finish(process_id)

                    return "stale"

                if payload is None:

                    ActivityService.finish(process_id)

                    return "stale"

                if payload.get("type") != "wait":

                    from services.chat_service import ChatService

                    try:

                        ChatService.save_message(
                            process_id,
                            "assistant",
                            "A pending human decision requires attention.",
                        )

                    finally:

                        ActivityService.finish(
                            process_id,
                            AgentService.pending_wait(process_id),
                        )

                    return "reminded"
                

        except Exception as exc:

            logger.warning(
                "Could not determine pending process state: %s",
                type(exc).__name__,
            )

            ActivityService.finish(process_id)

            return "busy"

        if (
            payload is not None
            and payload.get("type") != "wait"
        ):

            ActivityService.finish(process_id)

            return "waiting_review"

        _saver(
            process_id,
            message,
        )

        _runner(
            process_id,
            message,
            context,
        )

        return "delivered"

    except Exception:

        ActivityService.finish(process_id)

        raise
