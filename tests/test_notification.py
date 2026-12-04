import asyncio
import json

import httpx
import pytest

from monjong_bot.config import Notification, URL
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
    Result(State.AVAILABLE), Result(State.FAILED), Result(State.ERROR), Result(State.ERROR, Reason.RATE_LIMIT),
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
        if result.reason is Reason.RATE_LIMIT:
            assert "HTTP 429" in payload["text"]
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


@pytest.mark.parametrize(("result", "outcome"), [
    (Result(State.UNAVAILABLE, Reason.FULL), "วันที่เลือกยังเต็ม"),
    (Result(State.AVAILABLE), "พบที่ว่าง"),
    (Result(State.ERROR, Reason.RATE_LIMIT), "ยังสรุปโควตาไม่ได้"),
])
def test_morning_report_sends_final_outcome_and_attempt_count(plan, result, outcome):
    messages = []

    def respond(request):
        messages.append(json.loads(request.content)["text"])
        return httpx.Response(200, json={"ok": True})

    transport = httpx.MockTransport(respond)
    asyncio.run(Telegram(Notification(telegram_enabled=False), ENV, transport=transport).notify_morning(plan, result, attempts=12))
    assert not messages
    telegram = Telegram(Notification(notify_on_unavailable=False), ENV, transport=transport)
    asyncio.run(telegram.notify_morning(plan, result, attempts=12))
    assert len(messages) == 1
    assert all(text in messages[0] for text in ("09/01/2027", "ตรวจโควตา 12 ครั้ง", outcome))


def test_handoff_without_recaptcha_links_to_the_official_booking_page(plan):
    def respond(request):
        message = json.loads(request.content)["text"]
        assert "reCAPTCHA ไม่แสดง" in message
        assert message.endswith(URL)
        return httpx.Response(200, json={"ok": True})

    telegram = Telegram(Notification(), ENV, transport=httpx.MockTransport(respond))
    asyncio.run(telegram.notify_handoff(plan, ready=False, window_minutes=30, failure_reason=Reason.RECAPTCHA_UNAVAILABLE))


@pytest.mark.parametrize(("code", "body"), [(401, {"ok": False}), (200, {"ok": False}), (429, {"ok": False})])
def test_telegram_api_error_is_safe(code, body, caplog):
    transport = httpx.MockTransport(lambda _: httpx.Response(code, json=body))
    telegram = Telegram(Notification(), ENV, transport=transport)
    assert not asyncio.run(telegram.send("test"))
    assert "TELEGRAM_DELIVERY_FAILED" in caplog.text
    assert ENV["TELEGRAM_BOT_TOKEN"] not in caplog.text
