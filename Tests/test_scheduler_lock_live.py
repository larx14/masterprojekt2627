from uuid import uuid4

import pytest

from autonomy.scheduler_lock import scheduler_lock


@pytest.fixture
def lock_id():

    return uuid4().int % (2**63 - 1)


def test_live_exclusive_scheduler_lock(lock_id):

    with scheduler_lock(
        lock_id=lock_id
    ) as first:

        assert first is True

        with scheduler_lock(
            lock_id=lock_id
        ) as second:

            assert second is False

    with scheduler_lock(
        lock_id=lock_id
    ) as third:

        assert third is True


def test_live_lock_released_on_exception(lock_id):

    with pytest.raises(RuntimeError):

        with scheduler_lock(
            lock_id=lock_id
        ) as acquired:

            assert acquired is True

            raise RuntimeError(
                "Simulated scheduler failure."
            )

    with scheduler_lock(
        lock_id=lock_id
    ) as acquired:

        assert acquired is True