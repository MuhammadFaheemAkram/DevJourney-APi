"""
GOALS: periods on the learner's calendar, lazy rollover, automatic progress.

    GET    /me/goals                  my live goals, each with its CURRENT period's count
    PUT    /me/goals/{id}             create or update (last write wins by updatedAt)
    DELETE /me/goals/{id}             ?occurredAt=  (soft delete)
    PUT    /me/goals/{id}/progress    MANUAL goals: {count, occurredAt}

HOW A GOAL'S CURRENT COUNT IS FOUND (goal_responses)
  1. today = now in the learner's zone; period = period_bounds(goal.period, today)
  2. MANUAL goals: the goal_period_counts row for (goal, period, start); no row = 0
     (that's the whole "rollover": a new week has no row yet)
  3. TOPICS / CHALLENGES / MINUTES: computed from learning_events in the
     period's dates (app/services/activity.py), each topic once
For a whole list this is THREE queries, not one per goal: all goals, all
the manual counts they need, and all completions since the earliest
period start; Python sorts them into goals.
"""

import uuid
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from app.domain.client_time import accept_history_time, clamp_to_now
from app.domain.periods import local_today, period_bounds
from app.models import Goal, GoalMode, GoalPeriodCount, LearningEventKind, User, UserSettings
from app.schemas.insights import GoalProgressWrite, GoalResponse, GoalsSummary, GoalWrite
from app.services.activity import completions_between


