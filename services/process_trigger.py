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


STATUS_TEXT = {"mail": "E-Mail eingegangen …", "followup": "Wiedervorlage …",
               "portal": "Bestellportal …", "warehouse": "Lager …"}

# runner(process_id, message): runs the agent (default: background thread)
Runner = Callable[[str, str], None]


def _run_in_background(process_id: str, message: str) -> None:
    from services.chat_service import ChatService
    threading.Thread(
        target=ChatService.run_agent,
        args=(process_id, message),
        kwargs={"new_run": True},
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


def set_runner(runner: Runner | None = None, saver=None, pending=None) -> None:
    """Tests: replace how the agent is run, the chat message saved and the pause read."""
    global _runner, _saver, _pending_lookup
    _runner = runner or _run_in_background
    _saver = saver or _save_message
    _pending_lookup = pending or _pending


def deliver(process_id: str, message: str, source: str = "mail") -> str:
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
