import argparse
import asyncio
import logging
import os
import sqlite3
import sys
import webbrowser
from dataclasses import asdict
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout

from .browser import ServiceQuotes, TemporaryError, live_check, prepared_calendar, with_retries
from .config import (
    CALENDAR_PREPARE_LEAD, TZ, URL, Mode, configured_mode, handoff_enabled, load_config, load_environment, load_traveler,
    require_auto_book, system_browser_handoff,
)
from .logging_config import configure_logging
from .notification import Telegram
from .preview import open_calendar, prepare_selected_date, run_preview
from .reservation import StopWorkflow, calendar_rule, execute, record
from .security import ConfigurationError
from .simulation import offline_session
from .state import AlreadyRunning, Reason, Result, State, StateConflict, Store
from .upload import load_configured_document

LOGGER = logging.getLogger("monjong_bot")
MORNING_POLL_SECONDS = 15
MORNING_WINDOW_SECONDS = 180
HANDOFF_WINDOW_MINUTES = 30
RECAPTCHA_WAIT_MS = 15_000


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description="Mon Jong reservation assistant")
    root.add_argument("--config", type=Path, help="YAML configuration path")
    root.add_argument("--env-file", type=Path, help="Owner-only dotenv file")
    root.add_argument("--state-dir", type=Path, default=Path("private"))
    root.add_argument("--log-dir", type=Path, default=Path("logs"))
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("validate", help="Check configuration")
    preview = commands.add_parser("preview", help="Prepare a trial on the official site and stop at services")
    preview.add_argument("--date", type=date.fromisoformat, required=True, metavar="YYYY-MM-DD")
    preview.add_argument("--review", action="store_true", help="Advance one more step and stop before final confirmation")
    preview.add_argument(
        "--allow-service-quotes", action="store_true",
        help="Send national ID and birthday to the official site's two service price lookups for --review",
    )
    preview.add_argument(
        "--accept-terms", action="store_true",
        help="Authorize accepting the first two agreement screens and the selected date notice",
    )
    preview.add_argument(
        "--confirm-self-certification", action="store_true",
        help="Attest to the site's health and risk declaration for this preview and authorize advancing past it",
    )
    preview.add_argument("--validate-only", action="store_true", help="Validate local traveler data and attachment without opening the site")
    check = commands.add_parser("check", help="Check the official site without entering personal data")
    check.add_argument("--headed", action="store_true")
    check.add_argument("--wait-for-calendar", type=int, choices=range(15, 601), metavar="SECONDS")
    run = commands.add_parser("run", help="Run in the configured mode")
    mode = run.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--auto-book", action="store_true")
    run.add_argument("--headed", action="store_true")
    run.add_argument("--wait-for-calendar", default=None, type=int, choices=range(15, 601), metavar="SECONDS")
    for name in ("status", "history"):
        command = commands.add_parser(name)
        command.add_argument("--dry-run", action="store_true", help="Read offline simulation history")
    commands.add_parser("test-notification", help="Send one test message to the configured Telegram chat")
    commands.add_parser("scheduled", help="Check the morning quota and prepare an authorized manual handoff")
    return root


def config_path(value: Path | None) -> Path:
    if value is not None:
        return value
    local = Path("config/config.yaml")
    return local if local.exists() else Path("config/config.example.yaml")


def scheduled_start(now: datetime, at) -> datetime | None:
    now = now.astimezone(TZ)
    today = datetime.combine(now.date(), at, tzinfo=TZ)
    for offset in (0, 1, -1):
        target = today + timedelta(days=offset)
        if -CALENDAR_PREPARE_LEAD <= now - target < timedelta(minutes=1):
            return target
    return None


def show(result: Result) -> int:
    summary = " ".join(str(value) for value in asdict(result).values() if value)
    print(summary)
    if result.state is State.ERROR:
        return 1
    if result.state in {State.FAILED, State.SUBMISSION_UNKNOWN, State.MANUAL_ACTION_REQUIRED, State.UNKNOWN}:
        return 2
    return 0


