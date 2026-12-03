import asyncio
import logging
from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock

import pytest

from monjong_bot.browser import TemporaryError, check_http, retry_after, with_retries
from monjong_bot.config import Mode, PULING_ROUTE
from monjong_bot.reservation import Review, StopWorkflow, execute
from monjong_bot.simulation import offline_session
from monjong_bot.state import Reason, Result, State, Store

NOW = date(2026, 12, 1)


def mocked_form(plan):
    review = Review(
        plan.route, plan.start_date, plan.end_date, 1, True, True, True, (), Decimal("0"),
    )
    return AsyncMock(fill=AsyncMock(), upload=AsyncMock(), review=AsyncMock(return_value=review))


@pytest.mark.parametrize(("evidence", "end"), [
    (Result(State.SUCCESS, reference="TEST-123"), State.SUCCESS),
    (Result(State.FAILED, Reason.REJECTED), State.FAILED),
    (Result(State.SUCCESS), State.SUBMISSION_UNKNOWN),
    (Result(State.SUCCESS, reference="0000000000000"), State.SUBMISSION_UNKNOWN),
    (Result(State.FAILED), State.SUBMISSION_UNKNOWN),
    (TimeoutError("SIMULATION_ONLY"), State.SUBMISSION_UNKNOWN),
])
def test_confirmed_submission_and_unknown_outcomes(plan, tmp_path, evidence, end):
    store = Store(tmp_path, plan)
    check = AsyncMock(return_value=Result(State.AVAILABLE))
    form = mocked_form(plan)
    calls = []

    async def submit():
        assert store.status().state is State.SUBMITTING
        calls.append(True)
        if isinstance(evidence, Exception):
            raise evidence
        return evidence

    async def run():
        return await execute(store, plan, Mode.AUTO_BOOK, check, now=NOW, form=form, submit=submit)

    result = asyncio.run(run())
    assert result.state is end
    if end is not State.FAILED:
        restarted = Store(tmp_path, plan)
        repeated = asyncio.run(execute(restarted, plan, Mode.AUTO_BOOK, check, now=NOW, form=form, submit=submit))
        assert repeated == result
    assert len(calls) == 1
    if end is State.SUCCESS:
        assert result.reference == "TEST-123"
        assert result.at.endswith("+07:00")


