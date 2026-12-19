from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from autonomy import goal_runner
from services import agent_service, process_service
from services.agent_service import AgentService
from services.process_service import ProcessService


PROCESS_ID = "process-001"


@pytest.fixture
def dependencies(monkeypatch):

    find_goal = Mock(
        return_value=PROCESS_ID
    )

    resolve_goal = Mock(
        return_value=True
    )

    completed = Mock(
        return_value=True
    )

    try_start = Mock(
        return_value=True
    )

    finish = Mock()

    monkeypatch.setattr(
        ProcessService,
        "get_open_goal_process",
        find_goal,
    )

    monkeypatch.setattr(
        ProcessService,
        "resolve_goal_process",
        resolve_goal,
    )

    monkeypatch.setattr(
        AgentService,
        "has_completed_run",
        completed,
    )

    monkeypatch.setattr(
        AgentService,
        "pending_wait",
        lambda process_id: None,
    )

    monkeypatch.setattr(
        goal_runner.ActivityService,
        "get",
        lambda process_id: {"waiting": None},
    )

    monkeypatch.setattr(
        goal_runner.ActivityService,
        "try_start",
        try_start,
    )

    monkeypatch.setattr(
        goal_runner.ActivityService,
        "finish",
        finish,
    )

    return {
        "find": find_goal,
        "resolve": resolve_goal,
        "completed": completed,
        "try_start": try_start,
        "finish": finish,
    }


def test_resolve_completed_goal(dependencies):

    result = goal_runner.resolve_healthy_goal(
        "Masterprojekt",
        "RM-001",
    )

    assert result == "resolved"

    dependencies["resolve"].assert_called_once_with(
        PROCESS_ID
    )

    dependencies["finish"].assert_called_once_with(
        PROCESS_ID,
        None,
    )


def test_no_open_goal(dependencies):

    dependencies["find"].return_value = None

    result = goal_runner.resolve_healthy_goal(
        "Masterprojekt",
        "RM-001",
    )

    assert result is None

    dependencies["resolve"].assert_not_called()


def test_running_goal_not_resolved(dependencies):

    dependencies["try_start"].return_value = False

    result = goal_runner.resolve_healthy_goal(
        "Masterprojekt",
        "RM-001",
    )

    assert result == "still_open"

    dependencies["resolve"].assert_not_called()


def test_incomplete_goal_not_resolved(dependencies):

    dependencies["completed"].return_value = False

    result = goal_runner.resolve_healthy_goal(
        "Masterprojekt",
        "RM-001",
    )

    assert result == "still_open"

    dependencies["resolve"].assert_not_called()


def test_unresolved_events_prevent_completion(
    dependencies,
):

    dependencies["resolve"].return_value = False

    result = goal_runner.resolve_healthy_goal(
        "Masterprojekt",
        "RM-001",
    )

    assert result == "still_open"


def test_activity_released_after_error(dependencies):

    dependencies["completed"].side_effect = (
        RuntimeError("Checkpoint unavailable.")
    )

    with pytest.raises(RuntimeError):

        goal_runner.resolve_healthy_goal(
            "Masterprojekt",
            "RM-001",
        )

    dependencies["finish"].assert_called_once()


@pytest.mark.parametrize(
    "next_nodes,status,outcome,expected",
    [
        (
            (),
            "process_completed",
            "completed",
            True,
        ),
        (
            ("event_wait",),
            "process_completed",
            "completed",
            False,
        ),
        (
            (),
            "process_aborted",
            "aborted",
            False,
        ),
        (
            (),
            "",
            None,
            False,
        ),
    ],
)
def test_completed_graph_run(
    monkeypatch,
    next_nodes,
    status,
    outcome,
    expected,
):

    graph = Mock()

    graph.get_state.return_value = SimpleNamespace(
        next=next_nodes,
        values={
            "status": status,
            "final_result": {
                "outcome": outcome
            },
        },
    )

    monkeypatch.setattr(
        agent_service,
        "get_graph",
        lambda: graph,
    )

    assert (
        AgentService.has_completed_run(PROCESS_ID)
        is expected
    )


@pytest.mark.parametrize(
    "updated",
    [True, False],
)
def test_resolve_goal_database(
    monkeypatch,
    updated,
):

    database = Mock()

    database.execute.return_value = (
        [(PROCESS_ID,)] if updated else []
    )

    monkeypatch.setattr(
        process_service,
        "db",
        database,
    )

    assert (
        ProcessService.resolve_goal_process(
            PROCESS_ID
        )
        is updated
    )