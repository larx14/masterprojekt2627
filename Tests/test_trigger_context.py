from unittest.mock import Mock

import pytest

from services import process_trigger

from services.trigger_context import (
    build_trigger_context,
)


@pytest.mark.parametrize(
    "source, expected",
    [
        ("human", "event"),
        ("goal", "time"),
        ("mail", "event"),
        ("web", "event"),
        ("followup", "self_planned"),
        ("external", "event"),
    ],
)
def test_trigger_type(source, expected):

    context = build_trigger_context(source)

    assert context.source == source

    assert context.trigger_type == expected


def test_invalid_trigger_source():

    with pytest.raises(ValueError):

        build_trigger_context("invalid")


def test_warehouse_trigger_context():

    context = build_trigger_context(
        source="web",
        event_type="goods_received",
        event_id="WH-001",
        channel="warehouse_portal",
        actor_role="warehouse_worker",
        actor_id="EMP-002",
    )

    assert context.source == "web"
    assert context.event_type == "goods_received"
    assert context.event_id == "WH-001"
    assert context.channel == "warehouse_portal"
    assert context.actor_role == "warehouse_worker"


@pytest.fixture
def trigger_dependencies(monkeypatch):

    runner = Mock()

    saver = Mock()

    pending = Mock(return_value=None)

    monkeypatch.setattr(
        process_trigger.ActivityService,
        "try_start",
        Mock(return_value=True),
    )

    monkeypatch.setattr(
        process_trigger.ActivityService,
        "finish",
        Mock(),
    )

    process_trigger.set_runner(
        runner_with_context=runner,
        saver=saver,
        pending=pending,
    )

    yield {
        "runner": runner,
        "saver": saver,
        "pending": pending,
    }

    process_trigger.set_runner()


def test_web_trigger_forwarded(
    trigger_dependencies,
):

    context = build_trigger_context(
        source="web",
        event_type="customer_order_request",
        event_id="REQ-001",
        actor_role="customer",
    )

    status = process_trigger.deliver(
        process_id="process-001",
        message="Investigate a new customer request.",
        trigger_context=context,
    )

    assert status == "delivered"

    trigger_dependencies[
        "runner"
    ].assert_called_once_with(
        "process-001",
        "Investigate a new customer request.",
        context,
    )


def test_legacy_mail_trigger(
    trigger_dependencies,
):

    status = process_trigger.deliver(
        "process-001",
        "Investigate supplier email.",
        "mail",
    )

    assert status == "delivered"

    context = (
        trigger_dependencies["runner"]
        .call_args.args[2]
    )

    assert context.source == "mail"

    assert context.event_type == "mail_received"


def test_conflicting_trigger_sources():

    context = build_trigger_context(
        source="web"
    )

    with pytest.raises(
        ValueError,
        match="Conflicting trigger sources",
    ):

        process_trigger.deliver(
            "process-001",
            "New request.",
            source="mail",
            trigger_context=context,
        )


def test_unknown_pending_state_prevents_start(
    trigger_dependencies,
):

    trigger_dependencies["pending"].side_effect = (
        RuntimeError("Checkpoint unavailable.")
    )

    result = process_trigger.deliver(
        "process-001",
        "New information.",
        source="mail",
    )

    assert result == "busy"

    trigger_dependencies[
        "runner"
    ].assert_not_called()

    trigger_dependencies[
        "saver"
    ].assert_not_called()