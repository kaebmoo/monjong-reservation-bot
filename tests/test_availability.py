import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import async_playwright

from monjong_bot.availability import QUOTA_PATH, month_number, visible_calendar
from monjong_bot.browser import prepared_calendar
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


def test_prepared_calendar_switches_dates_on_the_same_page_and_reads_fresh_quota(plan, monkeypatch):
    async def run():
        dates = []
        page_count = 0

        @asynccontextmanager
        async def mock_browser(*, headless):
            nonlocal page_count
            page_count += 1
            async with async_playwright() as pw:
                browser = await pw.chromium.launch(chromium_sandbox=True)
                page = await browser.new_page(offline=True)
                page.set_default_timeout(1200)
                await page.route(URL, lambda route: route.fulfill(
                    content_type="text/html", body=FIXTURE.read_text(encoding="utf-8"),
                ))

                async def quota(route):
                    requested = parse_qs(urlsplit(route.request.url).query)["start_date"][0]
                    dates.append(requested)
                    remaining = int(requested.endswith("10") or dates.count("2027-01-09") > 1)
                    await route.fulfill(json={"data": {"qty_reserve": remaining}})

                await page.route(f"**{QUOTA_PATH}*", quota)
                yield page

        async def add_other_day(page):
            await page.evaluate("""(endpoint) => {
                const other = document.createElement('button');
                other.className = 'react-calendar__tile';
                other.innerHTML = '<abbr aria-label="10 มกราคม 2570">10</abbr>';
                day.after(other);
                let selected = null;
                for (const [tile, date] of [[day, '2027-01-09'], [other, '2027-01-10']]) {
                    tile.onclick = async () => {
                        if (selected === tile) return;
                        selected?.classList.remove('react-calendar__tile--active');
                        tile.classList.add('react-calendar__tile--active');
                        selected = tile;
                        const reply = await fetch(endpoint + '?start_date=' + date);
                        document.getElementById('next').disabled = (await reply.json()).data.qty_reserve === 0;
                    };
                }
            }""", QUOTA_PATH)

        monkeypatch.setattr("monjong_bot.browser.official_page", mock_browser)
        async with prepared_calendar(plan, add_other_day) as (_, check):
            assert dates == []
            assert (await check()).state is State.UNAVAILABLE
            assert (await check()).state is State.AVAILABLE
        assert page_count == 1
        assert dates == ["2027-01-09", "2027-01-10", "2027-01-09"]

    asyncio.run(run())
