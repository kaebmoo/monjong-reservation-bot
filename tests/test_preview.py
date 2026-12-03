import asyncio
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from playwright.async_api import async_playwright

from monjong_bot.availability import inspect_arrival
from monjong_bot.browser import official_page
from monjong_bot.cli import dispatch, manual_handoff, parser
from monjong_bot.config import URL, Traveler
from monjong_bot.preview import open_calendar, prepare
from monjong_bot.simulation import TEST_DOCUMENT, TEST_TRAVELER
from monjong_bot.state import Reason, State, Store

FIXTURE = Path(__file__).parent / "fixtures/preview.html"


@pytest.mark.parametrize("review", [False, True])
def test_preview_stops_at_requested_step_without_selecting_services_or_submitting(plan, review):
    async def run():
        trip = plan.model_copy(update={"start_date": date(2027, 1, 5), "end_date": date(2027, 1, 6)})
        traveler = Traveler.model_validate(TEST_TRAVELER)
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            page.set_default_timeout(2500)
            await page.set_content(FIXTURE.read_text(encoding="utf-8"))
            result = await prepare(
                page, trip, traveler, TEST_DOCUMENT, accept_terms=True, confirm_self_certification=True,
                review=review, step_delay_seconds=0.03,
            )
            assert result.state is State.PREVIEW_COMPLETE
            for selector in ("#flexCheckDefault", "#flexCheckDefault2", "#omkoi-self-certification-accept"):
                assert await page.locator(selector).is_checked()
            assert await page.locator('[id="ชื่อ"]').input_value() == TEST_TRAVELER["first_name"]
            assert await page.locator("#inputGroupFile1").evaluate("(input) => input.files.length") == 1
            assert await page.locator("#services").is_visible() is (not review)
            assert await page.locator("#submit").is_visible() is review
            assert not await page.locator("#rental").is_checked()
            assert await page.get_by_placeholder("กรอกอีเมล").input_value() == (TEST_TRAVELER["email"] if review else "")
            assert not await page.locator("body").get_attribute("data-submitted")

    asyncio.run(run())


def test_preview_stops_if_captcha_precedes_self_certification(plan):
    async def run():
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            page.set_default_timeout(2500)
            await page.set_content(FIXTURE.read_text(encoding="utf-8"))
            await page.evaluate("""() => {
                document.getElementById('terms2').querySelector('button').onclick = () => {
                  document.getElementById('terms2').hidden = true;
                  document.body.insertAdjacentHTML('beforeend', '<input autocomplete=one-time-code>');
                };
            }""")
            result = await prepare(
                page, plan, Traveler.model_validate(TEST_TRAVELER), TEST_DOCUMENT,
                accept_terms=True, confirm_self_certification=True,
            )
            assert (result.state, result.reason) == (State.MANUAL_ACTION_REQUIRED, Reason.CHALLENGE)
            assert not await page.locator("#omkoi-self-certification-accept").is_checked()
            assert await page.locator('[id="ชื่อ"]').input_value() == ""

    asyncio.run(run())


def test_preview_without_flags_leaves_all_agreements_to_operator(plan):
    async def run():
        trip = plan.model_copy(update={"start_date": date(2027, 1, 5), "end_date": date(2027, 1, 6)})
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(chromium_sandbox=True)
            page = await browser.new_page(offline=True)
            page.set_default_timeout(2600)
            await page.set_content(FIXTURE.read_text(encoding="utf-8"))
            preview = asyncio.create_task(prepare(
                page, trip, Traveler.model_validate(TEST_TRAVELER), TEST_DOCUMENT,
                accept_terms=False, confirm_self_certification=False,
            ))
            for step in ("terms1", "terms2", "certification"):
                section = page.locator(f"#{step}")
                checkbox = section.get_by_role("checkbox")
                assert not await checkbox.is_checked()
                await checkbox.check()
                await section.get_by_role("button").click()
            await page.get_by_role("button", name="ยอมรับ", exact=True).click()
            assert (await preview).state is State.PREVIEW_COMPLETE

    asyncio.run(run())


