import argparse
import json
import plistlib
from datetime import date, datetime
from pathlib import Path

from monjong_bot.cli import config_path
from monjong_bot.config import CALENDAR_PREPARE_LEAD, load_config
from monjong_bot.security import ConfigurationError


def render(platform: str, output: Path, root: Path, runtime: Path | None = None) -> None:
    run = str(root / "scripts/run.sh")
    config = load_config(config_path(None))
    clock = config.execution.check_time
    anchor = date(2000, 1, 2)
    preparation = datetime.combine(anchor, clock) - CALENDAR_PREPARE_LEAD
    shift = (preparation.date() - anchor).days
    weekdays = [(day + shift) % 7 for day in (0, 1, 2, 4, 5, 6) if (day + shift) % 7 != 3]
    output.mkdir(parents=True, exist_ok=True)
    if platform == "macos":
        if clock.second:
            raise ConfigurationError("launchd requires check_time to use second 00.")
        template = root / "deployment/macos/com.monjong.reservation.plist"
        plist = plistlib.loads(template.read_bytes())
        plist["ProgramArguments"][0] = run
        if runtime is not None:
            plist["ProgramArguments"] = [
                str(runtime / "scripts/run.sh"),
                "--env-file", str(runtime / ".env"),
                "--state-dir", str(runtime.parent / "private"),
                "--log-dir", str(runtime.parent / "logs"),
                "scheduled",
            ]
        plist["StartCalendarInterval"] = [
            {"Weekday": weekday, "Hour": preparation.hour, "Minute": preparation.minute}
            for weekday in weekdays
        ]
        (output / template.name).write_bytes(plistlib.dumps(plist))
    else:
        source = root / "deployment/linux"
        for name in ("monjong-bot.service", "monjong-bot.timer"):
            rendered = (source / name).read_text(encoding="utf-8")
            rendered = rendered.replace("@RUN@", json.dumps(run.replace("%", "%%"), ensure_ascii=False))
            rendered = rendered.replace("@TIME@", preparation.time().isoformat())
            names = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
            rendered = rendered.replace("@DAYS@", ",".join(names[day] for day in sorted(weekdays, key=lambda d: (d - 1) % 7)))
            (output / name).write_text(rendered, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("macos", "linux"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--runtime", type=Path)
    args = parser.parse_args()
    try:
        render(args.platform, args.output, Path(__file__).resolve().parents[1], args.runtime)
    except ConfigurationError as exc:
        parser.exit(1, f"{exc}\n")
