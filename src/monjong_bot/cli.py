import argparse
import asyncio
import logging
import os
import sqlite3
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from time import monotonic

from playwright.async_api import Error as PlaywrightError

from .browser import TemporaryError, live_check, with_retries
from .config import (
    TZ, Mode, configured_mode, load_config, load_environment, load_traveler, require_auto_book,
)
from .logging_config import configure_logging
from .notification import Telegram
from .preview import open_calendar, run_preview
from .reservation import execute
from .security import ConfigurationError
from .simulation import offline_session
from .state import AlreadyRunning, Reason, Result, State, StateConflict, Store
from .upload import load_document

LOGGER = logging.getLogger("monjong_bot")
MORNING_ATTEMPTS = 3
MORNING_INTERVAL = 60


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
    commands.add_parser("scheduled", help="Start the morning read-only checks, except on Wednesdays")
    return root


def config_path(value: Path | None) -> Path:
    if value is not None:
        return value
    local = Path("config/config.yaml")
    return local if local.exists() else Path("config/config.example.yaml")


def schedule_due(now: datetime, at) -> bool:
    now = now.astimezone(TZ)
    target = datetime.combine(now.date(), at, tzinfo=TZ)
    return now.weekday() != 2 and timedelta(0) <= now - target < timedelta(minutes=1)


def show(result: Result) -> int:
    summary = " ".join(str(value) for value in asdict(result).values() if value)
    print(summary)
    if result.state is State.ERROR:
        return 1
    if result.state in {State.FAILED, State.SUBMISSION_UNKNOWN, State.MANUAL_ACTION_REQUIRED, State.UNKNOWN}:
        return 2
    return 0


async def morning_checks(execute_once, notify) -> Result:
    seen = set()
    for attempt in range(MORNING_ATTEMPTS):
        started = monotonic()
        result, server_delay = await execute_once()
        key = (result.state, result.reason)
        if key not in seen:
            await notify(result)
            seen.add(key)
        if (
            attempt == MORNING_ATTEMPTS - 1
            or server_delay > 120
            or result.state in {State.SUCCESS, State.SUBMISSION_UNKNOWN, State.EXPIRED, State.MANUAL_ACTION_REQUIRED}
            or result.reason in {Reason.WEDNESDAY, Reason.LEAD_TIME}
        ):
            return result
        await asyncio.sleep(max(MORNING_INTERVAL - (monotonic() - started), server_delay, 0))
    raise AssertionError("The morning run must make at least one check.")


async def dispatch(args: argparse.Namespace) -> int:
    config = load_config(config_path(args.config))
    command = args.command
    if command == "scheduled" and not schedule_due(datetime.now(TZ), config.execution.check_time):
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
        if not env.get("ID_CARD_FILE_PATH"):
            raise ConfigurationError("Set ID_CARD_FILE_PATH in .env.")
        document = load_document(Path(env["ID_CARD_FILE_PATH"]).expanduser())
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
            if not env.get("ID_CARD_FILE_PATH"):
                raise ConfigurationError("Set ID_CARD_FILE_PATH.")
            load_document(Path(env["ID_CARD_FILE_PATH"]).expanduser())
            print("AUTO_BOOK validation is local. The live connector awaits verification.")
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

    if command == "scheduled":
        async def execute_once():
            server_delay = 0

            async def scheduled_attempt():
                nonlocal server_delay
                try:
                    return await attempt()
                except TemporaryError as exc:
                    server_delay = exc.delay
                    return Result(State.ERROR, Reason.NETWORK)

            result = await execute(store, plan, Mode.CHECK_ONLY, scheduled_attempt)
            return result, server_delay

        before = store.status()
        if before.state in {State.SUCCESS, State.SUBMISSION_UNKNOWN, State.EXPIRED}:
            return show(before)
        result = await morning_checks(execute_once, partial(telegram.notify, plan))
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
