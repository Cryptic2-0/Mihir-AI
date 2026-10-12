"""The loops beside the screens: when the daily one fires, and the off switch."""
from datetime import datetime

import pytest

from app.core import background
from app.core.background import IST, seconds_until


def test_before_the_hour_waits_until_it_today():
    now = datetime(2026, 10, 12, 1, 30, tzinfo=IST)
    assert seconds_until(3, now) == 90 * 60


def test_after_the_hour_waits_until_it_tomorrow():
    now = datetime(2026, 10, 12, 3, 0, 1, tzinfo=IST)
    assert seconds_until(3, now) == 24 * 3600 - 1


@pytest.mark.asyncio
async def test_switched_off_starts_nothing():
    class Off:
        background_tasks_enabled = False

    background.start(Off())
    assert background.running() == 0
    await background.stop()