def percent_capped(count: int, target: int) -> int:
    return min(100, count * 100 // target)


async def goal_responses(db: AsyncSession, user_id: uuid.UUID, goals: list[Goal], today: date) -> list[GoalResponse]:
    """Every goal with its current period's count, in a fixed number of queries."""
    if not goals:
        return []

    bounds = {}
    for goal in goals:
        bounds[goal.id] = period_bounds(goal.period, today)

    # 2. MANUAL counts: one query for all of them.
    manual_ids = []
    for goal in goals:
        if goal.mode == GoalMode.MANUAL:
            manual_ids.append(goal.id)
    manual_counts: dict[tuple, int] = {}
    if manual_ids:
        earliest = min(bounds[goal_id][0] for goal_id in manual_ids)
        rows = await db.scalars(
            select(GoalPeriodCount).where(
                GoalPeriodCount.goal_id.in_(manual_ids), GoalPeriodCount.period_start >= earliest
            )
        )
        for row in rows:
            manual_counts[(row.goal_id, row.period, row.period_start)] = row.count

    # 3. AUTOMATIC counts: one query for every completion since the earliest period start.
    auto_goals = []
    for goal in goals:
        if goal.mode != GoalMode.MANUAL:
            auto_goals.append(goal)
    completions = []
    if auto_goals:
        earliest = min(bounds[goal.id][0] for goal in auto_goals)
        latest = max(bounds[goal.id][1] for goal in auto_goals)
        completions = await completions_between(db, user_id, earliest, latest)

    results = []
    for goal in goals:
        start, end = bounds[goal.id]
        if goal.mode == GoalMode.MANUAL:
            count = manual_counts.get((goal.id, goal.period, start), 0)
        else:
            count = _automatic_count(goal.mode, completions, start, end)
        results.append(
            GoalResponse(
                id=goal.id,
                title=goal.title,
                period=goal.period,
                mode=goal.mode,
                target_count=goal.target_count,
                current_count=count,
                is_completed=count >= goal.target_count,
                progress_percent=percent_capped(count, goal.target_count),
                period_start=start,
                period_last_day=date.fromordinal(end.toordinal() - 1),
                created_at=goal.created_at,
                updated_at=goal.updated_at,
                deleted_at=goal.deleted_at,
            )
        )
    return results


def _automatic_count(mode: GoalMode, completions: list, start: date, end: date) -> int:
    topics: dict[str, int] = {}  # topic id -> minutes (each topic once per period)
    challenges = set()
    for completion in completions:
        if not start <= completion.day < end:
            continue
        if completion.kind == LearningEventKind.TOPIC_COMPLETED:
            topics[completion.target_id] = completion.minutes
        else:
            challenges.add(completion.target_id)
    if mode == GoalMode.TOPICS:
        return len(topics)
    if mode == GoalMode.CHALLENGES:
        return len(challenges)
    return sum(topics.values())  # MINUTES


class GoalService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def today(self) -> date:
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        return local_today(clock.utc_now(), settings_row.time_zone)

    async def list(self) -> list[GoalResponse]:
        today = await self.today()
        goals = list(await self.db.scalars(self._live_goals().order_by(Goal.created_at, Goal.id)))
        return await goal_responses(self.db, self.user_id, goals, today)

    async def summary(self, today: date) -> GoalsSummary:
        goals = list(await self.db.scalars(self._live_goals()))
        responses = await goal_responses(self.db, self.user_id, goals, today)
        completed = 0
        for response in responses:
            if response.is_completed:
                completed = completed + 1
        return GoalsSummary(completed_count=completed, total_count=len(responses))

    async def put(self, goal_id: uuid.UUID, data: GoalWrite) -> GoalResponse:
        now = clock.utc_now()
        updated_at = clamp_to_now(data.updated_at, now)
        created_at = updated_at
        if data.created_at is not None:
            created_at = min(clamp_to_now(data.created_at, now), updated_at)

        # The same "insert, else lock" + last-write-wins as notes (app/services/note_service.py).
        statement = (
            insert(Goal)
            .values(
                id=goal_id,
                user_id=self.user_id,
                title=data.title,
                period=data.period,
                mode=data.mode,
                target_count=data.target_count,
                created_at=created_at,
                updated_at=updated_at,
            )
            .on_conflict_do_nothing()
            .returning(Goal)
        )
        goal = (await self.db.scalars(statement)).first()
        if goal is None:
            goal = await self._lock(goal_id)
            if goal.user_id != self.user_id:
                raise ConflictError("This goal id is already in use.")
            if updated_at > goal.updated_at:
                goal.title = data.title
                goal.period = data.period
                goal.mode = data.mode
                goal.target_count = data.target_count
                goal.updated_at = updated_at
                goal.deleted_at = None
        await self.db.commit()
        return (await goal_responses(self.db, self.user_id, [goal], await self.today()))[0]

    async def delete(self, goal_id: uuid.UUID, occurred_at: datetime | None) -> None:
        now = clock.utc_now()
        deleted_at = now if occurred_at is None else clamp_to_now(occurred_at, now)
        goal = (
            await self.db.scalars(
                select(Goal).where(Goal.id == goal_id, Goal.user_id == self.user_id).with_for_update()
            )
        ).first()
        if goal is not None and goal.deleted_at is None and deleted_at > goal.updated_at:
            goal.deleted_at = deleted_at
            goal.updated_at = deleted_at
        await self.db.commit()

    async def set_progress(self, goal_id: uuid.UUID, data: GoalProgressWrite) -> GoalResponse:
        goal = (
            await self.db.scalars(self._live_goals().where(Goal.id == goal_id))
        ).first()
        if goal is None:
            raise NotFoundError("Goal not found.")
        if goal.mode != GoalMode.MANUAL:
            raise BusinessRuleError("This goal counts automatically from your learning; its count can't be set.")

        occurred_at = accept_history_time(data.occurred_at, clock.utc_now())
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        day = local_today(occurred_at, settings_row.time_zone)  # the period it happened in
        period_start = period_bounds(goal.period, day)[0]
        # Same as the apps: the count never goes above the target.
        count = min(data.count, goal.target_count)

        statement = (
            insert(GoalPeriodCount)
            .values(goal_id=goal.id, period=goal.period, period_start=period_start, count=count, changed_at=occurred_at)
            .on_conflict_do_nothing()
            .returning(GoalPeriodCount)
        )
        row = (await self.db.scalars(statement)).first()
        if row is None:
            row = (
                await self.db.scalars(
                    select(GoalPeriodCount)
                    .where(
                        GoalPeriodCount.goal_id == goal.id,
                        GoalPeriodCount.period == goal.period,
                        GoalPeriodCount.period_start == period_start,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).one()
            if occurred_at > row.changed_at:
                row.count = count
                row.changed_at = occurred_at
        await self.db.commit()
        return (await goal_responses(self.db, self.user_id, [goal], await self.today()))[0]

    # ------------------------------------------------------------ helpers

    def _live_goals(self):
        return select(Goal).where(Goal.user_id == self.user_id, Goal.deleted_at.is_(None))

    async def _lock(self, goal_id: uuid.UUID) -> Goal:
        return (
            await self.db.scalars(
                select(Goal).where(Goal.id == goal_id).with_for_update().execution_options(populate_existing=True)
            )
        ).one()
