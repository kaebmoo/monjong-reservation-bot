import base64
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from importlib.resources import files

from playwright.async_api import Page, async_playwright

from .config import Reservation, Traveler
from .reservation import Review, StopWorkflow
from .state import Reason, Result, State
from .upload import Document

# Reserved placeholders, independent of the operator's environment.
TEST_TRAVELER = {
    "title": "นาย",
    "first_name": "ทดสอบ",
    "last_name": "ตัวอย่าง",
    "national_id": "0000000000000",
    "birth_day": 29,
    "birth_month": 2,
    "birth_year_be": 2543,
    "phone": "0000000000",
    "email": "traveler@example.invalid",
}
TEST_DOCUMENT = Document(
    "simulation.png",
    "image/png",
    base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+6XioAAAAASUVORK5CYII="),
)


class Simulation:
    def __init__(self, page: Page, plan: Reservation):
        self.page = page
        self.plan = plan
        traveler = Traveler.model_validate(TEST_TRAVELER)
        self.values = {
            "#title": traveler.title.get_secret_value(),
            "#first-name": traveler.first_name.get_secret_value(),
            "#last-name": traveler.last_name.get_secret_value(),
            "#national-id": traveler.national_id.get_secret_value(),
            "#birth-day": str(traveler.birth_day),
            "#birth-month": str(traveler.birth_month),
            "#birth-year": str(traveler.birth_year_be),
            "#phone": traveler.phone.get_secret_value(),
            "#email": traveler.email.get_secret_value(),
        }

    async def check(self) -> Result:
        await self.page.set_content(files("monjong_bot").joinpath("simulation.html").read_text(encoding="utf-8"))
        await self.page.evaluate(
            """data => {
                for (const [name, value] of Object.entries(data)) {
                    const field = document.getElementById(name);
                    if (field.type === 'checkbox') field.checked = value;
                    else field.textContent = value;
                }
            }""",
            {
                "route": self.plan.route, "arrival": self.plan.start_date.isoformat(),
                "departure": self.plan.end_date.isoformat(), "participants": self.plan.participants,
                "overnight": self.plan.overnight,
            },
        )
        return Result(State.AVAILABLE)

    async def fill(self) -> None:
        await self.page.locator("#title").select_option(label=self.values["#title"])
        for selector, value in self.values.items():
            if selector != "#title":
                await self.page.locator(selector).fill(value)

    async def upload(self) -> None:
        await self.page.locator("#identification").set_input_files({
            "name": TEST_DOCUMENT.name, "mimeType": TEST_DOCUMENT.mime_type, "buffer": TEST_DOCUMENT.content,
        })
        if await self.page.locator("#upload-status").text_content() != "รับไฟล์ทดสอบแล้ว":
            raise StopWorkflow(State.FAILED, Reason.UPLOAD)

    async def review(self) -> Review:
        page = self.page
        matches = [await page.locator(selector).input_value() == value for selector, value in self.values.items()]
        return Review(
            route=await page.locator("#route").inner_text(),
            start_date=date.fromisoformat(await page.locator("#arrival").inner_text()),
            end_date=date.fromisoformat(await page.locator("#departure").inner_text()),
            participants=int(await page.locator("#participants").inner_text()),
            overnight=await page.locator("#overnight").is_checked(),
            traveler_matches=all(matches) and await page.locator("form").evaluate("(form) => form.checkValidity()"),
            upload_confirmed=await page.locator("#upload-status").inner_text() == "รับไฟล์ทดสอบแล้ว",
            services=(),
            total_price=Decimal(await page.locator("#total").inner_text()),
        )


@asynccontextmanager
async def offline_session(plan: Reservation, *, headless: bool):
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=headless, chromium_sandbox=True)
        try:
            context = await browser.new_context(offline=True, service_workers="block")
            await context.route("**/*", lambda route: route.abort("blockedbyclient"))
            page = await context.new_page()
            page.set_default_timeout(5_000)
            yield Simulation(page, plan)
        finally:
            await browser.close()
