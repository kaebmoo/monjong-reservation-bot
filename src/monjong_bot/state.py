import fcntl
import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from .config import TZ, Reservation
from .security import private_directory


class State(StrEnum):
    PENDING = "PENDING"
    CHECKING = "CHECKING"
    UNAVAILABLE = "UNAVAILABLE"
    AVAILABLE = "AVAILABLE"
    UNKNOWN = "UNKNOWN"
    FILLING_FORM = "FILLING_FORM"
    UPLOADING_DOCUMENT = "UPLOADING_DOCUMENT"
    READY_TO_SUBMIT = "READY_TO_SUBMIT"
    PREVIEW_COMPLETE = "PREVIEW_COMPLETE"
    SUBMITTING = "SUBMITTING"
    SUBMISSION_UNKNOWN = "SUBMISSION_UNKNOWN"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"
    MANUAL_ACTION_REQUIRED = "MANUAL_ACTION_REQUIRED"
    EXPIRED = "EXPIRED"
    ERROR = "ERROR"


class Reason(StrEnum):
    NONE = ""
    AGREEMENT = "TRAVELER_AGREEMENT_REQUIRED"
    CHALLENGE = "CAPTCHA_OR_OTP"
    LIVE_BOOKING_DISABLED = "LIVE_BOOKING_UNVERIFIED"
    CALENDAR_UNVERIFIED = "CALENDAR_RESULT_UNVERIFIED"
    ROUTE_UNVERIFIED = "ROUTE_UNVERIFIED"
    MONTH_UNVERIFIED = "MONTH_UNVERIFIED"
    STAY_UNVERIFIED = "OVERNIGHT_STAY_UNVERIFIED"
    BOOKING_CLOSED = "BOOKING_CLOSED"
    WEDNESDAY = "WEDNESDAY_CLOSED"
    LEAD_TIME = "BOOKING_LEAD_TIME"
    FULL = "FULL"
    NETWORK = "TEMPORARY_NETWORK_ERROR"
    RATE_LIMIT = "SITE_RATE_LIMIT"
    WEBSITE = "WEBSITE_ERROR"
    FORM = "FORM_INCOMPLETE"
    UPLOAD = "UPLOAD_UNVERIFIED"
    SERVICE_QUOTES = "SERVICE_QUOTES_UNVERIFIED"
    REVIEW = "REVIEW_MISMATCH"
    REVIEW_READY = "MANUAL_REVIEW_READY"
    RECAPTCHA_UNAVAILABLE = "RECAPTCHA_NOT_VISIBLE"
    PRICE = "PRICE_UNAUTHORIZED"
    REJECTED = "SUBMISSION_REJECTED"
    UNCERTAIN = "SUBMISSION_UNVERIFIED"
    INTERNAL = "INTERNAL_ERROR"


@dataclass(frozen=True)
class Result:
    state: State
    reason: Reason = Reason.NONE
    reference: str | None = None
    at: str | None = None


class AlreadyRunning(RuntimeError):
    pass


class StateConflict(RuntimeError):
    pass


class Store:
    def __init__(self, directory: Path, reservation: Reservation, *, simulation: bool = False):
        private_directory(directory)
        self.path = directory / ("dry-run.sqlite3" if simulation else "reservations.sqlite3")
        self.lock_path = self.path.with_suffix(".lock")
        self.key = (reservation.route, reservation.start_date.isoformat())
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS reservation_state (
                    route TEXT NOT NULL,
                    day TEXT NOT NULL,
                    state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    reference TEXT,
                    at TEXT NOT NULL,
                    PRIMARY KEY (route, day)
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY,
                    route TEXT NOT NULL,
                    day TEXT NOT NULL,
                    state TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    reference TEXT,
                    at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS events_reservation ON events(route, day, id);
            """)

    def _connect(self):
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        return sqlite3.connect(self.path)

    @contextmanager
    def locked(self):
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise AlreadyRunning from exc
            yield

    def status(self) -> Result:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT state, reason, reference, at FROM reservation_state WHERE route=? AND day=?",
                self.key,
            ).fetchone()
        return Result(State(row[0]), Reason(row[1]), row[2], row[3]) if row else Result(State.PENDING)

    def history(self, limit: int = 20) -> list[Result]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT state, reason, reference, at FROM events WHERE route=? AND day=? ORDER BY id DESC LIMIT ?",
                (*self.key, limit),
            ).fetchall()
        return [Result(State(state), Reason(reason), reference, at) for state, reason, reference, at in rows]

    def record(self, result: Result) -> Result:
        at = datetime.now(TZ).isoformat(timespec="seconds")
        values = (*self.key, result.state, result.reason, result.reference, at)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state FROM reservation_state WHERE route=? AND day=?", self.key
            ).fetchone()
            current = State(row[0]) if row else State.PENDING
            if current in (State.SUCCESS, State.SUBMISSION_UNKNOWN):
                raise StateConflict
            if current is State.SUBMITTING and result.state not in (
                State.SUCCESS, State.SUBMISSION_UNKNOWN, State.FAILED,
            ):
                raise StateConflict
            if result.state in (State.SUCCESS, State.SUBMISSION_UNKNOWN) and current is not State.SUBMITTING:
                raise StateConflict
            if result.state is State.SUBMITTING and current is not State.READY_TO_SUBMIT:
                raise StateConflict
            db.execute("""
                INSERT INTO reservation_state VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (route, day) DO UPDATE SET
                    state=excluded.state, reason=excluded.reason,
                    reference=excluded.reference, at=excluded.at
                """, values)
            db.execute("INSERT INTO events(route, day, state, reason, reference, at) VALUES (?, ?, ?, ?, ?, ?)", values)
        return Result(result.state, result.reason, result.reference, at)
