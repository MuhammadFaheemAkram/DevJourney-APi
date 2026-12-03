"""
READING THE LEARNING HISTORY (learning_events, Phase 2): streaks, goal
progress and analytics all come from here.

ONE RULE FOR "WHAT YOU DID"
A completion event counts as learning on its day, even if the topic was
uncompleted later. Undoing changes your CURRENT progress (topic_progress),
not your PAST: you did study Room on Tuesday. That's exactly the bug both
apps had (one overwritten completedAt per topic, so un-complete + re-complete
erased Tuesday from the streak), and the reason the history table exists.
Within one window a topic counts ONCE (completing Room on Tuesday and again
on Thursday is one topic this week, but two learning days).

    learning days     days with at least one TOPIC_COMPLETED, CHALLENGE_COMPLETED
                      or (Phase 5) TOPIC_REVIEWED
    streak            consecutive learning days ending today (or yesterday)

A SPACED REVIEW IS LEARNING, NOT A COMPLETION (Phase 5): a day with only a
review keeps the streak and counts as a learning day, but it adds no
"topics completed", no minutes and nothing to goals. Reviewing Room again
is practice, not a new topic.

These are plain async functions over a session; GoalService and
InsightsService share them.
"""

import uuid
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import Date, case, cast, func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import LearningEvent, LearningEventKind, Topic

COMPLETION_KINDS = (LearningEventKind.TOPIC_COMPLETED, LearningEventKind.CHALLENGE_COMPLETED)
LEARNING_KINDS = COMPLETION_KINDS + (LearningEventKind.TOPIC_REVIEWED,)  # what makes a learning day


@dataclass
class Streak:
    current: int  # consecutive learning days ending today, or yesterday (see at_risk)
    longest: int
    learned_today: bool
    last_learning_date: date | None

    @property
    def at_risk(self) -> bool:
        """Alive thanks to yesterday, but nothing yet today: Phase 7's evening reminder."""
        return self.current > 0 and not self.learned_today


# GAPS AND ISLANDS
# ----------------
# Number the learning days in order (ROW_NUMBER) and subtract that number
# from the date. Consecutive days give the SAME result; a gap changes it:
#
#     local_date   row_number   local_date - row_number   (the "island")
#     Nov 27       1            Nov 26                    A
#     Nov 28       2            Nov 26                    A
#     Nov 29       3            Nov 26                    A
#     Dec 01       4            Nov 27                    B   <- Nov 30 missing
#     Dec 02       5            Nov 27                    B
#
# GROUP BY island -> each run of consecutive days with its first day, last
# day and length. One query, whatever the history's size; no loop day by day.
STREAK_SQL = text(
    """
    WITH learning_days AS (
        SELECT DISTINCT local_date
        FROM learning_events
        WHERE user_id = :user_id
          AND kind IN ('TOPIC_COMPLETED', 'CHALLENGE_COMPLETED', 'TOPIC_REVIEWED')
          AND local_date <= :today
    ),
    islands AS (
        SELECT local_date,
               local_date - CAST(ROW_NUMBER() OVER (ORDER BY local_date) AS integer) AS island
        FROM learning_days
    )
    SELECT MIN(local_date) AS first_day, MAX(local_date) AS last_day, COUNT(*) AS length
    FROM islands
    GROUP BY island
    ORDER BY last_day DESC
    """
)


async def learning_streak(db: AsyncSession, user_id: uuid.UUID, today: date) -> Streak:
    runs = list(await db.execute(STREAK_SQL, {"user_id": user_id, "today": today}))
    if not runs:
        return Streak(current=0, longest=0, learned_today=False, last_learning_date=None)

    longest = 0
    for run in runs:
        longest = max(longest, run.length)
    newest = runs[0]  # ORDER BY last_day DESC
    learned_today = newest.last_day == today
    current = 0
    # TODAY'S GRACE: a streak that reached yesterday is still alive today
    # (you have until midnight). Android's calculator had no grace: its
    # streak showed 0 every morning until you learned something.
    if newest.last_day >= today - timedelta(days=1):
        current = newest.length
    return Streak(current=current, longest=longest, learned_today=learned_today, last_learning_date=newest.last_day)


@dataclass
class Completion:
    """One thing completed (or reviewed) on one day (already distinct per day)."""

    day: date
    kind: LearningEventKind
    target_id: str  # the topic or challenge id
    minutes: int  # the topic's estimate; 0 for challenges


