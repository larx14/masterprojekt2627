from datetime import date, datetime, timezone
from unittest.mock import Mock

import pytest

from simulation import daily_job

from simulation.daily_consumption import (
    build_daily_plan,
)


COMPANY = "Masterprojekt"
WAREHOUSE = "Raw Materials Store - MP"
START = date(2026, 12, 23)
TODAY = date(2026, 12, 24)


@pytest.fixture
def environment(monkeypatch):

    state = {
        "now": datetime(
            2026, 12, 24, 8,
            tzinfo=timezone.utc,
        ),
        "runs": {},
    }

    db_client = Mock()
    db_client.execute.return_value = []

    def schedule(plan, *, db_client):

        if plan.run_id in state["runs"]:

            return "existing"

        state["runs"][plan.run_id] = {
            event["event_id"]: "pending"
            for event in plan.events
        }

        return "created"

    def list_events(run_id, *, db_client):

        return [
            {
                "event_id": event_id,
                "status": status,
            }
            for event_id, status
            in state["runs"][run_id].items()
        ]

    def execute_event(run_id, **kwargs):

        events = state["runs"][run_id]

        pending = sorted(
            event_id
            for event_id, status in events.items()
            if status == "pending"
        )

        if not pending:

            return {"status": "idle"}

        event_id = pending[0]

        events[event_id] = "applied"

        return {
            "run_id": run_id,
            "event_id": event_id,
            "status": "applied",
        }

    monkeypatch.setattr(
        daily_job,
        "ensure_writes_allowed",
        lambda **kwargs: state["now"],
    )

    monkeypatch.setattr(
        daily_job,
        "schedule_daily_plan",
        Mock(side_effect=schedule),
    )

    monkeypatch.setattr(
        daily_job,
        "list_events",
        Mock(side_effect=list_events),
    )

    monkeypatch.setattr(
        daily_job,
        "run_one_consumption",
        Mock(side_effect=execute_event),
    )

    return {
        "state": state,
        "db_client": db_client,
    }


def execute(environment):

    return daily_job.run_daily_simulation(
        company=COMPANY,
        start_date=START,
        warehouse=WAREHOUSE,
        db_client=environment["db_client"],
    )

def test_no_completed_day(environment):

    environment["state"]["now"] = datetime(
        2026, 12, 23, 12,
        tzinfo=timezone.utc,
    )

    result = execute(environment)

    assert result["status"] == "idle"
    assert result["applied"] == 0

    daily_job.run_one_consumption.assert_not_called()


def test_daily_consumption_applied(environment):

    result = execute(environment)

    assert result["status"] == "applied"
    assert result["applied"] == 3

    assert (
        daily_job.run_one_consumption.call_count
        == 3
    )

    for call in (
        daily_job.run_one_consumption.call_args_list
    ):

        assert call.kwargs["allow_partial"] is True

        assert (
            call.kwargs["automatic_day"]
            == TODAY
        )

def test_repeated_scheduler_round(environment):

    first = execute(environment)
    second = execute(environment)

    assert first["applied"] == 3
    assert second["applied"] == 0

    assert second["status"] == "idle"

    assert (
        daily_job.run_one_consumption.call_count
        == 3
    )

def test_resume_incomplete_day(environment):

    plan = build_daily_plan(
        COMPANY,
        START,
    )

    environment["state"]["runs"][
        plan.run_id
    ] = {
        "consumption-RM-001": "applied",
        "consumption-RM-002": "pending",
        "consumption-RM-004": "pending",
    }

    result = execute(environment)

    assert result["applied"] == 2

    assert (
        daily_job.run_one_consumption.call_count
        == 2
    )

@pytest.mark.parametrize(
    "status",
    [
        "failed",
        "uncertain",
        "running",
    ],
)
def test_blocked_events_are_not_retried(
    environment,
    status,
):

    plan = build_daily_plan(
        COMPANY,
        START,
    )

    environment["state"]["runs"][
        plan.run_id
    ] = {
        "consumption-RM-001": "applied",
        "consumption-RM-002": status,
        "consumption-RM-004": "pending",
    }

    with pytest.raises(
        RuntimeError,
        match="Manual reconciliation required",
    ):

        execute(environment)

    daily_job.run_one_consumption.assert_not_called()

