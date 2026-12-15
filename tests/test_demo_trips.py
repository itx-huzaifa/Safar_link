from datetime import date, timedelta
from collections import Counter

from scripts.seed_demo_trips import SCHEDULE, trip_dates


def test_demo_schedule_spans_seven_upcoming_dates():
    today = date(2026, 12, 15)
    assert trip_dates(today) == [today + timedelta(days=i) for i in range(1, 8)]


def test_demo_schedule_has_twelve_unique_existing_route_templates():
    assert len(SCHEDULE) == 12
    assert len({route_code for route_code, _ in SCHEDULE}) == 12
    assert {offset for _, offset in SCHEDULE} == set(range(1, 8))
    assert all(1 <= offset <= 7 for _, offset in SCHEDULE)
    assert set(Counter(offset for _, offset in SCHEDULE).values()) == {1, 2}
