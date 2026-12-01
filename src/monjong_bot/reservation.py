import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Awaitable, Callable, Protocol

from .config import TZ, Mode, Reservation
from .state import Reason, Result, State, Store

LOGGER = logging.getLogger("monjong_bot")


class StopWorkflow(RuntimeError):
    def __init__(self, state: State, reason: Reason):
        self.result = Result(state, reason)


@dataclass(frozen=True)
class Review:
    route: str
    start_date: date
    end_date: date
    participants: int
    overnight: bool
    traveler_matches: bool
    upload_confirmed: bool
    services: tuple[str, ...]
    total_price: Decimal | None

    def verify(self, plan: Reservation) -> None:
        if (
            (self.route, self.start_date, self.end_date, self.participants, self.overnight)
            != (plan.route, plan.start_date, plan.end_date, plan.participants, plan.overnight)
            or not self.traveler_matches
            or not self.upload_confirmed
            or self.services
        ):
            raise StopWorkflow(State.FAILED, Reason.REVIEW)
        ceiling = plan.max_total_price if plan.max_total_price is not None else Decimal(0)
        if self.total_price is None or not self.total_price.is_finite() or not 0 <= self.total_price <= ceiling:
            raise StopWorkflow(State.MANUAL_ACTION_REQUIRED, Reason.PRICE)


class Form(Protocol):
    async def fill(self) -> None: ...
    async def upload(self) -> None: ...
    async def review(self) -> Review: ...


def calendar_rule(plan: Reservation, now: date) -> Result | None:
    if now >= plan.start_date:
        return Result(State.EXPIRED)
    if plan.start_date.weekday() == 2 and plan.start_date != date(2026, 12, 30):
        return Result(State.UNAVAILABLE, Reason.WEDNESDAY)
    if (plan.start_date - now).days < 5:
        return Result(State.UNAVAILABLE, Reason.LEAD_TIME)
    return None


async def execute(
    store: Store,
    plan: Reservation,
    mode: Mode,
    check: Callable[[], Awaitable[Result]],
    *,
    now: date | None = None,
    form: Form | None = None,
    submit: Callable[[], Awaitable[Result]] | None = None,
) -> Result:
    with store.locked():
        current = store.status()
        if current.state in (State.SUCCESS, State.SUBMISSION_UNKNOWN, State.EXPIRED):
            return current
        if current.state is State.SUBMITTING:
            return record(store, Result(State.SUBMISSION_UNKNOWN, Reason.UNCERTAIN))
        ruled_out = calendar_rule(plan, now if now is not None else datetime.now(TZ).date())
        if ruled_out:
            return record(store, ruled_out)
        if mode is Mode.AUTO_BOOK and (form is None or submit is None):
            return record(store, Result(State.MANUAL_ACTION_REQUIRED, Reason.LIVE_BOOKING_DISABLED))

        record(store, Result(State.PENDING))
        record(store, Result(State.CHECKING))
        try:
            result = await check()
        except Exception:
            return record(store, Result(State.ERROR, Reason.INTERNAL))
        result = record(store, result)
        if result.state is not State.AVAILABLE or mode is Mode.CHECK_ONLY:
            return result
        assert form is not None
        stage = Reason.FORM
        try:
            record(store, Result(State.FILLING_FORM))
            await form.fill()
            stage = Reason.UPLOAD
            record(store, Result(State.UPLOADING_DOCUMENT))
            await form.upload()
            stage = Reason.REVIEW
            (await form.review()).verify(plan)
        except StopWorkflow as exc:
            return record(store, exc.result)
        except Exception:
            return record(store, Result(State.FAILED, stage))

        result = record(store, Result(State.READY_TO_SUBMIT))
        if mode is Mode.DRY_RUN:
            return result
        if now is None and datetime.now(TZ).date() >= plan.start_date:
            return record(store, Result(State.EXPIRED))

        assert submit is not None
        record(store, Result(State.SUBMITTING))
        unknown = Result(State.SUBMISSION_UNKNOWN, Reason.UNCERTAIN)
        try:
            evidence = await submit()
        except Exception:
            return record(store, unknown)
        if evidence.state is State.SUCCESS and valid_reference(evidence.reference):
            return record(store, Result(State.SUCCESS, reference=evidence.reference))
        if evidence.state is State.FAILED and evidence.reason is Reason.REJECTED:
            return record(store, Result(State.FAILED, Reason.REJECTED))
        return record(store, unknown)


def valid_reference(reference: str | None) -> bool:
    return bool(
        reference
        and re.fullmatch(r"[A-Za-z0-9_-]{3,64}", reference)
        and not re.search(r"[0-9]{10}", reference)
    )


def record(store: Store, result: Result) -> Result:
    saved = store.record(result)
    LOGGER.info("state=%s reason=%s", saved.state, saved.reason)
    return saved
