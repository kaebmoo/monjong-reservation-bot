from datetime import datetime, time
from pathlib import Path

import pytest
from pydantic import ValidationError

from monjong_bot.cli import scheduled_start
from monjong_bot.config import (
    TZ, Mode, Traveler, configured_mode, load_config, load_environment, load_traveler, require_auto_book,
    system_browser_handoff,
)
from monjong_bot.security import ConfigurationError
from monjong_bot.simulation import TEST_DOCUMENT, TEST_TRAVELER
from monjong_bot.upload import MAX_SIMULATION_SIZE, load_document

EXAMPLE = Path("config/config.example.yaml")


def test_example_config():
    example = load_config(EXAMPLE)
    assert str(example.reservation.start_date) == "2027-01-09"
    assert str(example.reservation.end_date) == "2027-01-10"
    assert example.execution.mode is Mode.CHECK_ONLY
    assert example.execution.step_delay_seconds == 1.0
    assert example.reservation.max_total_price is None


@pytest.mark.parametrize("yaml", [
    "reservation: {}",
    "reservation: [",
    "execution: {timezone: UTC}",
    EXAMPLE.read_text().replace("participants: 1", "participants: true"),
    EXAMPLE.read_text().replace("2027-01-10", "2027-01-11"),
    EXAMPLE.read_text().replace("08:00:00", "08:00:00+07:00"),
    EXAMPLE.read_text().replace("max_total_price: null", "max_total_price: .nan"),
    EXAMPLE.read_text().replace("wildlifesanctuaryfca16.com", "example.invalid"),
])
def test_missing_or_unsafe_config(tmp_path, yaml):
    config = tmp_path / "config.yaml"
    config.write_text(yaml)
    with pytest.raises(ConfigurationError, match="Invalid or unreadable YAML"):
        load_config(config)


def test_dotenv_precedence_and_permissions(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    path.write_text("RESERVATION_MODE=DRY_RUN\nALLOW_REAL_SUBMISSION=false\n")
    path.chmod(0o600)
    monkeypatch.setenv("RESERVATION_MODE", "CHECK_ONLY")
    env = load_environment(path, required=True)
    assert configured_mode(load_config(EXAMPLE), env) is Mode.CHECK_ONLY
    path.chmod(0o644)
    with pytest.raises(ConfigurationError, match="owner-only"):
        load_environment(path, required=True)


@pytest.mark.parametrize("env", [
    {},
    {"RESERVATION_MODE": "AUTO_BOOK", "ALLOW_REAL_SUBMISSION": "false"},
    {"RESERVATION_MODE": "CHECK_ONLY", "ALLOW_REAL_SUBMISSION": "true"},
    {"RESERVATION_MODE": "AUTO_BOOK", "ALLOW_REAL_SUBMISSION": "TRUE"},
])
def test_auto_book_requires_two_independent_settings(env):
    with pytest.raises(ConfigurationError, match="ALLOW_REAL_SUBMISSION"):
        require_auto_book(load_config(EXAMPLE), env)


def test_auto_book_valid_opt_in():
    require_auto_book(load_config(EXAMPLE), {"RESERVATION_MODE": "AUTO_BOOK", "ALLOW_REAL_SUBMISSION": "true"})


@pytest.mark.parametrize("changed", [
    {"national_id": "ABCDEFGHIJKLM"},
    {"national_id": "000000000000"},
    {"national_id": "๐๐๐๐๐๐๐๐๐๐๐๐๐"},
    {"birth_year_be": 2000},
    {"birth_year_be": 2544},
    {"birth_day": 31},
    {"email": ""},
])
def test_invalid_traveler_values(changed):
    with pytest.raises(ValidationError):
        Traveler.model_validate(TEST_TRAVELER | changed)


def test_buddhist_birthdate_and_missing_traveler():
    env = {f"TRAVELER_{key.upper()}": str(value) for key, value in TEST_TRAVELER.items()}
    assert load_traveler(env).birth_year_be == 2543
    env.pop("TRAVELER_EMAIL")
    assert load_traveler(env, require_email=False).email is None
    with pytest.raises(ConfigurationError, match="TRAVELER_EMAIL"):
        load_traveler(env)


@pytest.mark.parametrize("kind", ["valid", "missing", "fake-content", "oversize", "public", "symlink", "wrong-extension"])
def test_identification_image_validation(tmp_path, kind):
    image = tmp_path / ("card.pdf" if kind == "wrong-extension" else "card.png")
    if kind == "symlink":
        real = tmp_path / "real.png"
        real.write_bytes(TEST_DOCUMENT.content)
        real.chmod(0o600)
        image.symlink_to(real)
    elif kind != "missing":
        content = TEST_DOCUMENT.content
        if kind == "fake-content":
            content = b"fake"
        if kind == "oversize":
            content += b"0" * MAX_SIMULATION_SIZE
        image.write_bytes(content)
        image.chmod(0o644 if kind == "public" else 0o600)
    if kind == "valid":
        assert load_document(image).content == TEST_DOCUMENT.content
    else:
        with pytest.raises(ConfigurationError):
            load_document(image)


@pytest.mark.parametrize(("time_of_day", "due"), [
    (time(7, 58, 59), False),
    (time(7, 59, 0), True),
    (time(7, 59, 59), True),
    (time(8, 0, 0), True),
    (time(8, 0, 59), True),
    (time(8, 1, 0), False),
])
def test_scheduler_gate_in_bangkok(time_of_day, due):
    now = datetime.combine(datetime(2026, 12, 1).date(), time_of_day, tzinfo=TZ)
    assert (scheduled_start(now, time(8)) is not None) is due


def test_scheduler_runs_every_day_including_wednesday():
    assert scheduled_start(datetime(2026, 12, 2, 7, 59, tzinfo=TZ), time(8)) == datetime(2026, 12, 2, 8, tzinfo=TZ)
    assert scheduled_start(datetime(2026, 12, 3, 7, 59, tzinfo=TZ), time(8)) == datetime(2026, 12, 3, 8, tzinfo=TZ)


def test_handoff_browser_option_rejects_unknown_values():
    assert not system_browser_handoff({})
    assert not system_browser_handoff({"CHECK_HANDOFF_BROWSER": "chromium"})
    assert system_browser_handoff({"CHECK_HANDOFF_BROWSER": "system"})
    with pytest.raises(ConfigurationError):
        system_browser_handoff({"CHECK_HANDOFF_BROWSER": "safari"})
