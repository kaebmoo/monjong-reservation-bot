import plistlib
import runpy
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values
from monjong_bot.simulation import TEST_DOCUMENT, TEST_TRAVELER

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "scripts/render_scheduler.py"


@pytest.mark.parametrize("platform", ["macos", "linux"])
def test_default_schedulers_run_calendar_preparation_before_eight(tmp_path, platform):
    subprocess.run([sys.executable, str(RENDERER), platform, str(tmp_path)], cwd=ROOT, check=True)
    runner = str(ROOT / "scripts/run.sh")
    if platform == "macos":
        plist = plistlib.loads((tmp_path / "com.monjong.reservation.plist").read_bytes())
        assert plist["ProgramArguments"] == [runner, "scheduled"]
        assert plist["StartCalendarInterval"] == [
            {"Weekday": day, "Hour": 7, "Minute": 59} for day in (0, 1, 2, 4, 5, 6)
        ]
        assert "RunAtLoad" not in plist
    else:
        timer = (tmp_path / "monjong-bot.timer").read_text()
        service = (tmp_path / "monjong-bot.service").read_text()
        assert "OnCalendar=Mon,Tue,Thu,Fri,Sat,Sun *-*-* 07:59:00 Asia/Bangkok" in timer
        assert "AccuracySec=1s" in timer and "Persistent=false" in timer
        assert f'ExecStart=:/bin/bash "{runner}" scheduled' in service


def test_nonzero_seconds_are_rejected_for_launchd(tmp_path):
    (tmp_path / "config").mkdir()
    example = (ROOT / "config/config.example.yaml").read_text()
    (tmp_path / "config/config.yaml").write_text(example.replace("08:00:00", "08:00:15"))
    proc = subprocess.run(
        [sys.executable, str(RENDERER), "macos", str(tmp_path / "rendered")],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert proc.returncode != 0 and "second 00" in proc.stderr


def test_launchd_runtime_uses_private_scheduler_storage(tmp_path):
    runtime = tmp_path / "Application Support" / "release-test"
    subprocess.run([
        sys.executable, str(RENDERER), "macos", str(tmp_path), "--runtime", str(runtime),
    ], cwd=ROOT, check=True)
    plist = plistlib.loads((tmp_path / "com.monjong.reservation.plist").read_bytes())
    assert plist["ProgramArguments"] == [
        str(runtime / "scripts/run.sh"), "--env-file", str(runtime / ".env"),
        "--state-dir", str(runtime.parent / "private"), "--log-dir", str(runtime.parent / "logs"), "scheduled",
    ]


@pytest.mark.parametrize("handoff", [False, True])
def test_mac_stage_copies_scheduler_settings_and_retains_existing_history(tmp_path, monkeypatch, handoff):
    import subprocess as subprocess_module

    project = tmp_path / "repo"
    for directory in (".venv", "src", "config", "scripts", "private", "browser-data/chromium-1", "browser-data/user-profile"):
        (project / directory).mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "config/config.example.yaml", project / "config/config.yaml")
    shutil.copy(ROOT / "scripts/run.sh", project / "scripts/run.sh")
    source_db = project / "private/reservations.sqlite3"
    with sqlite3.connect(source_db) as db:
        db.execute("CREATE TABLE test (value TEXT)")
    env = project / ".env"
    card = project / "private/synthetic.png"
    card.write_bytes(TEST_DOCUMENT.content)
    card.chmod(0o600)
    traveler = {f"TRAVELER_{key.upper()}": str(value) for key, value in TEST_TRAVELER.items()}
    settings = {"CHECK_ACCEPT_TERMS": "true", "TELEGRAM_CHAT_ID": "123"}
    if handoff:
        settings |= {"CHECK_HANDOFF_DATE": "2027-01-09", "CHECK_CONFIRM_SELF_CERTIFICATION": "true"}
    env.write_text("\n".join(f"{name}={value}" for name, value in (
        settings | traveler | {"ID_CARD_FILE_PATH": card, "UNRELATED_SETTING": "synthetic"}
    ).items()))
    env.chmod(0o600)
    for name in (*settings, *traveler, "MONJONG_ENV_FILE", "CHECK_HANDOFF_DATE", "CHECK_CONFIRM_SELF_CERTIFICATION",
                 "TELEGRAM_BOT_TOKEN", "ID_CARD_FILE_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(project)
    monkeypatch.setattr(subprocess_module, "run", lambda args, check: shutil.copytree(args[-2], args[-1]))
    stage = runpy.run_path(str(ROOT / "scripts/stage_macos_scheduler.py"))["stage"]
    base = tmp_path / "installed"
    release = stage(base)
    attachment = release / "identification.png"
    expected = settings | (traveler | {"ID_CARD_FILE_PATH": str(attachment)} if handoff else {})
    assert dotenv_values(release / ".env") == expected
    assert (release / ".env").stat().st_mode & 0o777 == 0o600
    assert attachment.exists() is handoff
    if handoff:
        assert attachment.read_bytes() == TEST_DOCUMENT.content
        assert attachment.stat().st_mode & 0o777 == 0o600
    assert not (release / "browser-data/user-profile").exists()
    assert not (release / "private").exists()
    with sqlite3.connect(base / "private/reservations.sqlite3") as db:
        db.execute("INSERT INTO test VALUES ('history')")
    assert stage(base) != release
    with sqlite3.connect(base / "private/reservations.sqlite3") as db:
        assert db.execute("SELECT value FROM test").fetchone() == ("history",)
