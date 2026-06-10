"""#101 — clock injection into system prompts.

Models have no clock; live failure was Buddy greeting "Morning Joshua!" at
6:53 PM. clock_block() renders the live local time as a system-prompt
section; system_with_clock() appends it to a static agent prompt. The
datetime is injectable so these tests are deterministic.
"""

from __future__ import annotations

import datetime
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pytest

from agents.prompts import SYSTEM_PROMPTS, clock_block, system_with_clock


_TZ = datetime.timezone(datetime.timedelta(hours=1), "WAT")


def test_clock_block_renders_full_stamp():
    now = datetime.datetime(2026, 6, 10, 18, 53, tzinfo=_TZ)
    block = clock_block(now)
    assert "## Current date & time" in block
    assert "Wednesday, June 10, 2026 at 6:53 PM (WAT)" in block


def test_clock_block_midnight_renders_12_am():
    now = datetime.datetime(2026, 6, 10, 0, 5, tzinfo=_TZ)
    assert "12:05 AM" in clock_block(now)


def test_clock_block_noon_renders_12_pm():
    now = datetime.datetime(2026, 6, 10, 12, 0, tzinfo=_TZ)
    assert "12:00 PM" in clock_block(now)


def test_clock_block_no_leading_zero_on_hour_or_day():
    now = datetime.datetime(2026, 7, 4, 9, 7, tzinfo=_TZ)
    block = clock_block(now)
    assert "July 4, 2026 at 9:07 AM" in block
    assert "09:07" not in block
    assert "July 04" not in block


def test_clock_block_defaults_to_live_local_time():
    """No injected datetime -> the block carries the current year (the one
    assertion that stays true on any machine without faking the clock)."""
    year = datetime.datetime.now().astimezone().year
    assert str(year) in clock_block()


@pytest.mark.parametrize("name", list(SYSTEM_PROMPTS))
def test_system_with_clock_appends_to_every_agent(name):
    now = datetime.datetime(2026, 6, 10, 18, 53, tzinfo=_TZ)
    full = system_with_clock(name, now)
    assert full.startswith(SYSTEM_PROMPTS[name])
    assert full.endswith(clock_block(now))
    # The static dict itself must stay clock-free (registry metadata).
    assert "## Current date & time" not in SYSTEM_PROMPTS[name]
