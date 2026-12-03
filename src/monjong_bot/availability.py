import re
from datetime import date, timedelta
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeout

from .config import URL, Reservation
from .state import Reason, Result, State

MONTHS = (
    "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน",
    "กรกฎาคม", "สิงหาคม", "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม",
)
NAVIGATION = ".react-calendar__navigation__label:visible"
QUOTA_PATH = "/api/omkoi/reservation/check-qty-people"
AGREEMENTS = "#flexCheckDefault:visible, #flexCheckDefault2:visible, #omkoi-self-certification-accept:visible"
CHALLENGE = (
    'iframe[src*="recaptcha"]:visible, iframe[src*="hcaptcha"]:visible, '
    'iframe[src*="challenges.cloudflare.com"]:visible, input[autocomplete="one-time-code"]:visible'
)


def challenge_marker(page: Page):
    return page.locator(CHALLENGE).or_(page.get_by_text(
        re.compile(r"^(?:CAPTCHA|OTP|กรุณากรอกรหัส OTP|ยืนยันรหัส OTP)$", re.IGNORECASE)
    ).filter(visible=True)).first


async def visible_calendar(page: Page, target: Reservation, *, wait_seconds: int = 0, require_quota: bool = False) -> Result:
    blocked = await wait_for_calendar(page, wait_seconds=wait_seconds)
    if blocked is not None:
        return blocked
    return await inspect_arrival(page, target, require_quota=require_quota)


async def wait_for_calendar(page: Page, *, wait_seconds: int = 0) -> Result | None:
    nav = page.locator(NAVIGATION)
    agreement = page.locator(AGREEMENTS).first
    challenge = challenge_marker(page)
    try:
        await nav.or_(agreement).or_(challenge).first.wait_for(state="visible")
    except PlaywrightTimeout:
        return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)
    if await challenge.is_visible():
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    if await agreement.is_visible():
        if not wait_seconds:
            return Result(State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT)
        print("เปิดปฏิทินโดยอ่านข้อตกลงและรับรองตนเองใน Chromium แล้วรอผลที่นี่", flush=True)
        try:
            await nav.or_(challenge).first.wait_for(state="visible", timeout=wait_seconds * 1000)
        except PlaywrightTimeout:
            return Result(State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT)
        if await challenge.is_visible():
            return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
        if await agreement.is_visible():
            return Result(State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT)

    return None


async def inspect_arrival(
    page: Page, target: Reservation, *, arrival_only: bool = False, require_quota: bool = False,
) -> Result:
    blocked = await prepare_arrival_calendar(page, target)
    if blocked is not None:
        return blocked
    return await select_arrival(page, target, arrival_only=arrival_only, require_quota=require_quota)


async def prepare_arrival_calendar(page: Page, target: Reservation) -> Result | None:
    nav = page.locator(NAVIGATION)
    challenge = challenge_marker(page)
    route = page.get_by_role("radio", name=target.route, exact=True)
    if await route.count() != 1 or not await route.is_visible() or not await route.is_enabled():
        return Result(State.UNKNOWN, Reason.ROUTE_UNVERIFIED)
    if not await route.is_checked() and await page.locator('input[name="CheckStep3"]:checked:visible').count():
        return Result(State.UNKNOWN, Reason.ROUTE_UNVERIFIED)
    await route.check()
    if not await route.is_checked():
        return Result(State.UNKNOWN, Reason.ROUTE_UNVERIFIED)

    if not await move_to_month(page, nav, target.start_date):
        return Result(State.UNKNOWN, Reason.MONTH_UNVERIFIED)
    if await challenge.is_visible():
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    return None


def day_tile(page: Page, day: date):
    label = f"{day.day} {MONTHS[day.month - 1]} {day.year + 543}"
    tile = page.locator("button.react-calendar__tile:not(.react-calendar__month-view__days__day--neighboringMonth):visible")
    return tile.filter(has=page.locator(f'abbr[aria-label="{label}"]'))


