from unittest.mock import Mock

import pytest

from autonomy.event_queue import (
    QueuedEvent,
    enqueue_event,
    claim_next_event,
    finish_event,
    defer_event,
)

from services.trigger_context import build_trigger_context


PROCESS_ID = "11111111-1111-1111-1111-111111111111"
QUEUE_ID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def context():

    return build_trigger_context(
        "web",
        event_type="customer_request",
        event_id="customer-portal:request-001",
        channel="customer_portal",
        actor_role="customer",
    )


@pytest.fixture
def queued_event(context):

    return QueuedEvent(
        queue_id=QUEUE_ID,
        process_id=PROCESS_ID,
        message="Customer requests 500 bread rolls.",
        trigger_context=context,
        attempts=1,
    )


def test_enqueue_new_event(context):

    database = Mock()

    database.execute.return_value = [
        (QUEUE_ID,)
    ]

    result = enqueue_event(
        PROCESS_ID,
        "Customer requests 500 bread rolls.",
        context,
        db_client=database,
    )

    assert result.queue_id == QUEUE_ID
    assert result.created is True

    assert database.execute.call_count == 1


def test_duplicate_event(context):

    database = Mock()

    message = "Customer requests 500 bread rolls."

    database.execute.side_effect = [
        [],
        [
            (
                QUEUE_ID,
                PROCESS_ID,
                message,
                context.model_dump(mode="json"),
            )
        ],
    ]

    result = enqueue_event(
        PROCESS_ID,
        message,
        context,
        db_client=database,
    )

    assert result.queue_id == QUEUE_ID
    assert result.created is False


def test_duplicate_event_with_changed_content(context):

    database = Mock()

    database.execute.side_effect = [
        [],
        [
            (
                QUEUE_ID,
                PROCESS_ID,
                "Original request.",
                context.model_dump(mode="json"),
            )
        ],
    ]

    with pytest.raises(
        ValueError,
        match="different content",
    ):

        enqueue_event(
            PROCESS_ID,
            "Changed request.",
            context,
            db_client=database,
        )


def test_event_requires_event_id():

    database = Mock()

    context = build_trigger_context("web")

    with pytest.raises(
        ValueError,
        match="event ID",
    ):

        enqueue_event(
            PROCESS_ID,
            "Customer request.",
            context,
            db_client=database,
        )

    database.execute.assert_not_called()


def test_empty_event_message(context):

    database = Mock()

    with pytest.raises(ValueError):

        enqueue_event(
            PROCESS_ID,
            "",
            context,
            db_client=database,
        )

    database.execute.assert_not_called()


def test_claim_next_event(context):

    database = Mock()

    database.execute.return_value = [
        (
            QUEUE_ID,
            PROCESS_ID,
            "Customer request.",
            context.model_dump(mode="json"),
            1,
        )
    ]

    result = claim_next_event(
        db_client=database,
    )

    assert result is not None
    assert result.queue_id == QUEUE_ID
    assert result.process_id == PROCESS_ID
    assert result.trigger_context.source == "web"
    assert result.attempts == 1


def test_claim_empty_queue():

    database = Mock()

    database.execute.return_value = []

    assert claim_next_event(
        db_client=database,
    ) is None


@pytest.mark.parametrize(
    "status",
    [
        "handed_over",
        "failed",
        "uncertain",
    ],
)
def test_finish_event(
    queued_event,
    status,
):

    database = Mock()

    database.execute.return_value = [
        (QUEUE_ID,)
    ]

    result = finish_event(
        queued_event,
        status,
        db_client=database,
    )

    assert result is True

    params = database.execute.call_args.args[1]

    assert params == (
        status,
        None,
        QUEUE_ID,
        1,
    )


def test_finish_stale_event(queued_event):

    database = Mock()

    database.execute.return_value = []

    result = finish_event(
        queued_event,
        "handed_over",
        db_client=database,
    )

    assert result is False


def test_defer_event(queued_event):

    database = Mock()

    database.execute.return_value = [
        (QUEUE_ID,)
    ]

    result = defer_event(
        queued_event,
        "Process is busy.",
        delay_seconds=60,
        db_client=database,
    )

    assert result is True

    params = database.execute.call_args.args[1]

    assert params == (
        60,
        "Process is busy.",
        QUEUE_ID,
        1,
    )


def test_invalid_retry_delay(queued_event):

    database = Mock()

    with pytest.raises(ValueError):

        defer_event(
            queued_event,
            "Process is busy.",
            delay_seconds=0,
            db_client=database,
        )

    database.execute.assert_not_called()