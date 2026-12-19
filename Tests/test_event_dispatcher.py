from unittest.mock import Mock

import pytest

from autonomy import event_dispatcher
from autonomy.event_queue import QueuedEvent
from services.trigger_context import build_trigger_context


@pytest.fixture
def event():

    return QueuedEvent(
        queue_id="event-001",
        process_id="process-001",
        message="Customer requests 500 bread rolls.",
        trigger_context=build_trigger_context(
            "web",
            event_type="customer_request",
            event_id="request-001",
            channel="customer_portal",
            actor_role="customer",
        ),
        attempts=1,
    )


@pytest.fixture
def dependencies(monkeypatch):

    deliver = Mock()

    finish = Mock(return_value=True)

    defer = Mock(return_value=True)

    claim = Mock(return_value=None)

    monkeypatch.setattr(
        event_dispatcher.process_trigger,
        "deliver",
        deliver,
    )

    monkeypatch.setattr(
        event_dispatcher.event_queue,
        "finish_event",
        finish,
    )

    monkeypatch.setattr(
        event_dispatcher.event_queue,
        "defer_event",
        defer,
    )

    monkeypatch.setattr(
        event_dispatcher.event_queue,
        "claim_next_event",
        claim,
    )

    return {
        "deliver": deliver,
        "finish": finish,
        "defer": defer,
        "claim": claim,
    }


def test_successful_dispatch(
    event,
    dependencies,
):

    dependencies["deliver"].return_value = (
        "delivered"
    )

    result = event_dispatcher.dispatch_event(event)

    assert result == "handed_over"

    dependencies["finish"].assert_called_once_with(
        event,
        "handed_over",
    )

    dependencies["defer"].assert_not_called()


def test_trigger_context_forwarded(
    event,
    dependencies,
):

    dependencies["deliver"].return_value = (
        "delivered"
    )

    event_dispatcher.dispatch_event(event)

    dependencies["deliver"].assert_called_once_with(
        process_id=event.process_id,
        message=event.message,
        trigger_context=event.trigger_context,
    )


@pytest.mark.parametrize(
    "outcome",
    [
        "busy",
        "waiting_review",
    ],
)
def test_event_deferred(
    event,
    dependencies,
    outcome,
):

    dependencies["deliver"].return_value = outcome

    result = event_dispatcher.dispatch_event(event)

    assert result == outcome

    dependencies["defer"].assert_called_once_with(
        event,
        reason=outcome,
        delay_seconds=30,
    )

    dependencies["finish"].assert_not_called()


def test_delivery_exception(
    event,
    dependencies,
):

    dependencies["deliver"].side_effect = (
        RuntimeError("Connection lost.")
    )

    result = event_dispatcher.dispatch_event(event)

    assert result == "uncertain"

    dependencies["finish"].assert_called_once_with(
        event,
        "uncertain",
        error="RuntimeError: Connection lost.",
    )

    dependencies["defer"].assert_not_called()


def test_unknown_delivery_outcome(
    event,
    dependencies,
):

    dependencies["deliver"].return_value = (
        "unknown"
    )

    result = event_dispatcher.dispatch_event(event)

    assert result == "uncertain"

    dependencies["finish"].assert_called_once_with(
        event,
        "uncertain",
        error="Unknown delivery outcome: unknown",
    )

    dependencies["defer"].assert_not_called()


def test_failed_status_update(
    event,
    dependencies,
):

    dependencies["deliver"].return_value = (
        "delivered"
    )

    dependencies["finish"].return_value = False

    with pytest.raises(
        RuntimeError,
        match="Could not update event status",
    ):

        event_dispatcher.dispatch_event(event)


def test_empty_queue(dependencies):

    result = event_dispatcher.dispatch_pending()

    assert result == {}

    dependencies["claim"].assert_called_once()

    dependencies["deliver"].assert_not_called()


def test_dispatch_pending(
    event,
    dependencies,
):

    dependencies["claim"].side_effect = [
        event,
        None,
    ]

    dependencies["deliver"].return_value = (
        "delivered"
    )

    result = event_dispatcher.dispatch_pending()

    assert result == {
        event.queue_id: "handed_over",
    }

    assert dependencies["claim"].call_count == 2


def test_dispatch_limit(
    event,
    dependencies,
):

    dependencies["claim"].return_value = event

    dependencies["deliver"].return_value = (
        "delivered"
    )

    event_dispatcher.dispatch_pending(
        limit=1
    )

    dependencies["claim"].assert_called_once()

    dependencies["deliver"].assert_called_once()


def test_invalid_dispatch_limit(dependencies):

    with pytest.raises(ValueError):

        event_dispatcher.dispatch_pending(
            limit=0
        )

    dependencies["claim"].assert_not_called()