async def completions_between(
    db: AsyncSession,
    user_id: uuid.UUID,
    start: date,
    end: date,
    kinds: tuple[LearningEventKind, ...] = COMPLETION_KINDS,
) -> list[Completion]:
    """
    Distinct (day, kind, target) events with start <= day < end, oldest first.
    Completions only by default (goals); pass LEARNING_KINDS to add reviews.
    """
    target = func.coalesce(LearningEvent.topic_id, LearningEvent.challenge_id)
    rows = await db.execute(
        select(
            LearningEvent.local_date,
            LearningEvent.kind,
            target.label("target_id"),
            func.coalesce(Topic.estimated_minutes, 0).label("minutes"),
        )
        .distinct()
        .outerjoin(Topic, Topic.id == LearningEvent.topic_id)
        .where(
            LearningEvent.user_id == user_id,
            LearningEvent.kind.in_(kinds),
            LearningEvent.local_date >= start,
            LearningEvent.local_date < end,
        )
        .order_by(LearningEvent.local_date, target)
    )
    results = []
    for day, kind, target_id, minutes in rows:
        results.append(Completion(day=day, kind=kind, target_id=target_id, minutes=minutes))
    return results


@dataclass
class DayActivity:
    day: date
    topics_completed: int
    challenges_completed: int
    topics_reviewed: int  # Phase 5: spaced reviews (no minutes: they're quick)
    minutes: int


async def daily_activity(db: AsyncSession, user_id: uuid.UUID, start: date, end: date) -> list[DayActivity]:
    """
    One row for EVERY day in [start, end), zeros included: a chart needs the
    empty days too. generate_series() makes the list of days in SQL, and the
    LEFT JOIN keeps the days with no learning (COALESCE turns their NULLs into 0).
    """
    per_day = (
        select(
            LearningEvent.local_date.label("day"),
            LearningEvent.kind,
            func.coalesce(LearningEvent.topic_id, LearningEvent.challenge_id).label("target_id"),
            func.coalesce(Topic.estimated_minutes, 0).label("minutes"),
        )
        .distinct()
        .outerjoin(Topic, Topic.id == LearningEvent.topic_id)
        .where(
            LearningEvent.user_id == user_id,
            LearningEvent.kind.in_(LEARNING_KINDS),
            LearningEvent.local_date >= start,
            LearningEvent.local_date < end,
        )
        .subquery()
    )
    days = select(
        cast(
            func.generate_series(start, end - timedelta(days=1), literal_column("interval '1 day'")),
            Date,
        ).label("day")
    ).subquery()
    is_topic = per_day.c.kind == LearningEventKind.TOPIC_COMPLETED
    is_challenge = per_day.c.kind == LearningEventKind.CHALLENGE_COMPLETED
    is_review = per_day.c.kind == LearningEventKind.TOPIC_REVIEWED
    rows = await db.execute(
        select(
            days.c.day,
            func.count(case((is_topic, 1))).label("topics"),
            func.count(case((is_challenge, 1))).label("challenges"),
            func.count(case((is_review, 1))).label("reviews"),
            # minutes: completed topics only (a review isn't the topic again)
            func.coalesce(func.sum(case((is_topic, per_day.c.minutes), else_=0)), 0).label("minutes"),
        )
        .select_from(days)
        .outerjoin(per_day, per_day.c.day == days.c.day)
        .group_by(days.c.day)
        .order_by(days.c.day)
    )
    results = []
    for day, topics, challenges, reviews, minutes in rows:
        results.append(
            DayActivity(
                day=day,
                topics_completed=topics,
                challenges_completed=challenges,
                topics_reviewed=reviews,
                minutes=minutes,
            )
        )
    return results


@dataclass
class Totals:
    topics_completed: int  # distinct topics: one topic completed on two days counts once
    challenges_completed: int
    minutes: int
    learning_days: int  # completions OR reviews
    reviews: int  # review events (two reviews of one topic on two days = 2)


async def distinct_totals(db: AsyncSession, user_id: uuid.UUID, start: date, end: date) -> Totals:
    """Everything learned in [start, end), each completed topic counted once."""
    events = await completions_between(db, user_id, start, end, kinds=LEARNING_KINDS)
    topics: dict[str, int] = {}
    challenges = set()
    days = set()
    reviews = 0
    for event in events:
        days.add(event.day)
        if event.kind == LearningEventKind.TOPIC_COMPLETED:
            topics[event.target_id] = event.minutes
        elif event.kind == LearningEventKind.CHALLENGE_COMPLETED:
            challenges.add(event.target_id)
        else:
            reviews = reviews + 1
    return Totals(
        topics_completed=len(topics),
        challenges_completed=len(challenges),
        minutes=sum(topics.values()),
        learning_days=len(days),
        reviews=reviews,
    )
