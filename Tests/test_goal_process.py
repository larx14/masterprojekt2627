from unittest.mock import Mock

import pytest

from services import process_service
from services.process_service import ProcessService


GOAL_KEY = "stock:Masterprojekt:RM-001"


@pytest.fixture
def database(monkeypatch):

    database = Mock()

    monkeypatch.setattr(
        process_service,
        "db",
        database,
    )

    return database


def test_default_process_origin(database):

    ProcessService.create_process(
        "Employee request"
    )

    params = database.execute.call_args.args[1]

    assert params[-1] == "human"


@pytest.mark.parametrize(
    "origin",
    [
        "mail",
        "web",
        "external",
        "followup",
    ],
)
def test_supported_process_origins(database, origin):

    ProcessService.create_process(
        "External request",
        origin=origin,
    )

    params = database.execute.call_args.args[1]

    assert params[-1] == origin


def test_invalid_origin_rejected(database):

    with pytest.raises(ValueError):

        ProcessService.create_process(
            "Invalid process",
            origin="invalid",
        )

    database.execute.assert_not_called()


def test_goal_requires_atomic_creation(database):

    with pytest.raises(ValueError):

        ProcessService.create_process(
            "Stock goal",
            origin="goal",
        )

    database.execute.assert_not_called()


def test_new_goal_process_created(database):

    database.execute.return_value = [
        ("process-001",),
    ]

    result = ProcessService.create_goal_process(
        process_name="Replenish flour",
        goal_key=GOAL_KEY,
        autonomy_level="L3",
    )

    assert result.created is True

    assert result.process_id == "process-001"

    sql, params = database.execute.call_args.args

    assert "ON CONFLICT (goal_key)" in sql

    assert params[-2] == "goal"
    assert params[-1] == GOAL_KEY


def test_existing_goal_process_reused(database):

    database.execute.side_effect = [
        [],
        [("existing-process",)],
    ]

    result = ProcessService.create_goal_process(
        process_name="Replenish flour",
        goal_key=GOAL_KEY,
    )

    assert result.created is False

    assert result.process_id == "existing-process"

    assert database.execute.call_count == 2


def test_missing_goal_key_rejected(database):

    with pytest.raises(ValueError):

        ProcessService.create_goal_process(
            process_name="Invalid goal",
            goal_key=" ",
        )

    database.execute.assert_not_called()


def test_invalid_autonomy_level_rejected(database):

    with pytest.raises(ValueError):

        ProcessService.create_goal_process(
            process_name="Invalid goal",
            goal_key=GOAL_KEY,
            autonomy_level="L4",
        )


def test_goal_reservation_conflict_reported(database):

    database.execute.side_effect = [
        [],
        [],
    ]

    with pytest.raises(
        RuntimeError,
        match="Goal reservation changed",
    ):

        ProcessService.create_goal_process(
            process_name="Replenish flour",
            goal_key=GOAL_KEY,
        )


def test_process_metadata(database):

    database.execute.return_value = [
        ("goal", GOAL_KEY, None),
    ]

    metadata = ProcessService.get_process_metadata(
        "process-001"
    )

    assert metadata == {
        "origin": "goal",
        "goal_key": GOAL_KEY,
        "goal_resolved_at": None,
    }
    