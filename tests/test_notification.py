import asyncio
import json

import httpx
import pytest

from monjong_bot.config import Notification
from monjong_bot.notification import Telegram
from monjong_bot.state import Reason, Result, State

ENV = {
    "TELEGRAM_BOT_TOKEN": "12345:synthetic-token",
    "TELEGRAM_CHAT_ID": "-1234",
    "TRAVELER_NATIONAL_ID": "synthetic-id",
    "TRAVELER_PHONE": "synthetic-phone",
    "ID_CARD_FILE_PATH": "synthetic-file",
}


@pytest.mark.parametrize("result", [
    Result(State.AVAILABLE), Result(State.FAILED), Result(State.ERROR),
    Result(State.MANUAL_ACTION_REQUIRED, Reason.AGREEMENT),
    Result(State.SUBMISSION_UNKNOWN, Reason.UNCERTAIN),
    Result(State.SUCCESS, reference="TEST-ABC", at="2026-12-01T08:00:00+07:00"),
])
def test_telegram_messages_include_only_operational_data(plan, result):
    def respond(request):
        payload = json.loads(request.content)
        assert payload["chat_id"] == ENV["TELEGRAM_CHAT_ID"]
        assert result.state in payload["text"]
        assert "2027-01-09" in payload["text"]
        for key in ("TRAVELER_NATIONAL_ID", "TRAVELER_PHONE", "ID_CARD_FILE_PATH", "TELEGRAM_BOT_TOKEN"):
            assert ENV[key] not in payload["text"]
        if result.state is State.SUCCESS:
            assert "TEST-ABC" in payload["text"]
        return httpx.Response(200, json={"ok": True})

    telegram = Telegram(Notification(), ENV, transport=httpx.MockTransport(respond))
    asyncio.run(telegram.notify(plan, result))


def test_unavailable_notification_is_opt_in(plan):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(respond)
    result = Result(State.UNAVAILABLE)
    asyncio.run(Telegram(Notification(), ENV, transport=transport).notify(plan, result))
    assert not requests
    settings = Notification(notify_on_unavailable=True)
    asyncio.run(Telegram(settings, ENV, transport=transport).notify(plan, result))
    assert len(requests) == 1


@pytest.mark.parametrize(("code", "body"), [(401, {"ok": False}), (200, {"ok": False}), (429, {"ok": False})])
def test_telegram_api_error_is_safe(code, body, caplog):
    transport = httpx.MockTransport(lambda _: httpx.Response(code, json=body))
    telegram = Telegram(Notification(), ENV, transport=transport)
    assert not asyncio.run(telegram.send("test"))
    assert "TELEGRAM_DELIVERY_FAILED" in caplog.text
    assert ENV["TELEGRAM_BOT_TOKEN"] not in caplog.text