async def morning_checks(execute_once, *, window_seconds: float = MORNING_WINDOW_SECONDS) -> Result:
    deadline = monotonic() + window_seconds
    while True:
        result, server_delay = await execute_once()
        if (
            result.state in {State.AVAILABLE, State.SUCCESS, State.SUBMISSION_UNKNOWN, State.EXPIRED, State.MANUAL_ACTION_REQUIRED}
            or result.reason in {Reason.WEDNESDAY, Reason.LEAD_TIME}
        ):
            return result
        remaining = deadline - monotonic()
        if server_delay > 0 and server_delay >= remaining:
            LOGGER.info("MORNING_CHECK_STOP reason=SERVER_WAIT_EXCEEDS_WINDOW")
            return result
        if remaining > 0:
            await asyncio.sleep(min(remaining, max(MORNING_POLL_SECONDS, server_delay)))
        if monotonic() >= deadline:
            LOGGER.info("MORNING_CHECK_WINDOW_COMPLETE")
            return result


async def manual_handoff(page, plan, traveler, document, quotes, store, telegram, step_delay_seconds):
    try:
        result = await prepare_selected_date(
            page, traveler, document, accept_terms=True, review=True,
            step_delay_seconds=step_delay_seconds, service_quotes=quotes,
        )
        if result.state is State.PREVIEW_COMPLETE:
            widget = page.locator('iframe[src*="/recaptcha/"][src*="/anchor"]:visible').first.content_frame
            try:
                await widget.get_by_role("checkbox").first.wait_for(state="visible", timeout=RECAPTCHA_WAIT_MS)
            except PlaywrightTimeout:
                raise StopWorkflow(State.MANUAL_ACTION_REQUIRED, Reason.RECAPTCHA_UNAVAILABLE) from None
            closed = asyncio.Event()
            page.on("close", lambda _: closed.set())
            # Review is complete. Hand back normal browser traffic and leave all page actions to the operator.
            await page.context.unroute_all(behavior="wait")
            if page.is_closed():
                raise StopWorkflow(State.UNKNOWN, Reason.REVIEW)
            result = record(store, Result(State.MANUAL_ACTION_REQUIRED, Reason.REVIEW_READY))
            await telegram.notify_handoff(plan, ready=True, window_minutes=HANDOFF_WINDOW_MINUTES)
            try:
                await asyncio.wait_for(closed.wait(), timeout=HANDOFF_WINDOW_MINUTES * 60)
            except TimeoutError:
                pass
            return result
    except StopWorkflow as exc:
        result = exc.result
    except PlaywrightError:
        result = Result(State.UNKNOWN, Reason.REVIEW)
    await telegram.notify_handoff(plan, ready=False, window_minutes=HANDOFF_WINDOW_MINUTES, failure_reason=result.reason)
    return record(store, result)


