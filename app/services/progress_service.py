"""
TOPIC PROGRESS and CHALLENGE ATTEMPTS: last-write-wins registers + history.

    PUT  /me/progress/topics/{id}   {completed, occurredAt}
    POST /me/progress/batch         {items: [...]}  all or nothing
    PUT  /me/challenges/{id}        {status, solutionNotes, occurredAt}
    GET  /me/progress               everything (the apps' download)

ONE WRITE, STEP BY STEP (set_topic)
-----------------------------------
    1. the topic must exist in the PUBLISHED catalog (the in-memory snapshot)
    2. check the client's time (app/domain/client_time.py)
    3. INSERT the row ... ON CONFLICT DO NOTHING RETURNING
         a row came back  -> it's new: our state is the state. Done.
         nothing came back -> the row exists: go to 4
    4. SELECT ... FOR UPDATE: lock the row, then compare times
         occurredAt <= changed_at -> STALE: a newer change already won;
                                     change nothing, return the current state
         occurredAt >  changed_at -> apply it
    5. if the state really CHANGED (not completed -> completed, or back),
       append a learning event (the history); Phase 5: completing schedules
       the first SPACED REVIEW, uncompleting removes it (spaced_review_service.py)
    6. COMMIT

WHY "INSERT, ELSE LOCK" AND NOT "SELECT, THEN INSERT OR UPDATE"?
Two requests for a never-touched topic (two phones, or an outbox retry
racing the original) would both SELECT "no row", both INSERT, and one would
crash on the primary key. INSERT ... ON CONFLICT DO NOTHING can't crash:
the second one WAITS for the first to commit, then sees the row and takes
the "exists" path. And FOR UPDATE makes the compare-and-change in step 4
happen one request at a time per row (a read-modify-write needs a lock;
ConnectHub's refresh-token rotation used the same idea).

THE BATCH ("Mark section complete")
-----------------------------------
Android sent one write per topic: lose the network half-way and the
section is half done. Here it's one transaction: every item is checked
first (unknown topic -> 422 for the whole batch, nothing written), then
applied, then ONE commit.
The items are processed in TOPIC-ID ORDER. Two batches locking the same
rows in different orders can DEADLOCK (A holds x, wants y; B holds y,
wants x). If everyone locks in the same order, that can't happen.
"""

import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, NotFoundError
from app.domain.client_time import accept_history_time
from app.models import (
    ChallengeAttempt,
    ChallengeStatus,
    LearningEvent,
    LearningEventKind,
    TopicProgress,
    User,
    UserSettings,
)
from app.schemas.learning import (
    ChallengeAttemptResponse,
    ChallengeAttemptUpdate,
    ProgressResponse,
    TopicProgressBatch,
    TopicProgressResponse,
    TopicProgressUpdate,
)
from app.services.catalog_service import CatalogService
from app.services.spaced_review_service import cancel_reviews, schedule_first_review


def topic_progress_response(row: TopicProgress) -> TopicProgressResponse:
    return TopicProgressResponse(
        topic_id=row.topic_id,
        is_completed=row.completed_at is not None,
        completed_at=row.completed_at,
        changed_at=row.changed_at,
    )


