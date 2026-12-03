"""
THE DASHBOARD AND ANALYTICS (Phase 3): read-only summaries of the catalog,
my progress and my history.

    GET /me/dashboard                     everything the Dashboard screen shows
    GET /me/analytics?range=WEEK          a chart's worth of days + totals

Android's Dashboard was 100% static (a hard-coded 7-day streak and 42%);
iOS computed it on the phone. Now both get it from here, with the same rules.

WHICH ROADMAP IS "ACTIVE"? (one rule for both apps)
  1. the roadmap you SELECTED in settings, unless you finished it;
  2. else the roadmap you're furthest along in, but not finished (iOS's rule);
  3. else the first roadmap you haven't finished;
  4. else none: you finished everything.
The RECOMMENDED topic is the first topic of that roadmap, in path order,
that you haven't completed. (Phase 5 makes it prerequisite-aware.)

COST: a fixed number of queries, none per topic, goal or day. Measured:
11 for the dashboard (login check, newest release, settings, my topic
state, streak, today's completions, notes, challenge attempts, goals,
manual goal counts, goal completions), 10 for analytics. The catalog
itself comes from memory.
"""

import uuid
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.domain.periods import local_today, period_bounds
from app.models import ChallengeAttempt, ChallengeStatus, GoalPeriod, Note, User, UserSettings
from app.schemas.catalog import RoadmapDetail
from app.schemas.insights import (
    ActiveRoadmap,
    AnalyticsRange,
    AnalyticsResponse,
    AnalyticsTotals,
    DashboardResponse,
    DayResponse,
    OpenChallenge,
    RecommendedTopic,
    StreakResponse,
)
from app.schemas.learning import NoteResponse
from app.services.activity import Streak, daily_activity, distinct_totals, learning_streak
from app.services.catalog_service import CatalogService, CatalogSnapshot
from app.services.goal_service import GoalService
from app.services.learner_view_service import count_done, my_topic_state, percent_down

RECENT_NOTES = 3
OPEN_CHALLENGES = 3


def streak_response(streak: Streak) -> StreakResponse:
    return StreakResponse(
        current_days=streak.current,
        longest_days=streak.longest,
        learned_today=streak.learned_today,
        at_risk=streak.at_risk,
        last_learning_date=streak.last_learning_date,
    )


def range_bounds(range_: AnalyticsRange, today: date) -> tuple[date, date]:
    """[start, end) of an analytics range (half-open, like app/domain/periods.py)."""
    if range_ == AnalyticsRange.WEEK:
        return period_bounds(GoalPeriod.WEEKLY, today)
    if range_ == AnalyticsRange.MONTH:
        return period_bounds(GoalPeriod.MONTHLY, today)
    tomorrow = today + timedelta(days=1)
    if range_ == AnalyticsRange.LAST_7_DAYS:
        return today - timedelta(days=6), tomorrow
    return today - timedelta(days=29), tomorrow  # LAST_30_DAYS


def choose_active_roadmap(
    snapshot: CatalogSnapshot, completed: dict, selected_id: str | None
) -> tuple[RoadmapDetail, int] | None:
    """The rule in the module docstring. Returns (roadmap, completed topic count)."""
    done_by_id = {}
    for roadmap in snapshot.roadmaps:
        done_by_id[roadmap.id] = count_done(roadmap, completed)

    def unfinished(roadmap: RoadmapDetail) -> bool:
        return done_by_id[roadmap.id] < roadmap.topic_count

    selected = snapshot.roadmaps_by_id.get(selected_id) if selected_id else None
    if selected is not None and unfinished(selected):
        return selected, done_by_id[selected.id]

    best = None
    best_fraction = 0.0
    for roadmap in snapshot.roadmaps:  # catalog order: ties go to the earlier roadmap
        fraction = done_by_id[roadmap.id] / roadmap.topic_count
        if unfinished(roadmap) and fraction > best_fraction:
            best = roadmap
            best_fraction = fraction
    if best is not None:
        return best, done_by_id[best.id]

    for roadmap in snapshot.roadmaps:
        if unfinished(roadmap):
            return roadmap, done_by_id[roadmap.id]
    return None


