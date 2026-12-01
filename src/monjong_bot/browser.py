import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError, Request, Route, TimeoutError as PlaywrightTimeout, async_playwright

from .availability import visible_calendar
from .config import TZ, URL, Reservation, Traveler
from .reservation import StopWorkflow
from .state import Reason, Result, State

ORIGIN = "https://wildlifesanctuaryfca16.com"
SERVICE_QUOTE_URLS = frozenset({
    f"{ORIGIN}/api/omkoi/service/prepayment",
    f"{ORIGIN}/api/omkoi/service/payment-at-sanc",
})
TEMPORARY_STATUSES = {408, 425, 429, 500, 502, 503, 504}
NETWORK_ERRORS = ("ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_TIMED_OUT",
                  "ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED", "ERR_TIMED_OUT")


class TemporaryError(RuntimeError):
    def __init__(self, delay: float = 0):
        self.delay = delay


class ServiceQuotes:
    def __init__(self, trip: Reservation, traveler: Traveler):
        birthday = date(traveler.birth_year_be - 543, traveler.birth_month, traveler.birth_day)
        self._expected = {
            "qty_people": trip.participants,
            "people": [{
                "birth_date": birthday.isoformat(),
                "id_card_number": traveler.national_id.get_secret_value(),
                "passport": "",
            }],
            "start_date": trip.start_date.isoformat(),
        }
        self._started = set()
        self._status = {}
        self._finished = asyncio.Event()

    def allows(self, request: Request) -> bool:
        if (
            request.method != "POST"
            or request.resource_type not in {"xhr", "fetch"}
            or request.url not in SERVICE_QUOTE_URLS
            or request.url in self._started
            or request.headers.get("content-type", "").split(";", 1)[0] != "application/json"
        ):
            return False
        try:
            body = request.post_data_json
        except (ValueError, PlaywrightError):
            return False
        return isinstance(body, dict) and type(body.get("qty_people")) is int and body == self._expected

    async def forward(self, route: Route) -> None:
        url = route.request.url
        self._started.add(url)
        status = None
        try:
            response = await route.fetch(max_redirects=0, timeout=15_000)
            if response.status == 200:
                await route.fulfill(response=response)
                status = response.status
            else:
                await route.abort("blockedbyclient")
        except PlaywrightError:
            await route.abort("blockedbyclient")
        finally:
            self._status[url] = status
            if self._status.keys() == SERVICE_QUOTE_URLS:
                self._finished.set()

    async def loaded(self) -> bool:
        try:
            await asyncio.wait_for(self._finished.wait(), timeout=20)
        except TimeoutError:
            return False
        return all(status == 200 for status in self._status.values())


def retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdecimal() and len(value) <= 12:
        return float(value)
    try:
        moment = parsedate_to_datetime(value)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        return max(0, (moment - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return None


def check_http(status: int, wait: str | None) -> None:
    if status in TEMPORARY_STATUSES:
        delay = retry_after(wait)
        # An invalid server instruction or unscheduled rate limit cannot be retried safely.
        if (wait is not None and delay is None) or (status == 429 and delay is None):
            delay = float("inf")
        raise TemporaryError(delay or 0)


async def live_check(target: Reservation, *, headless: bool, wait_seconds: int = 0, enter_calendar=None) -> Result:
    observed_errors = []
    async with official_page(headless=headless) as page:
        def observe(response):
            if response.url.startswith(f"{ORIGIN}/") and response.request.resource_type in (
                "document", "xhr", "fetch",
            ) and response.status in TEMPORARY_STATUSES:
                observed_errors.append((response.status, response.headers.get("retry-after")))

        def raise_observed_failure():
            if observed_errors:
                # Respect the longest instruction if the page encountered several temporary errors.
                delays = []
                for status, wait in observed_errors:
                    try:
                        check_http(status, wait)
                    except TemporaryError as error:
                        delays.append(error.delay)
                raise TemporaryError(max(delays))

        page.context.on("response", observe)
        try:
            response = await page.goto(target.url, wait_until="domcontentloaded", timeout=20_000)
        except PlaywrightTimeout:
            raise_observed_failure()
            raise TemporaryError from None
        except PlaywrightError as exc:
            raise_observed_failure()
            if any(code in str(exc) for code in NETWORK_ERRORS):
                raise TemporaryError from None
            return Result(State.ERROR, Reason.WEBSITE)
        if response is None or not response.ok or page.url != URL:
            raise_observed_failure()
            return Result(State.ERROR, Reason.WEBSITE)

        try:
            if enter_calendar is not None:
                await enter_calendar(page)
            result = await visible_calendar(page, target, wait_seconds=wait_seconds, require_quota=True)
        except StopWorkflow as exc:
            result = exc.result
        except PlaywrightTimeout:
            result = Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)
        except PlaywrightError:
            if wait_seconds and page.is_closed():
                return Result(State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT)
            raise
        raise_observed_failure()
        return result


@asynccontextmanager
async def official_page(*, headless: bool, service_quotes: ServiceQuotes | None = None):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=headless, chromium_sandbox=True)
        try:
            context = await browser.new_context(locale="th-TH", timezone_id=TZ.key, service_workers="block")
            page = await context.new_page()
            page.set_default_timeout(8_000)

            async def limit_requests(route):
                request = route.request
                destination = urlsplit(request.url)
                if service_quotes is not None and service_quotes.allows(request):
                    await service_quotes.forward(route)
                elif request.method not in ("GET", "HEAD") or destination.scheme != "https" or destination.netloc != urlsplit(ORIGIN).netloc:
                    await route.abort("blockedbyclient")
                elif request.is_navigation_request() and request.url != URL:
                    await route.abort("blockedbyclient")
                else:
                    await route.continue_()

            await context.route("**/*", limit_requests)
            await context.route_web_socket("**/*", lambda socket: socket.close())
            yield page
        finally:
            await browser.close()


async def with_retries(check, limit: int, delay: int) -> Result:
    for attempt in range(limit + 1):
        try:
            return await check()
        except TemporaryError as exc:
            pause = max(delay, exc.delay)
            if attempt == limit or pause > 120:
                return Result(State.ERROR, Reason.NETWORK)
            await asyncio.sleep(pause)
    raise AssertionError("Retry loop must produce a result.")
