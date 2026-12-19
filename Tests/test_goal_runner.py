from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autonomy import goal_runner
from autonomy.monitor import (
    StockFinding,
    MonitorResult,
)


@pytest.fixture
def finding():

    return StockFinding(
        company="Masterprojekt",
        item_code="RM-001",
        stock_uom="Kg",
        goal_key="stock:Masterprojekt:RM-001",
        kind="replenishment_required",
        actual_qty=Decimal("200"),
        ordered_qty=Decimal("300"),
        inventory_position=Decimal("500"),
        per_day=Decimal("400"),
        safety_stock=Decimal("300"),
        reorder_point=Decimal("2300"),
        reason="Inventory below reorder point.",
    )


@pytest.fixture
def dependencies(monkeypatch):

    create_process = Mock(
        return_value=SimpleNamespace(
            process_id="process-001",
            created=True,
        )
    )

    enqueue = Mock(
        return_value=SimpleNamespace(
            queue_id="event-001",
            created=True,
        )
    )
    resolve = Mock(return_value=None)

    monkeypatch.setattr(
        goal_runner,
        "resolve_healthy_goal",
        resolve,
    )

    scan = Mock()

    monkeypatch.setattr(
        goal_runner.ProcessService,
        "create_goal_process",
        create_process,
    )

    monkeypatch.setattr(
        goal_runner.event_queue,
        "enqueue_event",
        enqueue,
    )

    monkeypatch.setattr(
        goal_runner,
        "scan_inventory",
        scan,
    )

    monkeypatch.setattr(
        goal_runner,
        "get_config",
        lambda: {
            "business_policy_enabled": True
        },
    )

    monkeypatch.setattr(
        goal_runner.kill_switch,
        "is_stopped",
        lambda: False,
    )

    return {
        "create_process": create_process,
        "enqueue": enqueue,
        "scan": scan,
        "resolve": resolve,
    }

def test_queue_new_goal(
    finding,
    dependencies,
):

    result = goal_runner.queue_finding(
        finding,
        autonomy_level="L3",
    )

    assert result == "queued"

    kwargs = (
        dependencies["create_process"]
        .call_args.kwargs
    )

    assert kwargs["goal_key"] == finding.goal_key
    assert kwargs["autonomy_level"] == "L3"


def test_existing_goal_not_duplicated(
    finding,
    dependencies,
):

    dependencies["create_process"].return_value = (
        SimpleNamespace(
            process_id="process-001",
            created=False,
        )
    )

    dependencies["enqueue"].return_value = (
        SimpleNamespace(
            queue_id="event-001",
            created=False,
        )
    )

    result = goal_runner.queue_finding(finding)

    assert result == "already_open"


def test_existing_goal_recovers_missing_event(
    finding,
    dependencies,
):

    dependencies["create_process"].return_value = (
        SimpleNamespace(
            process_id="process-001",
            created=False,
        )
    )

    result = goal_runner.queue_finding(finding)

    assert result == "queued"

    dependencies["enqueue"].assert_called_once()


def test_goal_trigger_metadata(
    finding,
    dependencies,
):

    goal_runner.queue_finding(finding)

    context = (
        dependencies["enqueue"]
        .call_args.kwargs["trigger_context"]
    )

    assert context.source == "goal"
    assert context.trigger_type == "time"
    assert context.event_type == "goal_deviation"

    assert context.event_id == (
        "goal-process:process-001"
    )


def test_stable_instruction(finding):

    changed = replace(
        finding,
        actual_qty=Decimal("100"),
        ordered_qty=Decimal("500"),
        reason="Changed inventory situation.",
    )

    assert (
        goal_runner.goal_instruction(finding)
        == goal_runner.goal_instruction(changed)
    )

def test_monitor_starts_goal(
    finding,
    dependencies,
):

    dependencies["scan"].return_value = (
        MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(finding,),
            errors={},
        )
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
        autonomy_level="L3",
    )

    assert result == {
        "RM-001": "queued"
    }


def test_monitor_no_deviation(dependencies):

    dependencies["scan"].return_value = (
        MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(),
            errors={},
        )
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {}

    dependencies["create_process"].assert_not_called()


def test_monitor_missing_data(dependencies):

    dependencies["scan"].return_value = (
        MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(),
            errors={
                "RM-001": "Missing forecast."
            },
        )
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result["RM-001"].startswith("error:")

    dependencies["create_process"].assert_not_called()


def test_monitor_emergency_stop(
    monkeypatch,
    dependencies,
):

    monkeypatch.setattr(
        goal_runner.kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "skipped": "emergency stop active"
    }

    dependencies["scan"].assert_not_called()


def test_monitor_requires_business_policy(
    monkeypatch,
    dependencies,
):

    monkeypatch.setattr(
        goal_runner,
        "get_config",
        lambda: {
            "business_policy_enabled": False
        },
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "skipped": "business policies are disabled"
    }

    dependencies["create_process"].assert_not_called()


def test_invalid_autonomy_level(dependencies):

    with pytest.raises(ValueError):

        goal_runner.run_goal_monitor(
            "Masterprojekt",
            ["RM-001"],
            autonomy_level="L4",
        )

    dependencies["scan"].assert_not_called()

 
from Agent.tools import business_tools


@pytest.mark.parametrize(
    "requires_action",
    [True, False],
)
def test_inventory_goal_tool(
    monkeypatch,
    finding,
    requires_action,
):

    monkeypatch.setattr(
        business_tools.monitor,
        "scan_inventory",
        lambda **kwargs: MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(
                (finding,) if requires_action else ()
            ),
            errors={},
        ),
    )

    result = business_tools.run_business_tool(
        "erp_inventory_goal",
        {
            "company": "Masterprojekt",
            "item_code": "RM-001",
        },
    )

    assert result["status"] == "completed"

    assert (
        result["result"]["requires_action"]
        is requires_action
    )


def test_inventory_goal_tool_missing_data(
    monkeypatch,
):

    monkeypatch.setattr(
        business_tools.monitor,
        "scan_inventory",
        lambda **kwargs: MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(),
            errors={
                "RM-001": "Missing forecast."
            },
        ),
    )

    result = business_tools.run_business_tool(
        "erp_inventory_goal",
        {
            "company": "Masterprojekt",
            "item_code": "RM-001",
        },
    )

    assert result["status"] == "failed"

def test_healthy_item_resolves_goal(
    dependencies,
):

    dependencies["scan"].return_value = (
        MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(),
            errors={},
        )
    )

    dependencies["resolve"].return_value = (
        "resolved"
    )

    result = goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001"],
    )

    assert result == {
        "RM-001": "resolved"
    }

    dependencies["resolve"].assert_called_once_with(
        "Masterprojekt",
        "RM-001",
    )


def test_only_verified_healthy_items_are_resolved(
    finding,
    dependencies,
):

    dependencies["scan"].return_value = (
        MonitorResult(
            checked_at=datetime.now(timezone.utc),
            findings=(finding,),
            errors={
                "RM-002": "Missing forecast."
            },
        )
    )

    goal_runner.run_goal_monitor(
        "Masterprojekt",
        ["RM-001", "RM-002", "RM-004"],
    )

    dependencies["resolve"].assert_called_once_with(
        "Masterprojekt",
        "RM-004",
    )