"""The synthetic data's business date.

The mock systems answer as of this day, so journeys that depend on dates ("last 6 months",
lock-in periods, dispute windows) give the same answer whatever the real date is.
"""

from datetime import date, timedelta

BUSINESS_DATE = date(2026, 12, 1)


def add_working_days(start: date, days: int) -> date:
    d = start
    while days > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            days -= 1
    return d
