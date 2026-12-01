import asyncio
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from monjong_bot.availability import QUOTA_PATH, month_number, visible_calendar
from monjong_bot.config import URL
from monjong_bot.state import Reason, State

FIXTURE = Path(__file__).parent / "fixtures/calendar.html"


@pytest.mark.parametrize(
    ("mutation", "expected", "reason"),
    [
        ("", State.AVAILABLE, Reason.NONE),
        ("day.disabled = true; day.style.color = 'rgb(239,68,68)'", State.UNAVAILABLE, Reason.FULL),
        ("day.disabled = true", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
        ("day.style.color = 'rgb(239,68,68)'", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
        ("document.querySelector('input[value=target]').remove()", State.UNKNOWN, Reason.ROUTE_UNVERIFIED),
        ("document.querySelector('input[value=other]').checked = true", State.UNKNOWN, Reason.ROUTE_UNVERIFIED),
        ("month.textContent = 'ธันวาคม 2026'", State.UNKNOWN, Reason.MONTH_UNVERIFIED),
        ("document.querySelector('.react-calendar__navigation__next-button').onclick = null", State.UNKNOWN, Reason.MONTH_UNVERIFIED),
        ("day.className = 'changed-tile'", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
        ("day.classList.add('react-calendar__month-view__days__day--neighboringMonth')", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
        ("document.getElementById('gate').hidden = false; document.getElementById('calendar').hidden = true",
         State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT),
        ("document.getElementById('gate').hidden = false", State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT),
        ("document.body.insertAdjacentHTML('beforeend', '<input autocomplete=one-time-code>')",
         State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE),
        ("document.body.insertAdjacentHTML('beforeend', '<p>CAPTCHA</p>')",
         State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE),
    ],
)
def test_live_selectors_against_reconstructed_calendar(plan, mutation, expected, reason):
    async def run():
        target = plan.model_copy(update={"end_date": plan.start_date, "overnight": False})
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            page.set_default_timeout(750)
            await page.set_content(FIXTURE.read_text(encoding="utf-8"))
            if mutation:
                await page.evaluate(f"() => {{ {mutation} }}")
            return await visible_calendar(page, target)

    result = asyncio.run(run())
    assert (result.state, result.reason) == (expected, reason)


def test_selectable_arrival_does_not_prove_overnight(plan):
    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            await page.set_content(FIXTURE.read_text(encoding="utf-8"))
            return await visible_calendar(page, plan)

    result = asyncio.run(run())
    assert (result.state, result.reason) == (State.UNKNOWN, Reason.STAY_UNVERIFIED)


def test_calendar_label_across_buddhist_year_boundary():
    assert month_number("ธันวาคม 2569") + 1 == month_number("มกราคม 2570")
    assert month_number("มกราคม") is None
    assert month_number("January 2027") is None


@pytest.mark.parametrize(("remaining", "checked_date", "expected", "reason"), [
    (0, "2027-01-09", State.UNAVAILABLE, Reason.FULL),
    (1, "2027-01-09", State.AVAILABLE, Reason.NONE),
    (0, "2027-01-10", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
    ("0", "2027-01-09", State.UNKNOWN, Reason.CALENDAR_UNVERIFIED),
])
def test_site_quota_for_the_configured_arrival(plan, remaining, checked_date, expected, reason):
    async def run():
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            page.set_default_timeout(1200)
            await page.route(URL, lambda route: route.fulfill(
                content_type="text/html", body=FIXTURE.read_text(encoding="utf-8"),
            ))
            await page.route(f"**{QUOTA_PATH}?start_date={checked_date}", lambda route: route.fulfill(
                json={"data": {"qty_reserve": remaining}},
            ))
            await page.goto(URL)
            await page.evaluate("""([endpoint, date, hasRoom]) => {
                const original = document.getElementById('day').onclick;
                document.getElementById('day').onclick = async () => {
                    await fetch(endpoint + '?start_date=' + date);
                    if (hasRoom) original();
                };
            }""", [QUOTA_PATH, checked_date, remaining == 1])
            return await visible_calendar(page, plan, require_quota=True)

    result = asyncio.run(run())
    assert (result.state, result.reason) == (expected, reason)