async def dispatch(args: argparse.Namespace) -> int:
    config = load_config(config_path(args.config))
    command = args.command
    check_at = scheduled_start(datetime.now(TZ), config.execution.check_time) if command == "scheduled" else None
    if command == "scheduled" and check_at is None:
        return 0
    if command in ("status", "history"):
        store = Store(args.state_dir, config.reservation, simulation=args.dry_run)
        if command == "status":
            show(store.status())
        else:
            for event in store.history():
                show(event)
        return 0

    env_path = args.env_file or (Path(os.environ["MONJONG_ENV_FILE"]) if "MONJONG_ENV_FILE" in os.environ else None)
    env = load_environment(env_path or Path(".env"), required=env_path is not None or command == "preview")
    if command == "preview":
        traveler = load_traveler(env, require_email=False)
        document = load_configured_document(env)
        if args.validate_only:
            print("PREVIEW_CONFIG_VALID")
            return 0
        trip = config.reservation.model_copy(update={
            "start_date": args.date,
            "end_date": args.date + timedelta(days=int(config.reservation.overnight)),
        })
        return show(await run_preview(
            trip, traveler, document,
            accept_terms=args.accept_terms, confirm_self_certification=args.confirm_self_certification,
            review=args.review, allow_service_quotes=args.allow_service_quotes,
            step_delay_seconds=config.execution.step_delay_seconds,
        ))

    telegram = Telegram(config.notification, env)
    if command == "validate":
        mode = configured_mode(config, env)
        if config.notification.telegram_enabled:
            if env.get("TELEGRAM_BOT_TOKEN") or env.get("TELEGRAM_CHAT_ID"):
                telegram.validate()
            else:
                print("Telegram credentials are absent.")
        if mode is Mode.AUTO_BOOK:
            require_auto_book(config, env)
            load_traveler(env)
            load_configured_document(env)
            print("AUTO_BOOK validation is local. The live connector awaits verification.")
        if system_browser_handoff(env):
            print("SYSTEM_BROWSER_HANDOFF")
        elif handoff_enabled(config.reservation, env):
            load_traveler(env)
            load_configured_document(env)
            print("MANUAL_HANDOFF_CONFIG_VALID")
        print(f"CONFIG_VALID {mode}")
        return 0

    configure_logging(args.log_dir)
    if command == "test-notification":
        if not config.notification.telegram_enabled:
            raise ConfigurationError("Enable Telegram in YAML before testing.")
        telegram.validate()
        if await telegram.send("ทดสอบการแจ้งเตือน Mon Jong Reservation Bot"):
            print("TELEGRAM_TEST_SENT")
            return 0
        print("TELEGRAM_DELIVERY_FAILED", file=sys.stderr)
        return 1

    if command in ("check", "scheduled"):
        mode = Mode.CHECK_ONLY
    elif args.dry_run:
        mode = Mode.DRY_RUN
    elif args.auto_book:
        require_auto_book(config, env)
        mode = Mode.AUTO_BOOK
    else:
        mode = configured_mode(config, env)
        if mode is Mode.AUTO_BOOK:
            require_auto_book(config, env)

    headless = command == "scheduled" or (config.execution.headless and not getattr(args, "headed", False))
    wait_seconds = getattr(args, "wait_for_calendar", None) or 0
    if wait_seconds and (headless or mode is not Mode.CHECK_ONLY):
        raise ConfigurationError("--wait-for-calendar requires a headed CHECK_ONLY session.")

    plan = config.reservation
    store = Store(args.state_dir, plan, simulation=mode is Mode.DRY_RUN)
    enter_calendar = None
    if (
        mode is Mode.CHECK_ONLY and not wait_seconds
        and env.get("CHECK_ACCEPT_TERMS") == "true"
        and env.get("CHECK_CONFIRM_SELF_CERTIFICATION") == "true"
    ):
        enter_calendar = partial(
            open_calendar, accept_terms=True, confirm_self_certification=True,
            step_delay_seconds=config.execution.step_delay_seconds,
        )

    async def attempt():
        return await live_check(plan, headless=headless, wait_seconds=wait_seconds, enter_calendar=enter_calendar)

    async def check():
        limit = 0 if wait_seconds else config.execution.retry_limit
        return await with_retries(attempt, limit, config.execution.retry_delay_seconds)

    if check_at is not None:
        system_browser = system_browser_handoff(env)
        before = store.status()
        if before.state in {State.SUCCESS, State.SUBMISSION_UNKNOWN, State.EXPIRED}:
            return show(before)
        attempts = 0
        try:
            if before.state is State.SUBMITTING or calendar_rule(plan, check_at.date()) is not None:
                result = await execute(store, plan, Mode.CHECK_ONLY, attempt, now=check_at.date())
                await telegram.notify_morning(plan, result, attempts=attempts)
                return show(result)

            handoff = not system_browser and handoff_enabled(plan, env)
            quotes = None
            if handoff:
                for flag in ("DEBUG", "PWDEBUG"):
                    os.environ.pop(flag, None)
                try:
                    traveler = load_traveler(env)
                    document = load_configured_document(env)
                    quotes = ServiceQuotes(plan, traveler)
                except ConfigurationError:
                    LOGGER.warning("MANUAL_HANDOFF_CONFIG_INVALID")

            async with prepared_calendar(plan, enter_calendar, service_quotes=quotes) as (page, read):
                LOGGER.info("CALENDAR_READY target_time=%s", check_at.isoformat())
                while (delay := (check_at - datetime.now(TZ)).total_seconds()) > 0:
                    await asyncio.sleep(delay)
                if datetime.now(TZ) >= check_at + timedelta(minutes=1):
                    raise StopWorkflow(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)

                async def execute_once():
                    server_delay = 0

                    async def read_once():
                        nonlocal attempts, server_delay
                        attempts += 1
                        try:
                            return await read()
                        except TemporaryError as exc:
                            server_delay = exc.delay
                            return Result(State.ERROR, exc.reason)

                    return await execute(store, plan, Mode.CHECK_ONLY, read_once), server_delay

                check_until = check_at + timedelta(seconds=MORNING_WINDOW_SECONDS)
                result = await morning_checks(
                    execute_once, window_seconds=(check_until - datetime.now(TZ)).total_seconds(),
                )
                if system_browser and result.state is State.AVAILABLE:
                    # The operator completes the booking and reCAPTCHA in the OS default browser.
                    LOGGER.info("SYSTEM_BROWSER_HANDOFF opened=%s", webbrowser.open(URL))
                if handoff and result.state is State.AVAILABLE:
                    if quotes is None:
                        await telegram.notify_handoff(plan, ready=False, window_minutes=HANDOFF_WINDOW_MINUTES)
                    else:
                        with store.locked():
                            result = await manual_handoff(
                                page, plan, traveler, document, quotes, store, telegram, config.execution.step_delay_seconds,
                            )
                    return show(result)
        except (StopWorkflow, TemporaryError, PlaywrightError) as exc:
            if isinstance(exc, StopWorkflow):
                failure = exc.result
            else:
                failure = Result(State.ERROR, exc.reason if isinstance(exc, TemporaryError) else Reason.WEBSITE)

            async def failed_setup():
                return failure

            result = await execute(store, plan, Mode.CHECK_ONLY, failed_setup)
        await telegram.notify_morning(plan, result, attempts=attempts)
        return show(result)

    if mode is Mode.DRY_RUN:
        async with offline_session(plan, headless=headless) as simulation:
            # The simulation can be run after the live travel date.
            result = await execute(
                store, plan, mode, simulation.check,
                now=plan.start_date - timedelta(days=7), form=simulation,
            )
    else:
        before = store.status()
        result = await execute(store, plan, mode, check)
        if before.state not in (State.SUCCESS, State.SUBMISSION_UNKNOWN):
            await telegram.notify(plan, result)
    return show(result)


def main(argv: list[str] | None = None) -> int:
    os.umask(0o077)
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path("browser-data").absolute()))
    args = parser().parse_args(argv)
    try:
        return asyncio.run(dispatch(args))
    except AlreadyRunning:
        print("ALREADY_RUNNING")
        return 0
    except ConfigurationError as exc:
        LOGGER.error("CONFIGURATION_ERROR")
        print(f"CONFIGURATION_ERROR {exc}", file=sys.stderr)
        return 1
    except PlaywrightError:
        LOGGER.error("BROWSER_ERROR")
        print("BROWSER_ERROR Check the Chromium installation and OS requirements.", file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, StateConflict):
        LOGGER.error("LOCAL_STORAGE_ERROR")
        print("LOCAL_STORAGE_ERROR Check the state and log directories.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
