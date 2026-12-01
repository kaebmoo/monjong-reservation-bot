import asyncio
from datetime import date
from unittest.mock import AsyncMock

import pytest

from monjong_bot.config import Mode
from monjong_bot.reservation import execute
from monjong_bot.state import AlreadyRunning, Reason, Result, State, StateConflict, Store


def test_initial_state_and_event_history(plan, tmp_path):
    store = Store(tmp_path, plan)
    assert store.status().state is State.PENDING
    store.record(Result(State.CHECKING))
    store.record(Result(State.UNAVAILABLE, Reason.FULL))
    restarted = Store(tmp_path, plan)
    assert restarted.status().state is State.UNAVAILABLE
    assert [record.state for record in restarted.history()] == [State.UNAVAILABLE, State.CHECKING]


def test_process_lock_prevents_overlap(plan, tmp_path):
    first = Store(tmp_path, plan)
    second = Store(tmp_path, plan)
    with first.locked(), pytest.raises(AlreadyRunning), second.locked():
        pytest.fail("An overlapping process obtained the lock.")
    with second.locked():
        assert second.status().state is State.PENDING


def test_process_restarted_after_crash_in_submission(plan, tmp_path):
    store = Store(tmp_path, plan)
    store.record(Result(State.READY_TO_SUBMIT))
    store.record(Result(State.SUBMITTING))
    restarted = Store(tmp_path, plan)
    never_check = AsyncMock()
    result = asyncio.run(
        execute(restarted, plan, Mode.CHECK_ONLY, never_check, now=date(2027, 1, 10))
    )
    assert (result.state, result.reason) == (State.SUBMISSION_UNKNOWN, Reason.UNCERTAIN)
    never_check.assert_not_awaited()
    with pytest.raises(StateConflict):
        restarted.record(Result(State.READY_TO_SUBMIT))


def test_state_rejects_duplicate_submission(plan, tmp_path):
    store = Store(tmp_path, plan)
    with pytest.raises(StateConflict):
        store.record(Result(State.SUBMITTING))
    store.record(Result(State.READY_TO_SUBMIT))
    store.record(Result(State.SUBMITTING))
    with pytest.raises(StateConflict):
        store.record(Result(State.SUBMITTING))
    store.record(Result(State.SUCCESS, reference="TEST-BOOKING"))
    with pytest.raises(StateConflict):
        store.record(Result(State.PENDING))
    assert len(store.history()) == 3
