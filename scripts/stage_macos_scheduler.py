import argparse
import os
import re
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import mkdtemp

from dotenv import set_key

from monjong_bot.cli import config_path
from monjong_bot.config import load_config, load_environment
from monjong_bot.security import private_directory

SCHEDULE_SETTINGS = (
    "CHECK_ACCEPT_TERMS",
    "CHECK_CONFIRM_SELF_CERTIFICATION",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
)


def stage(runtime: Path) -> Path:
    private_directory(runtime)
    state_dir = runtime / "private"
    private_directory(state_dir)
    private_directory(runtime / "logs")

    settings = config_path(None)
    load_config(settings)
    env_path = Path(os.environ.get("MONJONG_ENV_FILE", ".env"))
    env = load_environment(env_path, required="MONJONG_ENV_FILE" in os.environ)
    release = Path(mkdtemp(prefix="release-", dir=runtime))
    try:
        # APFS clones keep the installed browser fast to deploy and independent of Documents.
        subprocess.run(["/bin/cp", "-cR", ".venv", str(release / ".venv")], check=True)
        browser_dir = release / "browser-data"
        browser_dir.mkdir()
        for binary in Path("browser-data").iterdir():
            if re.fullmatch(r"(?:chromium(?:_headless_shell)?|ffmpeg)-[0-9]+", binary.name):
                subprocess.run(["/bin/cp", "-cR", str(binary), str(browser_dir / binary.name)], check=True)
        shutil.copytree("src", release / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
        (release / "scripts").mkdir()
        shutil.copy2("scripts/run.sh", release / "scripts/run.sh")
        (release / "config").mkdir()
        shutil.copyfile(settings, release / "config/config.yaml")
        dotenv = release / ".env"
        dotenv.touch(mode=0o600, exist_ok=False)
        for name in SCHEDULE_SETTINGS:
            if name in env:
                set_key(dotenv, name, env[name])

        source_db = Path("private/reservations.sqlite3")
        installed_db = state_dir / source_db.name
        if source_db.exists() and not installed_db.exists():
            # Only import the initial history. A reinstall preserves the installed database.
            snapshot = release / ".state.sqlite3"
            with closing(sqlite3.connect(source_db)) as source, closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
            os.link(snapshot, installed_db)
            snapshot.unlink()
        return release
    except BaseException:
        shutil.rmtree(release)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("runtime", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    print(stage(args.runtime))
