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
async def test_the_loop_lag_watchdog_warns_when_a_sleep_wakes_late(caplog):
    """Nothing recorded a stall: a 1 s sleep that wakes 2.5 s late says the loop was held."""
    import asyncio
    import logging

    now = [0.0]
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 1:
            now[0] += seconds + 2.5  # something held the loop
        elif len(sleeps) == 2:
            now[0] += seconds + 0.2  # on time, near enough
        else:
            raise asyncio.CancelledError

    with caplog.at_level(logging.WARNING, logger="app.core.background"):
        with pytest.raises(asyncio.CancelledError):
            await background._watch_loop_lag(clock=lambda: now[0], sleep=sleep)

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert sleeps == [1.0, 1.0, 1.0]
    assert len(warnings) == 1 and "2.5" in warnings[0]


@pytest.mark.asyncio
async def test_a_held_loop_is_logged_at_most_once_a_minute(caplog):
    import asyncio
    import logging

    now = [0.0]
    # Two stalls 4 s apart, a quiet minute of on-time wakes, then one more stall.
    late = [2.5, 3.0] + [0.0] * 60 + [2.0]

    async def sleep(seconds):
        if not late:
            raise asyncio.CancelledError
        now[0] += seconds + late.pop(0)

    with caplog.at_level(logging.WARNING, logger="app.core.background"):
        with pytest.raises(asyncio.CancelledError):
            await background._watch_loop_lag(clock=lambda: now[0], sleep=sleep)

    lines = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(lines) == 2
    assert "1 more" in lines[1]


@pytest.mark.asyncio
async def test_switched_off_starts_nothing():
    class Off:
        background_tasks_enabled = False

    background.start(Off())
    assert background.running() == 0
    await background.stop()
