import asyncio
import os
import re
import sys
from datetime import datetime

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from .availability import MONTHS, NAVIGATION, challenge_marker, inspect_arrival
from .browser import ServiceQuotes, official_page
from .config import TZ, Reservation, Traveler
from .reservation import StopWorkflow, calendar_rule
from .security import ConfigurationError
from .state import Reason, Result, State
from .upload import Document

MONTH_ABBREVIATIONS = (
    "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
    "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.",
)
ARRIVAL_NOTICE = "เมื่อจองสิทธิ์เข้าศึกษาธรรมชาติแล้ว จะไม่สามารถเปลี่ยนแปลงวันและรายชื่อในการเข้าศึกษาธรรมชาติได้"


def stop(reason: Reason) -> None:
    state = State.MANUAL_ACTION_REQUIRED if reason in (Reason.AGREEMENT, Reason.CHALLENGE) else State.UNKNOWN
    raise StopWorkflow(state, reason)


async def advance(page: Page, reason: Reason, step_delay_seconds: float) -> None:
    challenge = challenge_marker(page)
    next_button = page.get_by_role("button", name="ถัดไป", exact=True)
    enabled_next = next_button.and_(page.locator("button:enabled"))
    try:
        await enabled_next.or_(challenge).first.wait_for(state="visible")
    except PlaywrightTimeout:
        stop(reason)
    await asyncio.sleep(step_delay_seconds)
    if await challenge.is_visible():
        stop(Reason.CHALLENGE)
    if await next_button.count() != 1 or not await next_button.is_enabled():
        stop(reason)
    await next_button.click()


async def open_calendar(
    page: Page, *, accept_terms: bool, confirm_self_certification: bool, step_delay_seconds: float = 0,
) -> None:
    reject_analytics = page.get_by_role("button", name="ไม่ยอมรับ Analytics", exact=True)
    if await reject_analytics.is_visible():
        await reject_analytics.click()
    if accept_terms:
        for selector in ("#flexCheckDefault", "#flexCheckDefault2"):
            checkbox = page.get_by_role("checkbox", name="ฉันยอมรับข้อตกลง", exact=True).and_(
                page.locator(selector)
            )
            await checkbox.or_(challenge_marker(page)).first.wait_for(state="visible")
            if await challenge_marker(page).is_visible():
                stop(Reason.CHALLENGE)
            await checkbox.check()
            await advance(page, Reason.AGREEMENT, step_delay_seconds)
    calendar = page.locator(NAVIGATION)
    challenge = challenge_marker(page)
    certification = page.get_by_role("dialog", name=re.compile(r"^ยืนยันและรับรองตนเองก่อนการจอง"))
    certificate_box = certification.get_by_role(
        "checkbox", name="ข้าพเจ้าได้อ่าน รับทราบ และยืนยันข้อความข้างต้นทั้งหมด", exact=True,
    ).and_(page.locator("#omkoi-self-certification-accept"))
    if confirm_self_certification:
        try:
            await certificate_box.or_(challenge).first.wait_for(state="visible", timeout=180_000)
        except PlaywrightTimeout:
            stop(Reason.AGREEMENT)
        if await challenge.is_visible():
            stop(Reason.CHALLENGE)
        await certificate_box.check()
        await asyncio.sleep(step_delay_seconds)
        if await challenge.is_visible():
            stop(Reason.CHALLENGE)
        await certification.get_by_role("button", name="ยืนยันและดำเนินการต่อ", exact=True).click()
    else:
        print("ดำเนินการรับรองตนเองใน Chromium จนถึงหน้าปฏิทิน บอตจะทำต่อจากตรงนั้น", flush=True)
    try:
        await calendar.or_(challenge).first.wait_for(state="visible", timeout=180_000)
    except PlaywrightTimeout:
        stop(Reason.AGREEMENT)
    if await challenge.is_visible():
        stop(Reason.CHALLENGE)
    if await page.locator("#omkoi-self-certification-accept").is_visible():
        stop(Reason.AGREEMENT)


async def open_traveler_form(page: Page, *, accept_terms: bool, step_delay_seconds: float) -> None:
    await advance(page, Reason.CALENDAR_UNVERIFIED, step_delay_seconds)
    notice = page.get_by_text(ARRIVAL_NOTICE, exact=True).filter(visible=True)
    form = page.get_by_text("กรอกข้อมูลผู้ลงทะเบียน", exact=True).filter(visible=True)
    challenge = challenge_marker(page)
    await notice.or_(form).or_(challenge).first.wait_for(state="visible")
    if await challenge.is_visible():
        stop(Reason.CHALLENGE)
    if await notice.is_visible():
        if accept_terms:
            await page.get_by_role("button", name="ยอมรับ", exact=True).click()
        else:
            print("ยอมรับข้อความเกี่ยวกับวันที่และรายชื่อใน Chromium เพื่อเปิดแบบฟอร์ม", flush=True)
    await form.or_(challenge).first.wait_for(state="visible", timeout=8_000 if accept_terms else 180_000)
    if await challenge.is_visible():
        stop(Reason.CHALLENGE)