def test_historical_backlog_rejected(environment):

    environment["state"]["now"] = datetime(
        2026, 12, 26, 8,
        tzinfo=timezone.utc,
    )

    with pytest.raises(
        RuntimeError,
        match="Unprocessed historical consumption",
    ):

        execute(environment)

    daily_job.run_one_consumption.assert_not_called()

def test_consumption_failure_stops_job(environment):

    daily_job.run_one_consumption.side_effect = None

    daily_job.run_one_consumption.return_value = {
        "event_id": "consumption-RM-001",
        "status": "uncertain",
        "error": "ERPNext timeout",
    }

    with pytest.raises(
        RuntimeError,
        match="Daily consumption failed",
    ):

        execute(environment)

    daily_job.run_one_consumption.assert_called_once()

def test_clock_rewind_rejected(environment):

    environment[
        "db_client"
    ].execute.return_value = [
        ("consumption-RM-001",)
    ]

    with pytest.raises(
        RuntimeError,
        match="Simulated clock was moved backwards",
    ):

        execute(environment)

    daily_job.run_one_consumption.assert_not_called()

def test_incomplete_persisted_plan(environment):

    plan = build_daily_plan(
        COMPANY,
        START,
    )

    environment["state"]["runs"][
        plan.run_id
    ] = {
        "consumption-RM-001": "pending",
    }

    with pytest.raises(
        RuntimeError,
        match="do not match the daily plan",
    ):

        execute(environment)

    daily_job.run_one_consumption.assert_not_called()

def test_day_change_during_execution(
    environment,
    monkeypatch,
):

    monkeypatch.setattr(
        daily_job,
        "ensure_writes_allowed",
        Mock(
            side_effect=[
                datetime(
                    2026, 12, 24, 22, 59,
                    tzinfo=timezone.utc,
                ),
                datetime(
                    2026, 12, 24, 23, 1,
                    tzinfo=timezone.utc,
                ),
            ]
        ),
    )

    with pytest.raises(
        RuntimeError,
        match="Business day changed",
    ):

        execute(environment)

def test_scheduler_simulation_disabled(monkeypatch):

    from autonomy import scheduler

    monkeypatch.setenv(
        "SIMULATION_DAILY_AUTO",
        "off",
    )

    assert scheduler._run_simulation_job() == {}

def test_scheduler_resets_goal_scan(monkeypatch):

    from autonomy import scheduler

    monkeypatch.setenv(
        "SIMULATION_DAILY_AUTO",
        "on",
    )

    monkeypatch.setenv(
        "SIMULATION_START_DATE",
        "2026-12-23",
    )

    monkeypatch.setenv(
        "SIMULATION_WAREHOUSE",
        WAREHOUSE,
    )

    monkeypatch.setenv(
        "FORECAST_INCLUDE_UNMET_DEMAND",
        "on",
    )

    monkeypatch.setattr(
        scheduler,
        "_last_goal_scan",
        datetime.now(timezone.utc),
    )

    monkeypatch.setattr(
        daily_job,
        "run_daily_simulation",
        Mock(
            return_value={
                "status": "applied",
                "applied": 3,
                "business_day": "2026-12-24",
            }
        ),
    )

    result = scheduler._run_simulation_job()

    assert result["simulation"]["applied"] == 3

    assert scheduler._last_goal_scan is None

def test_simulation_failure_stops_dependent_jobs(
    monkeypatch,
):

    from autonomy import scheduler

    monkeypatch.setattr(
        scheduler,
        "_run_simulation_job",
        Mock(
            side_effect=RuntimeError(
                "Consumption failed."
            )
        ),
    )

    forecast_job = Mock()
    goal_job = Mock()

    monkeypatch.setattr(
        scheduler,
        "_run_forecast_job",
        forecast_job,
    )

    monkeypatch.setattr(
        scheduler,
        "_run_goal_job",
        goal_job,
    )

    with pytest.raises(
        RuntimeError,
        match="Consumption failed",
    ):

        scheduler._run_jobs()

    forecast_job.assert_not_called()
    goal_job.assert_not_called()

