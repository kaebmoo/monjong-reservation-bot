#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
python="${MONJONG_PYTHON:-python3}"
"$python" -c 'import sys; sys.exit(sys.version_info < (3, 11))'
"$python" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
export PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-$PWD/browser-data}"
.venv/bin/python -m playwright install chromium
