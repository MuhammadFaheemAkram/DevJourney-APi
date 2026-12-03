"""
JSON shapes for Phase 3: goals, streaks, the dashboard and analytics.

DATES vs INSTANTS
Periods and days are CALENDAR DATES on the learner's calendar ("2026-11-30"),
not instants: "this week" starts on Monday where the learner lives, so a
date travels as "YYYY-MM-DD" without a time or a Z. Instants (createdAt,
updatedAt) stay ISO-8601 UTC with a Z, as everywhere else.
"""

import uuid
from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from app.models.enums import Difficulty, GoalMode, GoalPeriod
from app.models.goal import GOAL_TITLE_LENGTH, MAX_GOAL_TARGET
from app.schemas.common import CamelModel, ClientDateTime, UtcDateTime
from app.schemas.learning import NoteResponse, StrictModel

GoalTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=GOAL_TITLE_LENGTH)]


# ---------------------------------------------------------------------- goals


class GoalWrite(StrictModel):
    """
    PUT /me/goals/{id}: create or update (the id is the phone's UUID).
    Last write wins by `updatedAt`, like notes.
    """

    title: GoalTitle
    period: GoalPeriod
    mode: GoalMode = Field(
        description="MANUAL: you set the count. TOPICS / CHALLENGES / MINUTES: counted automatically from your learning."
    )
    target_count: int = Field(ge=1, le=MAX_GOAL_TARGET)
    created_at: ClientDateTime | None = None
    updated_at: ClientDateTime


class GoalProgressWrite(StrictModel):
    """
    PUT /me/goals/{id}/progress (MANUAL goals): the NEW count, not "+1".

    An absolute count is idempotent: sent twice it's still 3, so the outbox
    can retry. "+1" sent twice would be +2. `occurredAt` picks the period
    (a tap at 23:50 that syncs after midnight still counts for that day).
    """

    count: int = Field(ge=0, le=MAX_GOAL_TARGET)
    occurred_at: ClientDateTime


class GoalResponse(CamelModel):
    id: uuid.UUID
    title: str
    period: GoalPeriod
    mode: GoalMode
    target_count: int
    current_count: int = Field(description="In the CURRENT period. A new period starts at 0 by itself.")
    is_completed: bool
    progress_percent: int = Field(description="0-100, rounded down, capped at 100.")
    period_start: date
    period_last_day: date = Field(description="The last day of the current period (inclusive): 'until Sunday'.")
    created_at: UtcDateTime
    updated_at: UtcDateTime
    deleted_at: UtcDateTime | None


class GoalsSummary(CamelModel):
    completed_count: int
    total_count: int


# --------------------------------------------------------------------- streak


class StreakResponse(CamelModel):
    current_days: int = Field(description="Consecutive learning days up to today, or up to yesterday if not yet today.")
    longest_days: int
    learned_today: bool
    at_risk: bool = Field(description="Alive thanks to yesterday, but nothing learned today yet.")
    last_learning_date: date | None


# ------------------------------------------------------------------ dashboard


class ActiveRoadmap(CamelModel):
    id: str
    title: str
    completed_topic_count: int
    topic_count: int
    completion_percent: int


class RecommendedTopic(CamelModel):
    id: str
    title: str
    roadmap_id: str
    section_title: str
    difficulty: Difficulty
    estimated_minutes: int


class OpenChallenge(CamelModel):
    id: str
    title: str
    difficulty: Difficulty
    status: str = Field(description="IN_PROGRESS or NOT_STARTED (the ones you started come first).")


class DashboardResponse(CamelModel):
    """GET /me/dashboard: everything the Dashboard screen shows, in one call."""

    today: date
    streak: StreakResponse
    topics_completed_today: int
    completed_topic_count: int
    total_topic_count: int
    active_roadmap: ActiveRoadmap | None
    recommended_topic: RecommendedTopic | None = Field(
        description="Phase 5: the first topic of the active roadmap's path you can start now (every prerequisite done)."
    )
    reviews_due: int = Field(description="Phase 5: spaced reviews due today (GET /me/reviews/due).")
    recent_notes: list[NoteResponse]
    open_challenges: list[OpenChallenge]
    goals: GoalsSummary


# ------------------------------------------------------------------ analytics


class AnalyticsRange(StrEnum):
    """
    CALENDAR ranges start on a boundary (this Monday, the 1st); ROLLING ones
    end today and look back N days. "This week" on a Tuesday has 2 days of
    data; "last 7 days" always has 7. Both apps used rolling windows; a
    weekly goal is calendar-based, so the Analytics screen can show either.
    """

    WEEK = "WEEK"
    MONTH = "MONTH"
    LAST_7_DAYS = "LAST_7_DAYS"
    LAST_30_DAYS = "LAST_30_DAYS"


class DayResponse(CamelModel):
    date: date
    topics_completed: int
    challenges_completed: int
    topics_reviewed: int = Field(description="Spaced reviews that day (Phase 5). They count as learning, not minutes.")
    minutes: int


class AnalyticsTotals(CamelModel):
    topics_completed: int = Field(description="Distinct topics: one topic completed on two days counts once.")
    challenges_completed: int
    minutes: int
    learning_days: int = Field(description="Days with a completion or a spaced review.")
    topics_reviewed: int = Field(description="Spaced reviews in the range (each review counts).")


class AnalyticsResponse(CamelModel):
    range: AnalyticsRange
    start_date: date
    last_date: date = Field(description="Inclusive. For WEEK/MONTH it can be after today (future days are 0).")
    today: date
    days: list[DayResponse] = Field(description="One entry per day, oldest first, zeros included.")
    totals: AnalyticsTotals
    streak: StreakResponse
    completed_topic_count: int = Field(description="Overall, in the current catalog.")
    total_topic_count: int
    completion_percent: int
    goals: GoalsSummary
