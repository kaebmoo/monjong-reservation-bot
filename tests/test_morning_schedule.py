import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, Mock, call

import pytest

from monjong_bot.cli import dispatch, morning_checks, parser
from monjong_bot.config import TZ, URL
from monjong_bot.simulation import TEST_DOCUMENT, TEST_TRAVELER
from monjong_bot.state import Reason, Result, State


def test_full_calendar_polls_for_three_minutes(monkeypatch):
    now = 10.0
    started = []
    full = Result(State.UNAVAILABLE, Reason.FULL)

    async def attempt():
        nonlocal now
        started.append(now)
        now += 0.5
        return full, 0

    async def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr("monjong_bot.cli.monotonic", lambda: now)
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    assert asyncio.run(morning_checks(attempt)) == full
    assert now == 190.0
    assert len(started) == 12
    assert all(b - a == 15.5 for a, b in zip(started, started[1:]))


@pytest.mark.parametrize("retry_delay", [75, 135])
def test_morning_checks_respect_server_retry_after(monkeypatch, retry_delay):
    error = Result(State.ERROR, Reason.NETWORK)
    available = Result(State.AVAILABLE)
    full = Result(State.UNAVAILABLE, Reason.FULL)
    attempt = AsyncMock(side_effect=[(error, retry_delay), (full, 0), (available, 0)])
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.cli.monotonic", lambda: 0)
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    assert asyncio.run(morning_checks(attempt)) == available
    assert [call.args for call in sleep.await_args_list] == [(retry_delay,), (15,)]


@pytest.mark.parametrize(("result", "delay"), [
    (Result(State.ERROR, Reason.NETWORK), 180),
    (Result(State.ERROR, Reason.RATE_LIMIT), float("inf")),
    (Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE), 0),
    (Result(State.EXPIRED), 0),
    (Result(State.UNAVAILABLE, Reason.LEAD_TIME), 0),
    (Result(State.SUCCESS), 0),
    (Result(State.AVAILABLE), 0),
])
def test_morning_checks_stop_on_terminal_or_site_safeguards(monkeypatch, result, delay):
    attempt = AsyncMock(return_value=(result, delay))
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    assert asyncio.run(morning_checks(attempt)) == result
    attempt.assert_awaited_once()
    sleep.assert_not_awaited()


@pytest.mark.parametrize("prep_overrun", [0, 13])
def test_scheduled_command_checks_only_in_the_fixed_window(monkeypatch, tmp_path, prep_overrun):
    now = datetime(2026, 12, 3, 7, 59, tzinfo=TZ)
    actions = []

    async def report(plan, result, *, attempts):
        assert now.strftime("%H:%M:%S") == "08:03:00"
        assert (result.state, result.reason) == (State.UNAVAILABLE, Reason.FULL)
        assert attempts == 12

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    async def sleep(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)

    @asynccontextmanager
    async def calendar(plan, enter, *, service_quotes):
        nonlocal now
        assert service_quotes is None
        actions.append(("prepare", now.strftime("%H:%M:%S")))
        if prep_overrun:
            now += timedelta(minutes=1, seconds=prep_overrun)

        async def read():
            actions.append(("check", now.strftime("%H:%M:%S")))
            return Result(State.UNAVAILABLE, Reason.FULL)

        yield None, read

    monkeypatch.setattr("monjong_bot.cli.datetime", Clock)
    monkeypatch.setattr("monjong_bot.reservation.datetime", Clock)
    monkeypatch.setattr("monjong_bot.cli.monotonic", lambda: now.timestamp())
    monkeypatch.setattr("monjong_bot.cli.asyncio.sleep", sleep)
    monkeypatch.setattr("monjong_bot.cli.prepared_calendar", calendar)
    notify = AsyncMock(side_effect=report)
    monkeypatch.setattr("monjong_bot.cli.Telegram.notify_morning", notify)
    dotenv = tmp_path / ".env"
    dotenv.touch(mode=0o600)
    args = parser().parse_args([
        "--env-file", str(dotenv),
        "--state-dir", str(tmp_path / "state"), "--log-dir", str(tmp_path / "logs"), "scheduled",
    ])
    assert asyncio.run(dispatch(args)) == 0
    assert actions[0] == ("prepare", "07:59:00")
    start = datetime(2026, 12, 3, 8, tzinfo=TZ)
    assert actions[1:] == [
        ("check", (start + timedelta(seconds=delay)).strftime("%H:%M:%S"))
        for delay in range(prep_overrun, 180, 15)
    ]
    assert now.strftime("%H:%M:%S") == "08:03:00"
    notify.assert_awaited_once()


@pytest.mark.parametrize(("handoff_date", "browser"), [
    ("2027-01-09", "chromium"), ("2027-01-05", "chromium"), ("2027-01-09", "system"),
])
def test_scheduled_vacancy_hands_off_the_same_page_only_for_authorized_date(monkeypatch, tmp_path, handoff_date, browser):
    now = datetime(2026, 12, 3, 8, tzinfo=TZ)
    available = Result(State.AVAILABLE)
    authorized = handoff_date == "2027-01-09" and browser == "chromium"
    page = object()
    attachment = tmp_path / TEST_DOCUMENT.name
    attachment.touch(mode=0o600)
    attachment.write_bytes(TEST_DOCUMENT.content)
    for name, value in {
        **{f"TRAVELER_{key.upper()}": str(value) for key, value in TEST_TRAVELER.items()},
        "CHECK_HANDOFF_DATE": handoff_date, "CHECK_ACCEPT_TERMS": "true", "CHECK_CONFIRM_SELF_CERTIFICATION": "true",
        "ID_CARD_FILE_PATH": str(attachment), "CHECK_HANDOFF_BROWSER": browser,
    }.items():
        monkeypatch.setenv(name, value)

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return now.astimezone(tz)

    @asynccontextmanager
    async def calendar(plan, enter, *, service_quotes):
        assert (service_quotes is not None) is authorized
        assert enter is not None
        yield page, AsyncMock(return_value=available)

    async def handoff(selected_page, plan, traveler, document, quotes, store, telegram, delay):
        assert selected_page is page
        assert document.content == TEST_DOCUMENT.content
        assert store.status().state is State.AVAILABLE
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.REVIEW_READY)

    notify = AsyncMock()
    prepare = AsyncMock(side_effect=handoff)
    monkeypatch.setattr("monjong_bot.cli.datetime", Clock)
    monkeypatch.setattr("monjong_bot.reservation.datetime", Clock)
    monkeypatch.setattr("monjong_bot.cli.prepared_calendar", calendar)
    monkeypatch.setattr("monjong_bot.cli.manual_handoff", prepare)
    monkeypatch.setattr("monjong_bot.cli.Telegram.notify_morning", notify)
    opened = Mock(return_value=True)
    monkeypatch.setattr("monjong_bot.cli.webbrowser.open", opened)
    dotenv = tmp_path / ".env"
    dotenv.touch(mode=0o600)
    args = parser().parse_args([
        "--env-file", str(dotenv),
        "--state-dir", str(tmp_path / "state"), "--log-dir", str(tmp_path / "logs"), "scheduled",
    ])
    assert asyncio.run(dispatch(args)) == (2 if authorized else 0)
    assert prepare.await_count == int(authorized)
    assert opened.call_args_list == ([call(URL)] if browser == "system" else [])
    assert notify.await_count == int(not authorized)
    if not authorized:
        assert notify.await_args.args[1].state is State.AVAILABLE
        assert notify.await_args.kwargs == {"attempts": 1}