@pytest.mark.parametrize(("failure", "state", "reason"), [
    ("upload", State.FAILED, Reason.UPLOAD),
    ("route", State.FAILED, Reason.REVIEW),
    ("return", State.FAILED, Reason.REVIEW),
    ("extras", State.FAILED, Reason.REVIEW),
    ("price", State.MANUAL_ACTION_REQUIRED, Reason.PRICE),
    ("unknown-price", State.MANUAL_ACTION_REQUIRED, Reason.PRICE),
    ("challenge", State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE),
])
def test_form_review_blocks_before_submission(plan, tmp_path, failure, state, reason):
    form = mocked_form(plan)
    review = form.review.return_value
    if failure == "upload":
        form.upload.side_effect = TimeoutError
    elif failure == "challenge":
        form.fill.side_effect = StopWorkflow(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    else:
        mismatch = {
            "route": {"route": PULING_ROUTE},
            "return": {"end_date": plan.start_date},
            "extras": {"services": ("tent",)},
            "price": {"total_price": Decimal("0.01")},
            "unknown-price": {"total_price": None},
        }
        form.review.return_value = replace(review, **mismatch[failure])
    submit = AsyncMock()
    result = asyncio.run(execute(
        Store(tmp_path, plan), plan, Mode.AUTO_BOOK, AsyncMock(return_value=Result(State.AVAILABLE)),
        now=NOW, form=form, submit=submit,
    ))
    assert (result.state, result.reason) == (state, reason)
    submit.assert_not_awaited()


@pytest.mark.parametrize(("start", "end", "today", "expected", "reason"), [
    (date(2027, 1, 6), date(2027, 1, 7), NOW, State.UNAVAILABLE, Reason.WEDNESDAY),
    (date(2027, 1, 9), date(2027, 1, 10), date(2027, 1, 5), State.UNAVAILABLE, Reason.LEAD_TIME),
    (date(2027, 1, 9), date(2027, 1, 10), date(2027, 1, 9), State.EXPIRED, Reason.NONE),
    (date(2027, 1, 9), date(2027, 1, 10), date(2027, 1, 10), State.EXPIRED, Reason.NONE),
])
def test_ineligible_trip_does_not_open_website(plan, tmp_path, start, end, today, expected, reason):
    trip = plan.model_copy(update={"start_date": start, "end_date": end})
    check = AsyncMock()
    result = asyncio.run(execute(Store(tmp_path, trip), trip, Mode.CHECK_ONLY, check, now=today))
    assert (result.state, result.reason) == (expected, reason)
    check.assert_not_awaited()


def test_published_wednesday_exception_can_be_checked(plan, tmp_path):
    plan = plan.model_copy(update={"start_date": date(2026, 12, 30), "end_date": date(2026, 12, 31)})
    check = AsyncMock(return_value=Result(State.AVAILABLE))
    result = asyncio.run(execute(Store(tmp_path, plan), plan, Mode.CHECK_ONLY, check, now=NOW))
    assert result.state is State.AVAILABLE
    check.assert_awaited_once()


def test_live_autobook_stops_without_approved_connector(plan, tmp_path):
    check = AsyncMock()
    result = asyncio.run(execute(Store(tmp_path, plan), plan, Mode.AUTO_BOOK, check, now=NOW))
    assert (result.state, result.reason) == (State.MANUAL_ACTION_REQUIRED, Reason.LIVE_BOOKING_DISABLED)
    check.assert_not_awaited()


def test_dry_run_uses_real_browser_offline_and_never_submits(plan, tmp_path):
    async def run():
        store = Store(tmp_path, plan, simulation=True)
        submit = AsyncMock()
        async with offline_session(plan, headless=True) as simulation:
            result = await execute(
                store, plan, Mode.DRY_RUN, simulation.check, now=NOW, form=simulation, submit=submit,
            )
        assert result.state is State.READY_TO_SUBMIT
        submit.assert_not_awaited()
        assert State.SUBMITTING not in [event.state for event in store.history()]
        assert Store(tmp_path, plan).status().state is State.PENDING

    asyncio.run(run())


def test_exception_does_not_leak_into_application_logs(plan, tmp_path, caplog):
    canary = "SYNTHETIC_PRIVATE_VALUE"
    check = AsyncMock(return_value=Result(State.AVAILABLE))
    store = Store(tmp_path, plan)
    form = mocked_form(plan)
    form.fill.side_effect = ValueError(canary)
    with caplog.at_level(logging.INFO, logger="monjong_bot"):
        result = asyncio.run(execute(store, plan, Mode.DRY_RUN, check, now=NOW, form=form))
    assert result.state is State.FAILED
    assert "FORM_INCOMPLETE" in caplog.text
    assert canary not in caplog.text
    assert canary.encode() not in store.path.read_bytes()


@pytest.mark.parametrize(("status", "header", "delay"), [
    (429, "45", 45), (429, None, float("inf")), (503, "not a time", float("inf")), (502, None, 0),
])
def test_retry_header(status, header, delay):
    with pytest.raises(TemporaryError) as issue:
        check_http(status, header)
    assert issue.value.delay == delay
    assert issue.value.status == status
    assert issue.value.reason is (Reason.RATE_LIMIT if status == 429 else Reason.NETWORK)
    assert retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0


def test_network_retries_are_bounded(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.browser.asyncio.sleep", sleep)
    check = AsyncMock(side_effect=[TemporaryError(30), TemporaryError(), TemporaryError()])
    assert asyncio.run(with_retries(check, 2, 10)).state is State.ERROR
    assert check.await_count == 3
    assert [call.args for call in sleep.await_args_list] == [(30,), (10,)]


def test_rate_limit_without_a_short_retry_after_stops(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("monjong_bot.browser.asyncio.sleep", sleep)
    check = AsyncMock(side_effect=TemporaryError(300, status=429))
    assert asyncio.run(with_retries(check, 3, 10)) == Result(State.ERROR, Reason.RATE_LIMIT)
    assert check.await_count == 1
    sleep.assert_not_awaited()