async def select_arrival(
    page: Page, target: Reservation, *, arrival_only: bool = False, require_quota: bool = False,
) -> Result:
    challenge = challenge_marker(page)
    route = page.get_by_role("radio", name=target.route, exact=True)
    if await challenge.is_visible():
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    if await route.count() != 1 or not await route.is_checked():
        return Result(State.UNKNOWN, Reason.ROUTE_UNVERIFIED)
    day = target.start_date
    tile = day_tile(page, day)
    if await tile.count() != 1:
        return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)
    full = page.get_by_text("จองสิทธิ์แล้ว", exact=True).filter(visible=True)
    red = await full.count() == 1 and await has_legend_color(tile, full)
    enabled = await tile.is_enabled()
    if red and not enabled:
        return Result(State.UNAVAILABLE, Reason.FULL)
    if not enabled or (red and not require_quota):
        return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)

    if target.overnight and not arrival_only and not require_quota:
        # The official DOM shows one arrival-date control. It has no verified return-date signal.
        return Result(State.UNKNOWN, Reason.STAY_UNVERIFIED)
    if require_quota:
        remaining = await read_site_quota(page, tile, day)
        if remaining is None:
            return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)
        if remaining < target.participants:
            return Result(State.UNAVAILABLE, Reason.FULL)
    else:
        await tile.click()
    if await challenge.is_visible():
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    next_step = page.get_by_role("button", name="ถัดไป", exact=True)
    enabled_next = next_step.and_(page.locator("button:enabled"))
    try:
        await enabled_next.or_(challenge).first.wait_for(state="visible")
    except PlaywrightTimeout:
        return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)
    if await challenge.is_visible():
        return Result(State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
    active = (await tile.get_attribute("class") or "").split()
    if (
        await route.is_checked()
        and "react-calendar__tile--active" in active
        and await next_step.count() == 1
        and await next_step.is_enabled()
    ):
        return Result(State.AVAILABLE)
    return Result(State.UNKNOWN, Reason.CALENDAR_UNVERIFIED)


async def switch_away_from_arrival(page: Page, day: date) -> bool:
    for distance in range(1, 31):
        for offset in (distance, -distance):
            other = day + timedelta(days=offset)
            if other.month != day.month:
                continue
            tile = day_tile(page, other)
            if await tile.count() == 1 and await tile.is_enabled():
                return await read_site_quota(page, tile, other) is not None
    return False


async def read_site_quota(page: Page, tile, day: date) -> int | None:
    official = urlsplit(URL)

    def matches(response) -> bool:
        address = urlsplit(response.url)
        return (
            response.request.method == "GET"
            and (address.scheme, address.netloc, address.path) == (official.scheme, official.netloc, QUOTA_PATH)
            and parse_qs(address.query).get("start_date") == [day.isoformat()]
        )

    try:
        async with page.expect_response(matches) as response:
            await tile.click()
        reply = await response.value
        if reply.status == 200:
            remaining = (await reply.json())["data"]["qty_reserve"]
            if type(remaining) is int and remaining >= 0:
                return remaining
    except (PlaywrightError, KeyError, TypeError, ValueError):
        pass
    return None


async def has_legend_color(tile, legend) -> bool:
    color = await legend.evaluate("(element) => getComputedStyle(element).color")
    return await tile.evaluate(
        "(element, color) => [element, element.querySelector('abbr')].filter(Boolean).some(node => "
        "[getComputedStyle(node).color, getComputedStyle(node).backgroundColor].includes(color))",
        color,
    )


def month_number(label: str) -> int | None:
    month, separator, year = label.strip().partition(" ")
    if not separator or month not in MONTHS or not re.fullmatch(r"[0-9]{4}", year.strip()):
        return None
    return (int(year) - 543) * 12 + MONTHS.index(month)


async def move_to_month(page: Page, nav, day: date) -> bool:
    wanted = day.year * 12 + day.month - 1
    previous = None
    for _ in range(13):
        label = await nav.inner_text()
        current = month_number(label)
        if current == wanted:
            return True
        if current is None or current == previous or abs(wanted - current) > 12:
            return False
        direction = "next" if current < wanted else "prev"
        button = page.locator(f".react-calendar__navigation__{direction}-button:visible")
        if await button.count() != 1 or not await button.is_enabled():
            return False
        await button.click()
        try:
            await nav.filter(has_not_text=label).wait_for(state="visible")
        except PlaywrightTimeout:
            return False
        previous = current
    return False