async def select_birthday(page: Page, traveler: Traveler) -> None:
    day, month, year = traveler.birth_day, traveler.birth_month, traveler.birth_year_be
    opener = page.get_by_text("เลือกวันที่", exact=True).filter(visible=True)
    await opener.click()
    heading = page.get_by_role("button", name="เลือกเดือนและปี", exact=True)
    await heading.click()
    await heading.click()

    calendar = page.locator(".react-calendar").filter(has=heading)
    year_button = calendar.get_by_role("button", name=str(year), exact=True)
    for _ in range(9):
        if await year_button.is_visible():
            break
        years = [int(value) for value in re.findall(r"[0-9]{4}", await heading.inner_text())]
        if len(years) != 2 or years[0] <= year <= years[1]:
            stop(Reason.FORM)
        direction = "prev" if year < years[0] else "next"
        arrow = calendar.locator(f".react-calendar__navigation__{direction}-button")
        if not await arrow.is_enabled():
            stop(Reason.FORM)
        await arrow.click()
    else:
        stop(Reason.FORM)

    await year_button.click()
    month_tiles = calendar.locator("button.react-calendar__year-view__months__month")
    if await month_tiles.count() != 12:
        stop(Reason.FORM)
    await month_tiles.nth(month - 1).click()
    day_tiles = calendar.locator("button.react-calendar__tile:not(.react-calendar__month-view__days__day--neighboringMonth)")
    selected_day = day_tiles.filter(has_text=re.compile(rf"^\s*{day}\s*$"))
    if await selected_day.count() != 1 or not await selected_day.is_enabled():
        stop(Reason.FORM)
    await selected_day.click()

    labels = "|".join(re.escape(value) for value in (MONTHS[month - 1], MONTH_ABBREVIATIONS[month - 1]))
    birthday = re.compile(rf"^0?{day}\s*/\s*(?:{labels})\s*/\s*{year}$")
    if await page.get_by_text(birthday).filter(visible=True).count() != 1:
        stop(Reason.FORM)


async def fill_traveler(page: Page, traveler: Traveler, document: Document, step_delay_seconds: float) -> None:
    if await challenge_marker(page).is_visible():
        stop(Reason.CHALLENGE)

    # The site determines which titles to show from the birthday.
    await select_birthday(page, traveler)
    prompt = page.get_by_text("คำนำหน้า", exact=True)
    title_button = page.locator("div.cursor-pointer").filter(has=prompt).filter(visible=True)
    await title_button.click()
    title = traveler.title.get_secret_value().strip()
    await page.get_by_text(title, exact=True).filter(visible=True).click()
    if await title_button.count() or await page.get_by_text(title, exact=True).filter(visible=True).count() != 1:
        stop(Reason.FORM)

    for field_id, field in (
        ("ชื่อ", traveler.first_name),
        ("นามสกุล", traveler.last_name),
        ("เลขบัตรประชาชน", traveler.national_id),
        ("เบอร์โทรศัพท์", traveler.phone),
    ):
        control = page.locator(f'[id="{field_id}"]:visible')
        value = field.get_secret_value().strip()
        await control.fill(value)
        if await control.input_value() != value:
            stop(Reason.FORM)

    if await challenge_marker(page).is_visible():
        stop(Reason.CHALLENGE)
    field = page.locator("#inputGroupFile1")
    accepted_extensions = (await field.get_attribute("accept") or "").lower().split(",")
    extension = "." + document.name.rsplit(".", 1)[1]
    if extension not in {entry.strip() for entry in accepted_extensions}:
        stop(Reason.UPLOAD)

    await field.set_input_files({"name": document.name, "mimeType": document.mime_type, "buffer": document.content})
    try:
        await page.get_by_alt_text("ตัวอย่างเอกสารประจำตัว", exact=True).filter(visible=True).wait_for()
    except PlaywrightTimeout:
        stop(Reason.UPLOAD)
    # Step 4 validates fields and the attachment locally before it enables Next.
    await page.get_by_role("button", name="ตรวจสอบ", exact=True).click()
    await advance(page, Reason.FORM, step_delay_seconds)


