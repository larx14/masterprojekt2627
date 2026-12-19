from datetime import datetime, timezone
from unittest.mock import Mock

import pytest

from autonomy import kill_switch


NOW = datetime.now(timezone.utc)


@pytest.mark.parametrize(
    "stopped",
    [True, False],
)
def test_load_control(stopped):

    database = Mock()

    database.execute.return_value = [
        (stopped, "Test reason", NOW)
    ]

    result = kill_switch.get_control(
        db_client=database,
    )

    assert result.stopped is stopped
    assert result.reason == "Test reason"


def test_missing_control():

    database = Mock()

    database.execute.return_value = []

    with pytest.raises(RuntimeError):

        kill_switch.get_control(
            db_client=database,
        )


def test_database_failure_stops_agent(
    monkeypatch,
):

    database = Mock()

    database.execute.side_effect = RuntimeError(
        "Database unavailable."
    )

    monkeypatch.setattr(
        kill_switch,
        "db",
        database,
    )

    assert kill_switch.is_stopped() is True


@pytest.mark.parametrize(
    "stopped",
    [True, False],
)
def test_change_control(stopped):

    database = Mock()

    database.execute.return_value = [
        (stopped, "Manual change", NOW)
    ]

    result = kill_switch.set_stopped(
        stopped,
        "Manual change",
        db_client=database,
    )

    assert result.stopped is stopped

    assert database.execute.call_args.args[1] == (
        stopped,
        "Manual change",
    )


def test_change_requires_reason():

    database = Mock()

    with pytest.raises(ValueError):

        kill_switch.set_stopped(
            True,
            "",
            db_client=database,
        )

    database.execute.assert_not_called()


@pytest.mark.parametrize(
    "risk",
    [
        "draft",
        "submit",
        "payment",
    ],
)
def test_write_blocked(
    monkeypatch,
    risk,
):

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    reason = kill_switch.write_block_reason({
        "name": "erp_create",
        "risk": risk,
    })

    assert reason is not None


def test_read_allowed_while_stopped(
    monkeypatch,
):

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = kill_switch.write_block_reason({
        "name": "erp_read",
        "risk": "read",
    })

    assert result is None


def test_internal_write_blocked(
    monkeypatch,
):

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = kill_switch.write_block_reason({
        "name": "mail_draft",
        "risk": "read",
        "side_effect": "internal",
    })

    assert result is not None


def test_write_allowed_when_running(
    monkeypatch,
):

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: False,
    )

    result = kill_switch.write_block_reason({
        "name": "erp_create",
        "risk": "draft",
    })

    assert result is None

from contextlib import nullcontext

from autonomy import scheduler, event_dispatcher
from Agent.nodes import executor_node

def test_scheduler_stopped(monkeypatch):

    jobs = Mock(return_value={})

    monkeypatch.setattr(
        scheduler,
        "_run_jobs",
        jobs,
    )

    monkeypatch.setattr(
        scheduler,
        "scheduler_lock",
        lambda: nullcontext(True),
    )

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = scheduler.run_once()

    assert result == {
        "skipped": "emergency stop active"
    }

    jobs.assert_not_called()

def test_dispatcher_stopped(monkeypatch):

    claim = Mock()

    monkeypatch.setattr(
        event_dispatcher.event_queue,
        "claim_next_event",
        claim,
    )

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = event_dispatcher.dispatch_pending()

    assert result == {}

    claim.assert_not_called()

@pytest.mark.parametrize(
    "authorization",
    ["auto", "approved"],
)
def test_executor_stopped(
    monkeypatch,
    authorization,
):

    tool = Mock()

    action = {
        "step_id": "step1",
        "tool": "erp_create",
        "args": {
            "doctype": "Purchase Order",
        },
    }

    state = {
        "plan_valid": True,
        "plan": [
            {
                "id": "step1",
                "tool": "erp_create",
                "status": "pending",
            }
        ],
        "current_step": 0,
        "prepared_action": action,
        "step_results": {},
        "status": authorization,
        "autonomy_level": "L3",
        "governance": {
            "decision": "auto",
            "human_action": "approve",
            "proposal": action,
            "final_action": action,
        },
        "available_tools": [
            {
                "name": "erp_create",
                "risk": "draft",
                "result_fields": {},
            }
        ],
    }

    monkeypatch.setattr(
        executor_node,
        "_check_execution_business_policy",
        lambda **kwargs: None,
    )

    monkeypatch.setattr(
        kill_switch,
        "is_stopped",
        lambda: True,
    )

    result = executor_node.executor(
        state,
        registry={
            "erp_create": tool,
        },
    )

    assert result["status"] == "execution_blocked"

    assert "emergency stop" in result["execution_error"]

    tool.invoke.assert_not_called()

    