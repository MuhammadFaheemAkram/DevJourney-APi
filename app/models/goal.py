"""
GOALS (Phase 3): "complete 1 topic a day", "study 5 hours a week".

    goals                one row per goal (client UUID, last write wins, tombstone)
    goal_period_counts   the count of a MANUAL goal in ONE period

WHAT WAS WRONG IN THE APPS
Both apps stored `currentCount` ON the goal row. Two problems:
  - it never reset: a "daily" goal at 3/3 stayed "done" forever;
  - it wasn't linked to learning: completing a topic didn't move
    "1 topic a day"; the learner had to tap "+1" as well.

LAZY ROLLOVER: NO MIDNIGHT JOB
The obvious fix is a job that resets every daily goal at midnight. But
midnight happens 24+ times a day (one per time zone), a missed run leaves
stale counts, and it writes millions of rows to say "0". Instead, nothing
is ever reset:
  - the CURRENT period is computed from "now" in the learner's zone
    (app/domain/periods.py) every time a goal is read;
  - a MANUAL goal's count is stored PER PERIOD (goal_period_counts). A new
    day simply has no row yet, which reads as 0. Old periods stay as history.
  - an AUTOMATIC goal (TOPICS, CHALLENGES, MINUTES) stores no count at all:
    it is computed from learning_events in the period's dates.
So a "rollover" is just time passing. Android analogy: deriving UI state
from data + the current time in a ViewModel, instead of a WorkManager job
that rewrites the database at midnight.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, Date, DateTime, Enum, ForeignKey, Index, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import GoalMode, GoalPeriod

GOAL_TITLE_LENGTH = 120
MAX_GOAL_TARGET = 10_000  # 10,000 minutes a month is ~5.5 hours a day: plenty


class Goal(Base):
    """
    Same write rules as a note (app/models/learning.py): the phone's UUID,
    `updated_at` decides last-write-wins, `deleted_at` is a tombstone.
    """

    __tablename__ = "goals"
    __table_args__ = (
        CheckConstraint(f"target_count BETWEEN 1 AND {MAX_GOAL_TARGET}", name="target_count_range"),
        CheckConstraint("created_at <= updated_at", name="created_before_updated"),
        # "My live goals": a small partial index (deleted goals never listed).
        Index("ix_goals_user_live", "user_id", postgresql_where="deleted_at IS NULL"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(GOAL_TITLE_LENGTH))
    period: Mapped[GoalPeriod] = mapped_column(Enum(GoalPeriod, name="goal_period"))
    mode: Mapped[GoalMode] = mapped_column(Enum(GoalMode, name="goal_mode"))
    target_count: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __mapper_args__ = {"eager_defaults": True}


class GoalPeriodCount(Base):
    """
    A MANUAL goal's count in one period, e.g. (goal, WEEKLY, 2026-11-30) = 2.

    `period` is part of the key: if the learner changes a goal from DAILY to
    WEEKLY, Monday's DAILY count must not be read as the week's count.
    `changed_at` = client time of the last write that won (last write wins).
    """

    __tablename__ = "goal_period_counts"
    __table_args__ = (CheckConstraint("count >= 0", name="count_not_negative"),)

    goal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("goals.id", ondelete="CASCADE"), primary_key=True)
    period: Mapped[GoalPeriod] = mapped_column(Enum(GoalPeriod, name="goal_period"), primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
