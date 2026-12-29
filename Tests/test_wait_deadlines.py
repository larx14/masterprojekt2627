from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autonomy import agenda, wait_deadlines


NOW = datetime(
    2026, 12, 18, 10, 0,
    tzinfo=timezone.utc,
)


def make_snapshot(
    event="goods_received",
    checkpoint_id="checkpoint-001",
):

    return SimpleNamespace(
        next=("event_wait",),
        config={
            "configurable": {
                "checkpoint_id": checkpoint_id
            }
        },
        tasks=[
            SimpleNamespace(
                interrupts=[
                    SimpleNamespace(
                        value={
                            "type": "wait",
                            "event": event,
                        }
                    )
                ]
            )
        ],
    )


@pytest.mark.parametrize(
    "event,hours",
    [
        ("goods_received", 24),
        ("invoice_received", 48),
        ("supplier_response", 24),
    ],
)
def test_deadline_interval(event, hours):

    assert wait_deadlines.deadline_hours({
        "type": "wait",
        "event": event,
    }) == hours


def test_human_review_deadline():

    assert wait_deadlines.deadline_hours({
        "type": "approval",
    }) == 24


def test_extract_wait():

    result = wait_deadlines.extract_wait(
        make_snapshot()
    )

    assert result["wait_key"] == (
        "checkpoint-001"
    )

    assert result["payload"]["event"] == (
        "goods_received"
    )


def test_create_deadline(monkeypatch):

    monkeypatch.setattr(
        wait_deadlines.clock,
        "now",
        lambda: NOW,
    )

    database = Mock()

    wait_deadlines.sync_wait_deadline(
        "process-001",
        make_snapshot(),
        db_client=database,
    )

    params = database.execute.call_args.args[1]

    assert params[0] == NOW          # done_at of the replaced deadline: business time

    assert params[4] == (
        NOW + timedelta(hours=24)
    )

    assert params[6] == "checkpoint-001"


def test_invoice_deadline(monkeypatch):

    monkeypatch.setattr(
        wait_deadlines.clock,
        "now",
        lambda: NOW,
    )

    database = Mock()

    wait_deadlines.sync_wait_deadline(
        "process-001",
        make_snapshot(
            event="invoice_received"
        ),
        db_client=database,
    )

    params = database.execute.call_args.args[1]

    assert params[0] == NOW          # done_at of the replaced deadline: business time

    assert params[4] == (
        NOW + timedelta(hours=48)
    )


def test_existing_deadline_not_duplicated():

    database = Mock()

    wait_deadlines.sync_wait_deadline(
        "process-001",
        make_snapshot(),
        db_client=database,
    )

    query = database.execute.call_args.args[0]

    assert (
        "ON CONFLICT (process_id, wait_key)"
        in query
    )

    assert "DO NOTHING" in query


def test_completed_run_cancels_deadlines():

    database = Mock()

    snapshot = SimpleNamespace(
        next=(),
        tasks=[],
    )

    wait_deadlines.sync_wait_deadline(
        "process-001",
        snapshot,
        db_client=database,
    )

    query = database.execute.call_args.args[0]

    assert "status = 'cancelled'" in query

    assert "wait_key IS NOT NULL" in query


def test_automatic_deadline_forwarded(
    monkeypatch,
):

    monkeypatch.setenv(
        "AUTO_WAIT_DEADLINES",
        "on",
    )

    deliver = Mock(
        return_value="delivered"
    )

    row = {
        "id": "1",
        "process_id": "process-001",
        "reason": "Review material delivery.",
        "wait_key": "checkpoint-001",
    }

    result = agenda.deliver_automatic_deadline(
        row,
        deliver,
    )

    assert result == "delivered"

    assert deliver.call_args.kwargs[
        "expected_wait_key"
    ] == "checkpoint-001"


def test_disabled_deadline_not_delivered(
    monkeypatch,
):

    monkeypatch.setenv(
        "AUTO_WAIT_DEADLINES",
        "off",
    )

    deliver = Mock()

    assert agenda.deliver_automatic_deadline(
        {},
        deliver,
    ) == "busy"

    deliver.assert_not_called()
    