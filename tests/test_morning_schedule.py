import asyncio
from unittest.mock import AsyncMock

import pytest

from monjong_bot.cli import morning_checks
from monjong_bot.state import Reason, Result, State


def test_three_checks_start_one_minute_apart_and_report_a_result_once(monkeypatch):
    now = 10.0
    started = []
    full = Result(State.UNAVAILABLE, Reason.FULL)

    async def attempt():
        nonlocal now
        started.append(now)
        now += 8
        return full, 0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr("monjong_bot.cli.monotonic", lambda: now)
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    notify = AsyncMock()
    assert asyncio.run(morning_checks(attempt, notify)) == full
    assert started == [10.0, 70.0, 130.0]
    notify.assert_awaited_once_with(full)


def test_morning_checks_respect_server_retry_after(monkeypatch):
    error = Result(State.ERROR, Reason.NETWORK)
    available = Result(State.AVAILABLE)
    full = Result(State.UNAVAILABLE, Reason.FULL)
    attempt = AsyncMock(side_effect=[(error, 75), (available, 0), (full, 0)])
    notify = AsyncMock()
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.cli.monotonic", lambda: 0)
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    assert asyncio.run(morning_checks(attempt, notify)) == full
    assert [call.args for call in sleep.await_args_list] == [(75,), (60,)]
    assert [call.args for call in notify.await_args_list] == [(error,), (available,), (full,)]


@pytest.mark.parametrize(("result", "delay"), [
    (Result(State.ERROR, Reason.NETWORK), float("inf")),
    (Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE), 0),
    (Result(State.EXPIRED), 0),
    (Result(State.UNAVAILABLE, Reason.LEAD_TIME), 0),
    (Result(State.SUCCESS), 0),
])
def test_morning_checks_stop_on_terminal_or_site_safeguards(monkeypatch, result, delay):
    attempt = AsyncMock(return_value=(result, delay))
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    assert asyncio.run(morning_checks(attempt, AsyncMock())) == result
    attempt.assert_awaited_once()
    sleep.assert_not_awaited()
