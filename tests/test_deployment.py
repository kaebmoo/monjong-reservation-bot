import plistlib
import runpy
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "scripts/render_scheduler.py"


@pytest.mark.parametrize("platform", ["macos", "linux"])
def test_default_schedulers_run_headless_check_at_eight(tmp_path, platform):
    subprocess.run([sys.executable, str(RENDERER), platform, str(tmp_path)], cwd=ROOT, check=True)
    runner = str(ROOT / "scripts/run.sh")
    if platform == "macos":
        plist = plistlib.loads((tmp_path / "com.monjong.reservation.plist").read_bytes())
        assert plist["ProgramArguments"] == [runner, "scheduled"]
        assert plist["StartCalendarInterval"] == [
            {"Weekday": day, "Hour": 8, "Minute": 0} for day in (0, 1, 2, 4, 5, 6)
        ]
        assert "RunAtLoad" not in plist
    else:
        timer = (tmp_path / "monjong-bot.timer").read_text()
        service = (tmp_path / "monjong-bot.service").read_text()
        assert "OnCalendar=Mon,Tue,Thu,Fri,Sat,Sun *-*-* 08:00:00 Asia/Bangkok" in timer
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


def test_mac_stage_copies_scheduler_settings_and_retains_existing_history(tmp_path, monkeypatch):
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
    env.write_text("CHECK_ACCEPT_TERMS=true\nTELEGRAM_CHAT_ID=123\nTRAVELER_NATIONAL_ID=synthetic\nID_CARD_FILE_PATH=synthetic.png\n")
    env.chmod(0o600)
    for name in ("MONJONG_ENV_FILE", "CHECK_ACCEPT_TERMS", "CHECK_CONFIRM_SELF_CERTIFICATION", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(project)
    monkeypatch.setattr(subprocess_module, "run", lambda args, check: shutil.copytree(args[-2], args[-1]))
    stage = runpy.run_path(str(ROOT / "scripts/stage_macos_scheduler.py"))["stage"]
    base = tmp_path / "installed"
    release = stage(base)
    assert dotenv_values(release / ".env") == {"CHECK_ACCEPT_TERMS": "true", "TELEGRAM_CHAT_ID": "123"}
    assert not (release / "browser-data/user-profile").exists()
    assert not (release / "private").exists()
    with sqlite3.connect(base / "private/reservations.sqlite3") as db:
        db.execute("INSERT INTO test VALUES ('history')")
    assert stage(base) != release
    with sqlite3.connect(base / "private/reservations.sqlite3") as db:
        assert db.execute("SELECT value FROM test").fetchone() == ("history",)