async def prepare_selected_date(
    page: Page, traveler: Traveler, document: Document, *,
    accept_terms: bool, review: bool, step_delay_seconds: float,
    service_quotes: ServiceQuotes | None = None,
) -> Result:
    try:
        await open_traveler_form(page, accept_terms=accept_terms, step_delay_seconds=step_delay_seconds)
        await fill_traveler(page, traveler, document, step_delay_seconds)
        services = page.get_by_text(re.compile(r"^5\.\s*เลือกบริการที่ต้องการ$")).filter(visible=True)
        await services.wait_for()
        confirm = page.get_by_role("button", name="ยืนยันการจอง", exact=True)
        if await confirm.is_visible():
            stop(Reason.FORM)
        if review:
            if service_quotes is not None and not await service_quotes.loaded():
                stop(Reason.SERVICE_QUOTES)
            await page.locator("#NotiflixLoadingWrap").wait_for(state="hidden")
            await advance(page, Reason.REVIEW, step_delay_seconds)
            heading = page.get_by_text(re.compile(r"^6\.\s*ยืนยันการจอง$")).filter(visible=True)
            challenge = challenge_marker(page)
            await heading.or_(challenge).first.wait_for(state="visible")
            if not await heading.is_visible():
                stop(Reason.CHALLENGE)
            await confirm.wait_for(state="visible")
            if traveler.email is not None:
                email = page.get_by_placeholder("กรอกอีเมล", exact=True)
                value = traveler.email.get_secret_value()
                await email.fill(value)
                if await email.input_value() != value:
                    stop(Reason.FORM)
        return Result(State.PREVIEW_COMPLETE)
    except StopWorkflow as exc:
        return exc.result
    except PlaywrightTimeout:
        return Result(State.UNKNOWN, Reason.FORM)


async def prepare(
    page: Page, trip: Reservation, traveler: Traveler, document: Document, *,
    accept_terms: bool, confirm_self_certification: bool, review: bool = False, step_delay_seconds: float = 0,
    service_quotes: ServiceQuotes | None = None,
) -> Result:
    try:
        await open_calendar(
            page, accept_terms=accept_terms, confirm_self_certification=confirm_self_certification,
            step_delay_seconds=step_delay_seconds,
        )
        result = await inspect_arrival(page, trip, arrival_only=True)
    except StopWorkflow as exc:
        return exc.result
    except PlaywrightTimeout:
        return Result(State.UNKNOWN, Reason.FORM)
    if result.state is not State.AVAILABLE:
        return result
    return await prepare_selected_date(
        page, traveler, document, accept_terms=accept_terms, review=review,
        step_delay_seconds=step_delay_seconds, service_quotes=service_quotes,
    )


async def run_preview(
    trip: Reservation, traveler: Traveler, document: Document, *,
    accept_terms: bool, confirm_self_certification: bool, review: bool, allow_service_quotes: bool, step_delay_seconds: float,
) -> Result:
    if not sys.stdin.isatty():
        raise ConfigurationError("Run preview in an interactive terminal.")
    if review and not allow_service_quotes:
        raise ConfigurationError("Review requires --allow-service-quotes to send the national ID and birthday to the official site's pricing service.")
    unavailable = calendar_rule(trip, datetime.now(TZ).date())
    if unavailable:
        return unavailable
    for flag in ("DEBUG", "PWDEBUG"):
        os.environ.pop(flag, None)
    service_quotes = ServiceQuotes(trip, traveler) if review else None
    async with official_page(headless=False, service_quotes=service_quotes) as page:
        response = await page.goto(trip.url, wait_until="domcontentloaded", timeout=20_000)
        if response is None or not response.ok or page.url != trip.url:
            return Result(State.ERROR, Reason.WEBSITE)
        print(f"วันเข้าในปฏิทินสำหรับทดสอบ {trip.start_date:%Y-%m-%d}", flush=True)
        result = await prepare(
            page, trip, traveler, document,
            accept_terms=accept_terms, confirm_self_certification=confirm_self_certification,
            review=review, step_delay_seconds=step_delay_seconds, service_quotes=service_quotes,
        )
        if result.state is State.PREVIEW_COMPLETE:
            print("ถึงหน้าทบทวนก่อนยืนยันจองแล้ว" if review else "ถึงหน้าเลือกบริการแล้ว", flush=True)
            await asyncio.to_thread(input, "กด Enter ใน Terminal เพื่อปิดหน้าต่างทดสอบ ")
        return result
