from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from smb_agent.domain.calendar import free_slots, is_grid_slot

TZ = ZoneInfo("Europe/Paris")
NOW = datetime(2026, 3, 2, 8, 30, tzinfo=TZ)


def test_grid_skips_weekends_bookings_and_past():
    booked = [datetime(2026, 3, 3, 8, tzinfo=TZ)]
    slots = free_slots(date(2026, 3, 2), date(2026, 3, 8), booked, NOW, TZ)
    assert slots[0] == datetime(2026, 3, 2, 10, tzinfo=TZ)  # 08:00 today is in the past
    assert datetime(2026, 3, 3, 8, tzinfo=TZ) not in slots
    assert all(s.weekday() < 5 for s in slots)
    assert len(slots) == 3 + 4 * 4 - 1


def test_part_of_day_filter():
    slots = free_slots(date(2026, 3, 4), date(2026, 3, 4), [], NOW, TZ, "afternoon")
    assert [s.hour for s in slots] == [14, 16]


def test_range_validation():
    with pytest.raises(ValueError):
        free_slots(date(2026, 3, 5), date(2026, 3, 4), [], NOW, TZ)
    with pytest.raises(ValueError):
        free_slots(date(2026, 3, 1), date(2026, 5, 1), [], NOW, TZ)


def test_is_grid_slot_handles_offsets():
    assert is_grid_slot(datetime.fromisoformat("2026-03-05T13:00:00+00:00"), TZ)  # 14:00 Paris
    assert not is_grid_slot(datetime.fromisoformat("2026-03-05T14:30:00+01:00"), TZ)
    assert not is_grid_slot(datetime.fromisoformat("2026-03-07T10:00:00+01:00"), TZ)  # Saturday
