import os
from datetime import date
from pathlib import Path

import pytest

from monjong_bot.config import MUSER_ROUTE, Reservation

os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path("browser-data").absolute()))
TODAY = date(2026, 12, 1)


@pytest.fixture
def plan():
    return Reservation(route=MUSER_ROUTE, start_date="2027-01-09", end_date="2027-01-10")
