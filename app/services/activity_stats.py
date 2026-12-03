"""
ACTIVITY ACROSS ALL LEARNERS (Phase 8): GET /admin/stats/activity, for editors.

    ?days=30  ->  per day: events, active learners, topics / challenges / reviews
                  + the whole range: distinct active learners, events

"Did people learn more after we published the new Compose section?" The
content team's question, and the one query in DevJourney that reads EVERY
learner's history: the reason for the BRIN index and the monthly
partitions (app/models/learning.py).

    WHERE local_date BETWEEN :start AND :end
      -> partition pruning: only the months in the range are opened
      -> BRIN (ix_learning_events_local_date_brin): inside those months, only
         the blocks that hold those dates are read

The days are the LEARNERS' days (local_date), like their streaks: "Tuesday"
is Tuesday where each learner was.

ONE SCAN FOR BOTH ANSWERS: GROUPING SETS
"Per day" and "the whole range" are two GROUP BYs. GROUPING SETS asks for
both in one query (one pass over the rows):

    GROUP BY GROUPING SETS ((local_date), ())
        (local_date)  one row per day
        ()            one more row for everything, with local_date = NULL

The range total of active learners can't be added up from the days (Sara on
Monday and on Tuesday is ONE learner), which is why it needs its own set.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

MAX_DAYS = 90

ACTIVITY_SQL = text(
    """
    SELECT local_date,
           count(*)                                              AS events,
           count(DISTINCT user_id)                               AS learners,
           count(*) FILTER (WHERE kind = 'TOPIC_COMPLETED')      AS topics,
           count(*) FILTER (WHERE kind = 'CHALLENGE_COMPLETED')  AS challenges,
           count(*) FILTER (WHERE kind = 'TOPIC_REVIEWED')       AS reviews
    FROM learning_events
    WHERE local_date BETWEEN :start AND :end
    GROUP BY GROUPING SETS ((local_date), ())
    """
)


@dataclass
class DayActivity:
    date: date
    events: int = 0
    active_learners: int = 0
    topics_completed: int = 0
    challenges_completed: int = 0
    reviews: int = 0


@dataclass
class ActivityStats:
    start: date
    end: date
    active_learners: int
    events: int
    days: list[DayActivity]


async def activity_stats(db: AsyncSession, today: date, days: int) -> ActivityStats:
    """The last `days` days up to `today` (a UTC date), every day listed (0 when quiet)."""
    start = today - timedelta(days=days - 1)
    by_day = {}
    total_learners = 0
    total_events = 0
    for row in await db.execute(ACTIVITY_SQL, {"start": start, "end": today}):
        if row.local_date is None:  # the () grouping set: the whole range
            total_learners = row.learners
            total_events = row.events
            continue
        by_day[row.local_date] = DayActivity(
            date=row.local_date,
            events=row.events,
            active_learners=row.learners,
            topics_completed=row.topics,
            challenges_completed=row.challenges,
            reviews=row.reviews,
        )

    listed = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        listed.append(by_day.get(day, DayActivity(date=day)))
    return ActivityStats(start=start, end=today, active_learners=total_learners, events=total_events, days=listed)
