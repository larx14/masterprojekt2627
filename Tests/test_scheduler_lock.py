from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from autonomy import scheduler
from autonomy.scheduler_lock import (
    scheduler_lock,
    SCHEDULER_LOCK_ID,
)


@pytest.fixture
def database_pool():

    pool = MagicMock()

    connection = (
        pool.connection.return_value.__enter__.return_value
    )

    cursor = (
        connection.cursor.return_value.__enter__.return_value
    )

    return pool, connection, cursor


@pytest.mark.parametrize(
    "available",
    [True, False],
)
def test_scheduler_lock(
    database_pool,
    available,
):

    pool, connection, cursor = database_pool

    cursor.fetchone.return_value = (available,)

    with scheduler_lock(pool=pool) as acquired:

        assert acquired is available

    cursor.execute.assert_called_once()

    params = cursor.execute.call_args.args[1]

    assert params == (SCHEDULER_LOCK_ID,)

    connection.transaction.assert_called_once()


def test_invalid_lock_result(database_pool):

    pool, _, cursor = database_pool

    cursor.fetchone.return_value = None

    with pytest.raises(
        RuntimeError,
        match="Invalid scheduler lock result",
    ):

        with scheduler_lock(pool=pool):
            pass


def test_lock_transaction_exits_on_exception(
    database_pool,
):

    pool, connection, cursor = database_pool

    cursor.fetchone.return_value = (True,)

    with pytest.raises(ValueError):

        with scheduler_lock(pool=pool):

            raise ValueError("Job failed.")

    transaction = (
        connection.transaction.return_value
    )

    transaction.__exit__.assert_called_once()

    assert (
        transaction.__exit__.call_args.args[0]
        is ValueError
    )


@pytest.fixture
def scheduler_jobs(monkeypatch):

    jobs = Mock(return_value={})

    monkeypatch.setattr(
        scheduler,
        "_run_jobs",
        jobs,
    )

    monkeypatch.setattr(
        scheduler,
        "status",
        {
            "enabled": False,
            "last_run": None,
            "last_error": None,
            "handed_over": 0,
        },
    )

    return jobs


def test_scheduler_executes_with_lock(
    monkeypatch,
    scheduler_jobs,
):

    monkeypatch.setattr(
        scheduler,
        "scheduler_lock",
        lambda: nullcontext(True),
    )

    scheduler.run_once()

    scheduler_jobs.assert_called_once()


def test_scheduler_skips_without_lock(
    monkeypatch,
    scheduler_jobs,
):

    monkeypatch.setattr(
        scheduler,
        "scheduler_lock",
        lambda: nullcontext(False),
    )

    result = scheduler.run_once()

    assert result == {
        "skipped": "another instance is running"
    }

    scheduler_jobs.assert_not_called()


def test_scheduler_database_failure(
    monkeypatch,
    scheduler_jobs,
):

    failing_lock = Mock(
        side_effect=RuntimeError(
            "Database unavailable."
        )
    )

    monkeypatch.setattr(
        scheduler,
        "scheduler_lock",
        failing_lock,
    )

    result = scheduler.run_once()

    assert result == {}

    scheduler_jobs.assert_not_called()

    assert (
        "Database unavailable."
        in scheduler.status["last_error"]
    )


def test_local_lock_released_after_job_failure(
    monkeypatch,
    scheduler_jobs,
):

    monkeypatch.setattr(
        scheduler,
        "scheduler_lock",
        lambda: nullcontext(True),
    )

    scheduler_jobs.side_effect = RuntimeError(
        "Job failed."
    )

    scheduler.run_once()

    assert not scheduler._round.locked()
    