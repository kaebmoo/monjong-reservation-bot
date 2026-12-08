#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

case "$(uname -s)" in
    Darwin)
        if [[ "$(date +%z)" != "+0700" ]]; then
            echo "Set the macOS system timezone to Asia/Bangkok before installing this launchd schedule." >&2
            exit 1
        fi
        directory="$HOME/Library/LaunchAgents"
        base="$HOME/Library/Application Support/MonJongReservation"
        runtime="$(.venv/bin/python scripts/stage_macos_scheduler.py "$base")"
        [[ -d "$runtime" ]] || exit 1
        .venv/bin/python scripts/render_scheduler.py macos "$directory" --runtime "$runtime"
        plist="$directory/com.monjong.reservation.plist"
        plutil -lint "$plist"
        domain="gui/$(id -u)"
        if launchctl print "$domain/com.monjong.reservation" >/dev/null 2>&1; then
            launchctl bootout "$domain/com.monjong.reservation"
        fi
        launchctl enable "$domain/com.monjong.reservation"
        launchctl bootstrap "$domain" "$plist"
        # Earlier releases keep copies of traveler data. The job now runs only from the new one.
        for old in "$base"/release-*; do
            [[ "${old##*/}" == "${runtime##*/}" ]] || rm -rf -- "$old"
        done
        ;;
    Linux)
        directory="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
        .venv/bin/python scripts/render_scheduler.py linux "$directory"
        systemctl --user daemon-reload
        systemctl --user enable --now monjong-bot.timer
        ;;
    *)
        echo "Scheduler installation requires macOS or Linux." >&2
        exit 1
        ;;
esac
