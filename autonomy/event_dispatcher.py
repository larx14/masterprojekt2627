"""Dispatch persistent events through the existing process trigger."""

import logging

from autonomy import event_queue
from autonomy.event_queue import QueuedEvent
from services import process_trigger
from autonomy import kill_switch


logger = logging.getLogger(__name__)


def dispatch_event(event: QueuedEvent) -> str:
    """Hand a claimed event over to the agent."""

    try:

        outcome = process_trigger.deliver(
            process_id=event.process_id,
            message=event.message,
            trigger_context=event.trigger_context,
        )

    except Exception as exc:

        logger.exception(
            "Event handover failed: %s",
            event.queue_id,
        )

        updated = event_queue.finish_event(
            event,
            "uncertain",
            error=f"{type(exc).__name__}: {exc}",
        )

        if not updated:
            raise RuntimeError(
                "Could not update event status."
            )

        return "uncertain"

    if outcome == "delivered":

        updated = event_queue.finish_event(
            event,
            "handed_over",
        )

        result = "handed_over"

    elif outcome in ("busy", "waiting_review"):

        updated = event_queue.defer_event(
            event,
            reason=outcome,
            delay_seconds=30,
        )

        result = outcome

    else:

        updated = event_queue.finish_event(
            event,
            "uncertain",
            error=f"Unknown delivery outcome: {outcome}",
        )

        result = "uncertain"

    if not updated:
        raise RuntimeError(
            "Could not update event status."
        )

    return result


def dispatch_pending(
    *,
    limit: int = 20,
) -> dict[str, str]:
    """Dispatch a bounded number of pending events."""

    if limit <= 0:
        raise ValueError(
            "Dispatch limit must be positive."
        )

    results = {}

    for _ in range(limit):

        if kill_switch.is_stopped():
            break

        event = event_queue.claim_next_event()

        if event is None:
            break

        results[event.queue_id] = dispatch_event(event)

    return results