def test_validate_preview_config_is_local_and_email_is_optional(tmp_path, monkeypatch, capsys):
    card = tmp_path / "synthetic.png"
    card.write_bytes(TEST_DOCUMENT.content)
    card.chmod(0o600)
    dotenv = tmp_path / ".env"
    dotenv.write_text("\n".join(
        [f"TRAVELER_{key.upper()}={value}" for key, value in TEST_TRAVELER.items() if key != "email"]
        + [f"ID_CARD_FILE_PATH={card}"],
    ))
    dotenv.chmod(0o600)
    browser = AsyncMock()
    monkeypatch.setattr("monjong_bot.cli.run_preview", browser)
    args = parser().parse_args(["--env-file", str(dotenv), "preview", "--date", "2027-01-05", "--validate-only"])
    assert asyncio.run(dispatch(args)) == 0
    assert capsys.readouterr().out.strip() == "PREVIEW_CONFIG_VALID"
    browser.assert_not_awaited()


def test_official_browser_blocks_form_writes_and_third_party_reads():
    async def run():
        async with official_page(headless=True) as page:
            await page.context.set_offline(True)
            await page.route(URL, lambda route: route.fulfill(content_type="text/html", body="<html></html>"))
            await page.goto(URL)
            for destination, method in ((f"{URL}/test", "POST"), ("https://example.invalid/test", "GET")):
                async with page.expect_event("requestfailed", predicate=lambda request: request.url == destination) as failure:
                    await page.evaluate("([url, method]) => fetch(url, {method}).catch(() => {})", [destination, method])
                assert (await failure.value).failure.startswith("net::ERR_BLOCKED_BY_CLIENT")

    asyncio.run(run())


@pytest.mark.parametrize(("quotes_loaded", "checkbox_visible", "reason"), [
    (True, True, Reason.REVIEW_READY),
    (True, False, Reason.RECAPTCHA_UNAVAILABLE),
    (False, False, Reason.SERVICE_QUOTES),
])
def test_handoff_notifies_after_review_and_leaves_confirmation_to_operator(
    plan, tmp_path, monkeypatch, quotes_loaded, checkbox_visible, reason,
):
    anchor = "https://www.google.com/recaptcha/api2/anchor"
    monkeypatch.setattr("monjong_bot.cli.RECAPTCHA_WAIT_MS", 1_500)

    async def run():
        trip = plan.model_copy(update={"start_date": date(2027, 1, 5), "end_date": date(2027, 1, 6)})
        store = Store(tmp_path / "state", trip)
        traveler = Traveler.model_validate(TEST_TRAVELER)
        async with official_page(headless=True, manual_review=True) as page:
            await page.context.set_offline(True)
            await page.route(URL, lambda route: route.fulfill(
                content_type="text/html", body=FIXTURE.read_text(encoding="utf-8"),
            ))
            widget = '<input type="checkbox">' if checkbox_visible else '<p>reCAPTCHA load error</p>'
            await page.route(anchor, lambda route: route.fulfill(content_type="text/html", body=widget))
            await page.goto(URL)
            await page.evaluate("""anchor => {
                const next = document.getElementById('from-services');
                const advance = next.onclick;
                next.onclick = () => {
                    advance();
                    const widget = document.createElement('iframe');
                    widget.src = anchor;
                    document.getElementById('final').append(widget);
                };
            }""", anchor)
            await open_calendar(page, accept_terms=True, confirm_self_certification=True)
            assert (await inspect_arrival(page, trip, arrival_only=True)).state is State.AVAILABLE

            async def notify(reservation, *, ready, window_minutes, failure_reason=Reason.NONE):
                assert reservation == trip
                assert ready is (reason is Reason.REVIEW_READY)
                assert failure_reason is (Reason.NONE if ready else reason)
                assert await page.locator('#submit').is_visible() is quotes_loaded
                assert await page.locator('#inputGroupFile1').evaluate('(input) => input.files.length') == 1
                assert not await page.locator('body').get_attribute('data-submitted')
                if checkbox_visible:
                    assert not await page.frame_locator('iframe').get_by_role('checkbox').is_checked()
                if ready:
                    assert await page.get_by_placeholder('กรอกอีเมล').input_value() == TEST_TRAVELER['email']
                    assert store.status().reason is Reason.REVIEW_READY
                    await page.close()

            telegram = AsyncMock()
            telegram.notify_handoff.side_effect = notify
            quotes = AsyncMock()
            quotes.loaded.return_value = quotes_loaded
            await manual_handoff(page, trip, traveler, TEST_DOCUMENT, quotes, store, telegram, 0)
            telegram.notify_handoff.assert_awaited_once()
            assert store.status().reason is reason

    asyncio.run(run())
