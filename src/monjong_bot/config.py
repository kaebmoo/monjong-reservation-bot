import os
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from io import TextIOWrapper
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator

from .security import ConfigurationError, private_file

URL = "https://wildlifesanctuaryfca16.com/omkoi/reservation"
MUSER_ROUTE = "เส้นทางบ้านมูเซอปากทาง หมู่ 5 ต.ม่อนจอง อ.อมก๋อย จ.เชียงใหม่"
PULING_ROUTE = "เส้นทางบ้านห้วยปูลิง หมู่ 3 ต.ม่อนจอง อ.อมก๋อย จ.เชียงใหม่"
TZ = ZoneInfo("Asia/Bangkok")
CALENDAR_PREPARE_LEAD = timedelta(minutes=1)


class Mode(StrEnum):
    CHECK_ONLY = "CHECK_ONLY"
    DRY_RUN = "DRY_RUN"
    AUTO_BOOK = "AUTO_BOOK"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Reservation(Settings):
    url: Literal[URL] = URL
    route: Literal[MUSER_ROUTE, PULING_ROUTE]
    start_date: date
    end_date: date
    participants: int = Field(default=1, ge=1, le=1, strict=True)
    overnight: bool = True
    max_total_price: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)

    @model_validator(mode="after")
    def validate_dates(self):
        if self.end_date - self.start_date != timedelta(days=int(self.overnight)):
            raise ValueError("Set the return date to match a day trip or one overnight stay.")
        return self


class Execution(Settings):
    mode: Mode = Mode.CHECK_ONLY
    timezone: Literal["Asia/Bangkok"] = "Asia/Bangkok"
    check_time: time = time(8)
    headless: bool = True
    retry_limit: int = Field(default=2, ge=0, le=3)
    retry_delay_seconds: int = Field(default=10, ge=5, le=120)
    step_delay_seconds: float = Field(default=1.0, ge=0, le=10)
    stop_after_success: Literal[True] = True

    @model_validator(mode="after")
    def validate_time(self):
        if self.check_time.tzinfo is not None or self.check_time.microsecond:
            raise ValueError("Use local Asia/Bangkok time to whole seconds.")
        return self


class Notification(Settings):
    telegram_enabled: bool = True
    notify_on_available: bool = True
    notify_on_success: bool = True
    notify_on_error: bool = True
    notify_on_unavailable: bool = False


class Config(Settings):
    reservation: Reservation
    execution: Execution = Field(default_factory=Execution)
    notification: Notification = Field(default_factory=Notification)


class Traveler(Settings):
    title: SecretStr
    first_name: SecretStr
    last_name: SecretStr
    national_id: SecretStr
    birth_day: int = Field(ge=1, le=31, repr=False)
    birth_month: int = Field(ge=1, le=12, repr=False)
    birth_year_be: int = Field(ge=2400, le=2700, repr=False)
    phone: SecretStr
    email: SecretStr | None = None

    @model_validator(mode="after")
    def validate_traveler(self):
        for name in (self.title, self.first_name, self.last_name):
            value = name.get_secret_value()
            if not value.strip() or len(value) > 100 or not any("\u0e01" <= char <= "\u0e2e" for char in value):
                raise ValueError("Enter the traveler's title and name in Thai.")
        national_id = self.national_id.get_secret_value()
        if len(national_id) != 13 or not national_id.isascii() or not national_id.isdecimal():
            raise ValueError("National ID must contain 13 ASCII digits.")
        phone = self.phone.get_secret_value()
        if len(phone) != 10 or not phone.isascii() or not phone.isdecimal() or not phone.startswith("0"):
            raise ValueError("Enter a 10-digit Thai phone number.")
        if self.email is not None and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.email.get_secret_value()):
            raise ValueError("Enter a valid email address.")
        birthday = date(self.birth_year_be - 543, self.birth_month, self.birth_day)
        if birthday > datetime.now(TZ).date():
            raise ValueError("Date of birth must be in the past.")
        return self


def load_config(path: Path) -> Config:
    try:
        with path.open(encoding="utf-8") as handle:
            return Config.model_validate(yaml.safe_load(handle))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise ConfigurationError("Invalid or unreadable YAML configuration.") from exc


def load_environment(path: Path, *, required: bool) -> dict[str, str]:
    values = {}
    try:
        with private_file(path) as handle:
            parsed = dotenv_values(stream=TextIOWrapper(handle, encoding="utf-8"), interpolate=False)
            values = {name: value for name, value in parsed.items() if value is not None}
    except FileNotFoundError as exc:
        if required:
            raise ConfigurationError("The specified environment file does not exist.") from exc
    except (OSError, UnicodeError) as exc:
        raise ConfigurationError("The environment file could not be read.") from exc
    return values | dict(os.environ)


def configured_mode(config: Config, env: dict[str, str]) -> Mode:
    try:
        return Mode(env.get("RESERVATION_MODE", config.execution.mode))
    except ValueError as exc:
        raise ConfigurationError("RESERVATION_MODE must be CHECK_ONLY, DRY_RUN, or AUTO_BOOK.") from exc


def require_auto_book(config: Config, env: dict[str, str]) -> None:
    if configured_mode(config, env) is not Mode.AUTO_BOOK or env.get("ALLOW_REAL_SUBMISSION") != "true":
        raise ConfigurationError("AUTO_BOOK requires configured AUTO_BOOK and ALLOW_REAL_SUBMISSION=true.")


def load_traveler(env: dict[str, str], *, require_email: bool = True) -> Traveler:
    try:
        traveler = Traveler.model_validate({key: env.get(f"TRAVELER_{key.upper()}") or None for key in Traveler.model_fields})
    except ValidationError as exc:
        raise ConfigurationError("Complete the Thai traveler name, ID, phone, and valid Buddhist Era birthday in .env.") from exc
    if require_email and traveler.email is None:
        raise ConfigurationError("Set TRAVELER_EMAIL in .env.")
    return traveler


def system_browser_handoff(env: dict[str, str]) -> bool:
    value = env.get("CHECK_HANDOFF_BROWSER", "chromium")
    if value not in ("chromium", "system"):
        raise ConfigurationError("CHECK_HANDOFF_BROWSER must be chromium or system.")
    return value == "system"


def handoff_enabled(reservation: Reservation, env: dict[str, str]) -> bool:
    return (
        env.get("CHECK_HANDOFF_DATE") == reservation.start_date.isoformat()
        and env.get("CHECK_ACCEPT_TERMS") == "true"
        and env.get("CHECK_CONFIRM_SELF_CERTIFICATION") == "true"
    )
