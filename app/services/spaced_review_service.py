"""
SPACED REVIEW (Phase 5): completed topics come back for a quick review
after 1, 3, 7 and 21 days (app/models/learning.py, TopicReview).

    complete a topic           -> review due tomorrow           (progress_service.py)
    GET  /me/reviews/due       -> what's due today, most overdue first
    POST /me/reviews/{topicId} -> REMEMBERED: next, longer gap; after 21 days: GRADUATED
                                  FORGOT: back to 1 day
    uncomplete the topic       -> its review is removed

THE LADDER (step = the gap in use)
    completed          step 0, due in 1 day
    remembered at 0    step 1, due in 3 days
    remembered at 1    step 2, due in 7 days
    remembered at 2    step 3, due in 21 days
    remembered at 3    graduated (due_on NULL)
    forgot, any step   step 0, due in 1 day

DAYS, NOT HOURS: "due" is a calendar day on the LEARNER's calendar, like
streaks and goals. Reviewing at 23:50 or 00:10 matters for the day it
lands on, not for a 24-hour timer.

RETRIES ARE SAFE: an outbox may send the same review twice. A review whose
occurredAt is not newer than the last one recorded is a replay: the
current schedule comes back, nothing moves (the same rule as progress).

A REVIEW IS LEARNING: it writes a TOPIC_REVIEWED event, so a review-only
day keeps the streak alive (app/services/activity.py). It is never a
completion: goals and "topics done" don't count it.
"""

import uuid
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, NotFoundError
from app.domain.client_time import accept_history_time
from app.domain.periods import local_today
from app.models import LearningEvent, LearningEventKind, ReviewResult, Topic, TopicReview, User, UserSettings
from app.schemas.graph import DueReview, DueReviewsResponse, ReviewWrite, TopicReviewResponse
from app.services.catalog_service import CatalogService

REVIEW_INTERVALS_DAYS = (1, 3, 7, 21)
LAST_STEP = len(REVIEW_INTERVALS_DAYS) - 1
DUE_LIST_LIMIT = 20


class ReviewNotDueError(BusinessRuleError):
    code = "REVIEW_NOT_DUE"


def review_response(row: TopicReview) -> TopicReviewResponse:
    return TopicReviewResponse(
        topic_id=row.topic_id,
        step=row.step,
        due_on=row.due_on,
        is_graduated=row.due_on is None,
        reviewed_count=row.reviewed_count,
        last_result=row.last_result,
        last_reviewed_at=row.last_reviewed_at,
    )


async def schedule_first_review(db: AsyncSession, user_id: uuid.UUID, topic_id: str, completed_on: date) -> None:
    """
    A topic was completed on `completed_on` (the learner's day): its first
    review is the next day. An uncomplete deletes the row, so a topic
    completed again starts the ladder over; ON CONFLICT only makes a
    racing second write harmless (it resets to step 0 too).
    """
    first_due = completed_on + timedelta(days=REVIEW_INTERVALS_DAYS[0])
    statement = insert(TopicReview).values(user_id=user_id, topic_id=topic_id, step=0, due_on=first_due)
    statement = statement.on_conflict_do_update(
        index_elements=["user_id", "topic_id"],
        set_={"step": 0, "due_on": first_due, "graduated_at": None, "last_result": None},
    )
    await db.execute(statement)


async def cancel_reviews(db: AsyncSession, user_id: uuid.UUID, topic_id: str) -> None:
    """The topic was uncompleted: there's nothing to review any more."""
    await db.execute(delete(TopicReview).where(TopicReview.user_id == user_id, TopicReview.topic_id == topic_id))


async def count_due_reviews(db: AsyncSession, user_id: uuid.UUID, today: date) -> int:
    """Due today or earlier, live topics only (a retired topic isn't reviewed). One query."""
    count = await db.scalar(
        select(func.count())
        .select_from(TopicReview)
        .join(Topic, Topic.id == TopicReview.topic_id)
        .where(
            TopicReview.user_id == user_id,
            TopicReview.due_on <= today,
            Topic.retired_in_release.is_(None),
        )
    )
    return count or 0


class SpacedReviewService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def due(self, limit: int = DUE_LIST_LIMIT) -> DueReviewsResponse:
        snapshot = await CatalogService(self.db).snapshot()
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        today = local_today(clock.utc_now(), settings_row.time_zone)
        rows = await self.db.scalars(
            select(TopicReview)
            .where(TopicReview.user_id == self.user_id, TopicReview.due_on <= today)
            .order_by(TopicReview.due_on, TopicReview.topic_id)
        )
        items = []
        for row in rows:
            topic = snapshot.topics_by_id.get(row.topic_id)
            if topic is None:
                continue  # retired: no review
            next_interval = None
            if row.step < LAST_STEP:
                next_interval = REVIEW_INTERVALS_DAYS[row.step + 1]
            items.append(
                DueReview(
                    topic_id=topic.id,
                    title=topic.title,
                    roadmap_id=topic.roadmap_id,
                    roadmap_title=topic.roadmap_title,
                    estimated_minutes=topic.estimated_minutes,
                    step=row.step,
                    due_on=row.due_on,
                    overdue_days=(today - row.due_on).days,
                    next_interval_days=next_interval,
                )
            )
        return DueReviewsResponse(today=today, due_count=len(items), items=items[:limit])

    async def review(self, topic_id: str, data: ReviewWrite) -> TopicReviewResponse:
        snapshot = await CatalogService(self.db).snapshot()  # first: it ends with a ROLLBACK
        if topic_id not in snapshot.topics_by_id:
            raise NotFoundError("Topic not found.")
        occurred_at = accept_history_time(data.occurred_at, clock.utc_now())
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        zone = ZoneInfo(settings_row.time_zone)

        row = (
            await self.db.scalars(
                select(TopicReview)
                .where(TopicReview.user_id == self.user_id, TopicReview.topic_id == topic_id)
                .with_for_update()  # two devices reviewing at once: one at a time
                .execution_options(populate_existing=True)
            )
        ).first()
        if row is None:
            raise NotFoundError("Only completed topics are reviewed: complete this topic first.")
        if row.last_reviewed_at is not None and occurred_at <= row.last_reviewed_at:
            current = review_response(row)  # built BEFORE the rollback, which expires `row`
            await self.db.rollback()
            return current  # a replay (or older): nothing moves

        day = occurred_at.astimezone(zone).date()
        if row.due_on is None:
            raise ReviewNotDueError("This topic has graduated: no more reviews.")
        if row.due_on > day:
            raise ReviewNotDueError(f"This review is due on {row.due_on.isoformat()}.")

        self._apply(row, data.result, occurred_at, day)
        self.db.add(
            LearningEvent(
                user_id=self.user_id,
                kind=LearningEventKind.TOPIC_REVIEWED,
                topic_id=topic_id,
                occurred_at=occurred_at,
                local_date=day,
            )
        )
        await self.db.commit()
        return review_response(row)

    @staticmethod
    def _apply(row: TopicReview, result: ReviewResult, occurred_at: datetime, day: date) -> None:
        """The ladder in the module docstring."""
        if result == ReviewResult.REMEMBERED:
            if row.step >= LAST_STEP:
                row.due_on = None
                row.graduated_at = occurred_at
            else:
                row.step = row.step + 1
                row.due_on = day + timedelta(days=REVIEW_INTERVALS_DAYS[row.step])
        else:
            row.step = 0
            row.due_on = day + timedelta(days=REVIEW_INTERVALS_DAYS[0])
        row.reviewed_count = row.reviewed_count + 1
        row.last_reviewed_at = occurred_at
        row.last_result = result
