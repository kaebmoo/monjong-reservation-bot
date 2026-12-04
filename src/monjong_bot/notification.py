import logging
import re

import httpx

from .config import Notification, Reservation, URL
from .security import ConfigurationError
from .state import Reason, Result, State

LOGGER = logging.getLogger("monjong_bot")
REASONS = {
    Reason.AGREEMENT: "กรุณาเปิดเว็บและอ่านข้อตกลงกับรับรองตนเองเพื่อดูปฏิทิน",
    Reason.CHALLENGE: "กรุณาดำเนินขั้นตอนยืนยันตัวตนบนเว็บไซต์",
    Reason.LIVE_BOOKING_DISABLED: "กรุณาจองด้วยตนเองบนเว็บไซต์",
    Reason.RATE_LIMIT: "เว็บไซต์จำกัดความถี่ (HTTP 429) บอตจะเช็กต่อเมื่อครบเวลาที่เว็บกำหนดและยังอยู่ในรอบตรวจ",
    Reason.STAY_UNVERIFIED: "ปฏิทินยังยืนยันวันเดินทางกลับไม่ได้",
    Reason.UNCERTAIN: "กรุณาตรวจสอบรายการเดิมในหน้าตรวจสอบใบลงทะเบียน",
}
MORNING_OUTCOMES = {
    State.AVAILABLE: "พบที่ว่าง กรุณาเปิดเว็บทางการเพื่อจองด้วยตัวเอง",
    State.UNAVAILABLE: "ยังไม่พบที่ว่าง",
    State.EXPIRED: "ข้ามการตรวจ เพราะถึงวันเดินทางแล้ว",
}
MORNING_REASONS = {
    Reason.FULL: "วันที่เลือกยังเต็ม",
    Reason.LEAD_TIME: "ข้ามการตรวจ เพราะเหลือเวลาไม่ถึง 5 วันก่อนวันเดินทาง",
    Reason.WEDNESDAY: "ข้ามการตรวจ เพราะวันเดินทางเป็นวันที่เว็บไซต์ปิดจอง",
    Reason.RATE_LIMIT: "ยังสรุปโควตาไม่ได้ เว็บไซต์จำกัดความถี่ (HTTP 429)",
}


class Telegram:
    def __init__(self, settings: Notification, env: dict[str, str], *, transport=None):
        self.settings = settings
        self._token = env.get("TELEGRAM_BOT_TOKEN", "")
        self._chat = env.get("TELEGRAM_CHAT_ID", "")
        self._transport = transport

    def validate(self) -> None:
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", self._token) or not re.fullmatch(r"-?[0-9]+", self._chat):
            raise ConfigurationError("Set a valid Telegram bot token and numeric chat ID.")

    async def send(self, message: str) -> bool:
        try:
            self.validate()
            async with httpx.AsyncClient(timeout=10, trust_env=False, transport=self._transport) as client:
                # Use the standard logging filters below to keep the token-bearing URL out of logs.
                response = await client.post(
                    f"https://api.telegram.org/bot{self._token}/sendMessage",
                    json={"chat_id": self._chat, "text": message},
                    follow_redirects=False,
                )
                body = response.json()
                if response.is_success and isinstance(body, dict) and body.get("ok") is True:
                    return True
        except (ConfigurationError, httpx.HTTPError, ValueError):
            pass
        LOGGER.warning("TELEGRAM_DELIVERY_FAILED")
        return False

    async def notify(self, reservation: Reservation, result: Result) -> None:
        settings = self.settings
        if not settings.telegram_enabled:
            return
        if result.state is State.UNAVAILABLE:
            enabled = settings.notify_on_unavailable
        elif result.state is State.AVAILABLE:
            enabled = settings.notify_on_available
        elif result.state is State.SUCCESS:
            enabled = settings.notify_on_success
        else:
            enabled = settings.notify_on_error and result.state in {
                State.FAILED, State.SUBMISSION_UNKNOWN, State.MANUAL_ACTION_REQUIRED, State.ERROR, State.UNKNOWN,
            }
        if not enabled:
            return
        text = f"{result.state}\n{reservation.route}\n{reservation.start_date} → {reservation.end_date}"
        if result.state is State.SUCCESS:
            text += f"\n{result.at}\nเลขอ้างอิง {result.reference}"
        if result.reason in REASONS:
            text += f"\n{REASONS[result.reason]}"
        if result.state in (State.AVAILABLE, State.MANUAL_ACTION_REQUIRED, State.SUBMISSION_UNKNOWN, State.UNKNOWN):
            text += f"\n{URL}"
        await self.send(text)

    async def notify_handoff(
        self, reservation: Reservation, *, ready: bool, window_minutes: int, failure_reason: Reason = Reason.NONE,
    ) -> None:
        if not (self.settings.telegram_enabled and self.settings.notify_on_available):
            return
        dates = f"{reservation.start_date:%d/%m/%Y} – {reservation.end_date:%d/%m/%Y}"
        if ready:
            text = (
                f"ม่อนจอง {dates} พบที่ว่างและถึงหน้าทบทวนแล้ว\n"
                f"เปิดหน้าต่าง Chromium ที่บอตเตรียมไว้บน Mac ภายใน {window_minutes} นาที "
                "ตรวจข้อมูลและค่าใช้จ่าย แล้วรับทราบเงื่อนไข ทำ reCAPTCHA และกดยืนยันการจองด้วยตัวเอง"
            )
        else:
            step = "ถึงหน้าทบทวนแต่ reCAPTCHA ไม่แสดง" if failure_reason is Reason.RECAPTCHA_UNAVAILABLE else "เตรียมหน้าทบทวนไม่สำเร็จ"
            text = f"ม่อนจอง {dates} พบที่ว่าง {step} กรุณาเปิดเว็บทางการในเบราว์เซอร์ปกติเพื่อจองเอง\n{URL}"
        await self.send(text)

    async def notify_morning(self, reservation: Reservation, result: Result, *, attempts: int) -> None:
        if not self.settings.telegram_enabled:
            return
        outcome = MORNING_REASONS.get(result.reason) or MORNING_OUTCOMES.get(result.state, "ยังสรุปโควตาไม่ได้")
        text = f"รายงานรอบเช้าม่อนจอง\nวันเข้า {reservation.start_date:%d/%m/%Y}\nตรวจโควตา {attempts} ครั้ง\n{outcome}"
        if result.reason not in MORNING_REASONS and result.reason in REASONS:
            text += f"\n{REASONS[result.reason]}"
        if result.state in (State.AVAILABLE, State.MANUAL_ACTION_REQUIRED, State.SUBMISSION_UNKNOWN):
            text += f"\n{URL}"
        if await self.send(text):
            LOGGER.info("MORNING_REPORT_SENT attempts=%s state=%s", attempts, result.state)


# HTTPX logs request URLs, which include the Telegram token.
for name in ("httpx", "httpcore"):
    logging.getLogger(name).addHandler(logging.NullHandler())
    logging.getLogger(name).propagate = False
