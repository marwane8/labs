"""Business-day calendar. Settlement is T+N *business* days, not calendar days."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Iterable

from .trace import trace


class BusinessCalendar:
    def __init__(self, holidays: Iterable[date] = ()):
        self.holidays = frozenset(holidays)

    def is_business_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays

    def add_business_days(self, d: date, n: int) -> date:
        step = 1 if n >= 0 else -1
        remaining = abs(n)
        while remaining:
            d += timedelta(days=step)
            if self.is_business_day(d):
                remaining -= 1
        return d

    def settle_date(self, trade_date: date, cycle: int = 1) -> date:
        settle = self.add_business_days(trade_date, cycle)
        trace("Calendar", f"T+{cycle} from {trade_date:%a %Y-%m-%d} -> {settle:%a %Y-%m-%d}")
        return settle


# NYSE full-day closures for 2026.
US_2026 = BusinessCalendar(
    [
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
    ]
)