class InsightsService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__
        self.goals = GoalService(db, user)  # built now, while `user` is still loaded

    async def dashboard(self) -> DashboardResponse:
        snapshot = await CatalogService(self.db).snapshot()  # first: it ends with a ROLLBACK
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        today = local_today(clock.utc_now(), settings_row.time_zone)

        completed, _bookmarked = await my_topic_state(self.db, self.user_id)
        streak = await learning_streak(self.db, self.user_id, today)
        topics_today, _challenges, _minutes, _days = await distinct_totals(
            self.db, self.user_id, today, today + timedelta(days=1)
        )

        completed_in_catalog = 0
        for topic_id in completed:
            if topic_id in snapshot.topics_by_id:
                completed_in_catalog = completed_in_catalog + 1

        active = None
        recommended = None
        choice = choose_active_roadmap(snapshot, completed, settings_row.selected_roadmap_id)
        if choice is not None:
            roadmap, done = choice
            active = ActiveRoadmap(
                id=roadmap.id,
                title=roadmap.title,
                completed_topic_count=done,
                topic_count=roadmap.topic_count,
                completion_percent=percent_down(done, roadmap.topic_count),
            )
            recommended = self._first_unfinished_topic(roadmap, completed)

        return DashboardResponse(
            today=today,
            streak=streak_response(streak),
            topics_completed_today=topics_today,
            completed_topic_count=completed_in_catalog,
            total_topic_count=len(snapshot.topics_by_id),
            active_roadmap=active,
            recommended_topic=recommended,
            recent_notes=await self._recent_notes(),
            open_challenges=await self._open_challenges(snapshot),
            goals=await self.goals.summary(today),
        )

    async def analytics(self, range_: AnalyticsRange) -> AnalyticsResponse:
        snapshot = await CatalogService(self.db).snapshot()
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        today = local_today(clock.utc_now(), settings_row.time_zone)
        start, end = range_bounds(range_, today)

        days = []
        for day in await daily_activity(self.db, self.user_id, start, end):
            days.append(
                DayResponse(
                    date=day.day,
                    topics_completed=day.topics_completed,
                    challenges_completed=day.challenges_completed,
                    minutes=day.minutes,
                )
            )
        topics, challenges, minutes, learning_days = await distinct_totals(self.db, self.user_id, start, end)

        completed, _bookmarked = await my_topic_state(self.db, self.user_id)
        completed_in_catalog = 0
        for topic_id in completed:
            if topic_id in snapshot.topics_by_id:
                completed_in_catalog = completed_in_catalog + 1
        total = len(snapshot.topics_by_id)

        return AnalyticsResponse(
            range=range_,
            start_date=start,
            last_date=end - timedelta(days=1),
            today=today,
            days=days,
            totals=AnalyticsTotals(
                topics_completed=topics, challenges_completed=challenges, minutes=minutes, learning_days=learning_days
            ),
            streak=streak_response(await learning_streak(self.db, self.user_id, today)),
            completed_topic_count=completed_in_catalog,
            total_topic_count=total,
            completion_percent=percent_down(completed_in_catalog, total),
            goals=await self.goals.summary(today),
        )

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _first_unfinished_topic(roadmap: RoadmapDetail, completed: dict) -> RecommendedTopic | None:
        for section in roadmap.sections:
            for topic in section.topics:
                if topic.id not in completed:
                    return RecommendedTopic(
                        id=topic.id,
                        title=topic.title,
                        roadmap_id=roadmap.id,
                        section_title=section.title,
                        difficulty=topic.difficulty,
                        estimated_minutes=topic.estimated_minutes,
                    )
        return None

    async def _recent_notes(self) -> list[NoteResponse]:
        rows = await self.db.scalars(
            select(Note)
            .where(Note.user_id == self.user_id, Note.deleted_at.is_(None))
            .order_by(Note.updated_at.desc(), Note.id.desc())
            .limit(RECENT_NOTES)
        )
        notes = []
        for row in rows:
            notes.append(NoteResponse.model_validate(row))
        return notes

    async def _open_challenges(self, snapshot: CatalogSnapshot) -> list[OpenChallenge]:
        """Started ones first, then not started, in catalog order; completed ones never."""
        statuses = {}
        for attempt in await self.db.scalars(select(ChallengeAttempt).where(ChallengeAttempt.user_id == self.user_id)):
            statuses[attempt.challenge_id] = attempt.status

        started = []
        not_started = []
        for challenge in snapshot.challenges:
            status = statuses.get(challenge.id, ChallengeStatus.NOT_STARTED)
            item = OpenChallenge(id=challenge.id, title=challenge.title, difficulty=challenge.difficulty, status=status)
            if status == ChallengeStatus.IN_PROGRESS:
                started.append(item)
            elif status == ChallengeStatus.NOT_STARTED:
                not_started.append(item)
        return (started + not_started)[:OPEN_CHALLENGES]
