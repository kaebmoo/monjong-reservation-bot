import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monjong_bot.browser import ORIGIN, SERVICE_QUOTE_URLS, ServiceQuotes
from monjong_bot.config import Traveler
from monjong_bot.simulation import TEST_TRAVELER


def quote_request(url):
    return SimpleNamespace(
        method="POST",
        resource_type="xhr",
        url=url,
        headers={"content-type": "application/json; charset=utf-8"},
        post_data_json={
            "qty_people": 1,
            "start_date": "2027-01-09",
            "people": [{"birth_date": "2000-02-29", "id_card_number": "0000000000000", "passport": ""}],
        },
    )


@pytest.mark.parametrize("change", [
    {"method": "GET"},
    {"resource_type": "document"},
    {"url": f"{ORIGIN}/api/omkoi/reservation/submit"},
    {"url": "https://example.invalid/api/omkoi/service/prepayment"},
    {"url": f"{ORIGIN}/api/omkoi/service/prepayment?redirect=test"},
    {"headers": {"content-type": "multipart/form-data"}},
    {"post_data_json": {"qty_people": 1}},
])
def test_service_quotes_reject_unrelated_requests(plan, change):
    quotes = ServiceQuotes(plan, Traveler.model_validate(TEST_TRAVELER))
    request = quote_request(next(iter(SERVICE_QUOTE_URLS)))
    assert quotes.allows(request)
    vars(request).update(change)
    assert not quotes.allows(request)


def test_service_quotes_reject_unexpected_fields_and_dates(plan):
    quotes = ServiceQuotes(plan, Traveler.model_validate(TEST_TRAVELER))
    request = quote_request(next(iter(SERVICE_QUOTE_URLS)))
    request.post_data_json["file"] = "synthetic"
    assert not quotes.allows(request)
    del request.post_data_json["file"]
    request.post_data_json["people"][0]["birth_date"] = "2001-02-28"
    assert not quotes.allows(request)


@pytest.mark.parametrize("status", [200, 307])
def test_quote_delivery_is_limited_to_one_call_per_endpoint_without_redirects(plan, status):
    async def run():
        quotes = ServiceQuotes(plan, Traveler.model_validate(TEST_TRAVELER))
        for url in SERVICE_QUOTE_URLS:
            request = quote_request(url)
            response = SimpleNamespace(status=status)
            route = SimpleNamespace(
                request=request, fetch=AsyncMock(return_value=response), fulfill=AsyncMock(), abort=AsyncMock(),
            )
            assert quotes.allows(request)
            await quotes.forward(route)
            route.fetch.assert_awaited_once_with(max_redirects=0, timeout=15_000)
            assert not quotes.allows(request)
            if status == 200:
                route.fulfill.assert_awaited_once_with(response=response)
                route.abort.assert_not_awaited()
            else:
                route.abort.assert_awaited_once_with("blockedbyclient")
                route.fulfill.assert_not_awaited()
        assert await quotes.loaded() is (status == 200)

    asyncio.run(run())
