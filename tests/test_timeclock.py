"""Regression coverage for payroll-calendar and wall-clock boundaries."""
from datetime import date
import unittest

from app import timeclock


class CalendarTests(unittest.TestCase):
    def schedule(self, frequency="weekly", **overrides):
        return timeclock.schedule_values({
            "name": "Fixture", "employer": "Fixture Florist", "zone": "America/New_York", "jurisdiction": "US-SC",
            "currency": "USD", "frequency": frequency, "anchor": "2026-01-31", **overrides,
        })

    def test_calendar_clamps_month_end_and_generates_anchored_periods(self):
        cases = (
            ("weekly", "2026-02-04", "2026-01-31", "2026-02-07"),
            ("biweekly", "2026-02-16", "2026-02-14", "2026-02-28"),
            ("semimonthly", "2026-02-24", "2026-02-16", "2026-03-01"),
            ("monthly", "2026-02-28", "2026-02-28", "2026-03-31"),
        )
        for frequency, target, first, last in cases:
            with self.subTest(frequency=frequency):
                self.assertEqual(timeclock.period_bounds(self.schedule(frequency), date.fromisoformat(target)),
                                 (date.fromisoformat(first), date.fromisoformat(last)))
        self.assertIsNone(timeclock.period_bounds(self.schedule("custom"), date(2026, 2, 1)))

    def test_workday_split_and_dst_count_actual_elapsed_seconds(self):
        schedule = self.schedule(day_time="04:00", week_start=6, week_time="01:30")
        cases = (("2026-03-08T00:00:00-05:00", "2026-03-08T05:00:00-04:00", 14400),
                 ("2026-11-01T00:00:00-04:00", "2026-11-01T05:00:00-05:00", 21600))
        for started, ended, expected in cases:
            with self.subTest(started=started):
                a, b = map(timeclock.timestamp, (started, ended))
                card = {"zone": schedule["zone"], "started": a, "ended": b}
                parts = list(timeclock.segments(card, [], schedule, a, b))
                self.assertEqual(sum(stop - start for _, _, _, start, stop, _, _ in parts), expected)
                self.assertEqual(len({workday for _, workday, *_ in parts}), 2)
                self.assertEqual(len({week for _, _, week, *_ in parts}), 2)
                self.assertTrue(all(left[4] == right[3] for left, right in zip(parts, parts[1:])))
        fall = timeclock.timestamp("2026-11-01T01:10:00-05:00")
        self.assertEqual(timeclock.workweek(schedule, fall), date(2026, 11, 1))
