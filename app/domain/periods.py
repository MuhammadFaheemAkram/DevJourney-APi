"""
CALENDAR PERIODS on the learner's own calendar (pure date math, no database).

    period_bounds(WEEKLY, date(2026, 12, 3))  ->  (2026-11-30, 2026-12-07)
                                                   Monday      next Monday (EXCLUSIVE)

HALF-OPEN RANGES: [start, end)
The end is the first day AFTER the period. Then:
  - "is day D in it?"   is   start <= D < end   (no "+1 day" anywhere);
  - consecutive periods touch without overlapping: one period's end is the
    next one's start;
  - a month's length never matters (no "is it the 30th or 31st?").
The API shows people the INCLUSIVE last day ("until Sunday 6 Dec"), which is
end - 1 day, computed only when building the response.

WEEKS START ON MONDAY (ISO 8601), the same for everyone for now. A per-user
"first day of week" setting would be a small addition (US users expect
Sunday), noted in docs/PHASE_3_SUMMARY.md.

WHICH "TODAY"? Always the learner's: utc_now() converted to their IANA
time zone (local_today below). At 01:00 in Karachi it is already
Wednesday for them while it is still Tuesday in UTC.
"""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from app.models.enums import GoalPeriod


def local_today(now: datetime, time_zone: str) -> date:
    return now.astimezone(ZoneInfo(time_zone)).date()


def period_bounds(period: GoalPeriod, day: date) -> tuple[date, date]:
    """The [start, end) period that contains `day`."""
    if period == GoalPeriod.DAILY:
        return day, day + timedelta(days=1)
    if period == GoalPeriod.WEEKLY:
        monday = day - timedelta(days=day.weekday())  # weekday(): Monday = 0
        return monday, monday + timedelta(days=7)
    first = day.replace(day=1)
    if first.month == 12:
        next_first = first.replace(year=first.year + 1, month=1)
    else:
        next_first = first.replace(month=first.month + 1)
    return first, next_first