class ProgressService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        # Keep the id itself: the catalog snapshot ends a transaction with
        # ROLLBACK, which EXPIRES loaded objects like `user`. Reading
        # user.id afterwards would need a hidden query (MissingGreenlet).
        self.user_id: uuid.UUID = user.id

    # ------------------------------------------------------------- topics

    async def set_topic(self, topic_id: str, data: TopicProgressUpdate) -> TopicProgressResponse:
        await self._require_topics([topic_id])
        now = clock.utc_now()
        occurred_at = accept_history_time(data.occurred_at, now)
        zone = await self._time_zone()

        row = await self._apply_topic(topic_id, data.completed, occurred_at, zone)
        await self.db.commit()
        return topic_progress_response(row)

    async def set_topics(self, batch: TopicProgressBatch) -> list[TopicProgressResponse]:
        topic_ids = []
        for item in batch.items:
            topic_ids.append(item.topic_id)
        await self._require_topics(topic_ids)

        # Check EVERY time before writing anything: all or nothing.
        now = clock.utc_now()
        times = {}
        for item in batch.items:
            times[item.topic_id] = accept_history_time(item.occurred_at, now)
        zone = await self._time_zone()

        results = {}
        for item in sorted(batch.items, key=lambda each: each.topic_id):  # one lock order for everyone
            row = await self._apply_topic(item.topic_id, item.completed, times[item.topic_id], zone)
            results[item.topic_id] = topic_progress_response(row)
        await self.db.commit()

        # Answer in the order the app sent them.
        ordered = []
        for item in batch.items:
            ordered.append(results[item.topic_id])
        return ordered

    async def _apply_topic(self, topic_id: str, completed: bool, occurred_at: datetime, zone: ZoneInfo) -> TopicProgress:
        completed_at = occurred_at if completed else None
        statement = (
            insert(TopicProgress)
            .values(user_id=self.user_id, topic_id=topic_id, completed_at=completed_at, changed_at=occurred_at)
            .on_conflict_do_nothing()
            .returning(TopicProgress)
        )
        created = (await self.db.scalars(statement)).first()
        if created is not None:
            if completed:
                self._record(LearningEventKind.TOPIC_COMPLETED, occurred_at, zone, topic_id=topic_id)
                await self._schedule_review(topic_id, occurred_at, zone)
            return created

        row = (
            await self.db.scalars(
                select(TopicProgress)
                .where(TopicProgress.user_id == self.user_id, TopicProgress.topic_id == topic_id)
                .with_for_update()
                .execution_options(populate_existing=True)  # the locked, fresh values
            )
        ).one()
        if occurred_at <= row.changed_at:
            return row  # stale (or the same request again): the newer state stays

        row.changed_at = occurred_at
        was_completed = row.completed_at is not None
        if completed and not was_completed:
            row.completed_at = occurred_at
            self._record(LearningEventKind.TOPIC_COMPLETED, occurred_at, zone, topic_id=topic_id)
            await self._schedule_review(topic_id, occurred_at, zone)
        elif not completed and was_completed:
            row.completed_at = None
            self._record(LearningEventKind.TOPIC_UNCOMPLETED, occurred_at, zone, topic_id=topic_id)
            await cancel_reviews(self.db, self.user_id, topic_id)  # nothing to review any more
        # completed again while completed: keep the FIRST completion time, no event.
        return row

    async def _schedule_review(self, topic_id: str, occurred_at: datetime, zone: ZoneInfo) -> None:
        """Phase 5: a completed topic comes back for a spaced review tomorrow (spaced_review_service.py)."""
        await schedule_first_review(self.db, self.user_id, topic_id, occurred_at.astimezone(zone).date())

    # --------------------------------------------------------- challenges

    async def set_challenge(self, challenge_id: str, data: ChallengeAttemptUpdate) -> ChallengeAttemptResponse:
        snapshot = await CatalogService(self.db).snapshot()
        if challenge_id not in snapshot.challenges_by_id:
            raise NotFoundError("Challenge not found.")
        occurred_at = accept_history_time(data.occurred_at, clock.utc_now())
        zone = await self._time_zone()
        is_done = data.status == ChallengeStatus.COMPLETED

        statement = (
            insert(ChallengeAttempt)
            .values(
                user_id=self.user_id,
                challenge_id=challenge_id,
                status=data.status,
                solution_notes=data.solution_notes,
                completed_at=occurred_at if is_done else None,
                changed_at=occurred_at,
            )
            .on_conflict_do_nothing()
            .returning(ChallengeAttempt)
        )
        row = (await self.db.scalars(statement)).first()
        if row is not None:
            if is_done:
                self._record(LearningEventKind.CHALLENGE_COMPLETED, occurred_at, zone, challenge_id=challenge_id)
        else:
            row = (
                await self.db.scalars(
                    select(ChallengeAttempt)
                    .where(ChallengeAttempt.user_id == self.user_id, ChallengeAttempt.challenge_id == challenge_id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            ).one()
            if occurred_at > row.changed_at:
                was_done = row.status == ChallengeStatus.COMPLETED
                row.status = data.status
                row.solution_notes = data.solution_notes
                row.changed_at = occurred_at
                if is_done and not was_done:
                    row.completed_at = occurred_at
                    self._record(LearningEventKind.CHALLENGE_COMPLETED, occurred_at, zone, challenge_id=challenge_id)
                elif was_done and not is_done:
                    # NEW: reopening is possible (Android's status could only move forward).
                    row.completed_at = None
                    self._record(LearningEventKind.CHALLENGE_REOPENED, occurred_at, zone, challenge_id=challenge_id)

        await self.db.commit()
        return ChallengeAttemptResponse.model_validate(row)

    # -------------------------------------------------------------- reads

    async def get_all(self) -> ProgressResponse:
        progress_rows = await self.db.scalars(
            select(TopicProgress)
            .where(TopicProgress.user_id == self.user_id, TopicProgress.completed_at.is_not(None))
            .order_by(TopicProgress.completed_at, TopicProgress.topic_id)
        )
        completed = []
        for row in progress_rows:
            completed.append(topic_progress_response(row))

        attempt_rows = await self.db.scalars(
            select(ChallengeAttempt)
            .where(ChallengeAttempt.user_id == self.user_id)
            .order_by(ChallengeAttempt.changed_at.desc(), ChallengeAttempt.challenge_id)
        )
        attempts = []
        for row in attempt_rows:
            attempts.append(ChallengeAttemptResponse.model_validate(row))
        return ProgressResponse(completed_topics=completed, challenge_attempts=attempts)

    # ------------------------------------------------------------ helpers

    async def _require_topics(self, topic_ids: list[str]) -> None:
        """Every id must be a topic of the PUBLISHED catalog (from memory: no query per id)."""
        snapshot = await CatalogService(self.db).snapshot()
        unknown = []
        for topic_id in topic_ids:
            if topic_id not in snapshot.topics_by_id:
                unknown.append(topic_id)
        if len(topic_ids) == 1 and unknown:
            raise NotFoundError("Topic not found.")
        if unknown:
            raise BusinessRuleError("Unknown topics: " + ", ".join(unknown) + ". Nothing was saved.")

    async def _time_zone(self) -> ZoneInfo:
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        return ZoneInfo(settings_row.time_zone)

    def _record(
        self,
        kind: LearningEventKind,
        occurred_at: datetime,
        zone: ZoneInfo,
        topic_id: str | None = None,
        challenge_id: str | None = None,
    ) -> None:
        """Append one history row (written at the next flush, inside the same transaction)."""
        self.db.add(
            LearningEvent(
                user_id=self.user_id,
                kind=kind,
                topic_id=topic_id,
                challenge_id=challenge_id,
                occurred_at=occurred_at,
                # The learner's calendar day at that moment (app/models/learning.py).
                local_date=occurred_at.astimezone(zone).date(),
            )
        )
