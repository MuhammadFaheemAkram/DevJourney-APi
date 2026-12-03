"""
REVIEW AND PUBLISH (Phase 4): the draft becomes a release only after a
second person looked at it.

    editor  POST /admin/reviews                     "please review the draft" (revision 42)
    admin   GET  /admin/reviews/{id}                the summary + the diff
    admin   POST /admin/reviews/{id}/approve        not their own review (four eyes)
    admin   POST /admin/reviews/{id}/reject         with a comment
    admin   POST /admin/releases {reviewId}         publish: the draft becomes release N

PINNED TO A REVISION
--------------------
A review is for the draft AS IT WAS at one revision. Every draft edit
bumps the revision, so an edit made after the submit (or after the
approval) makes the review STALE: approving or publishing it answers 409
REVIEW_STALE. What gets published is always exactly what was reviewed,
never "what was reviewed plus whatever someone changed afterwards".

At most ONE review is open at a time: submitting a new one SUPERSEDES the
older open one (it's about an older revision anyway).

THE PUBLISH IS ONE TRANSACTION
------------------------------
    catalog lock -> check the review -> publish_content() (upserts,
    retirements, release row) -> review = PUBLISHED -> audit row -> COMMIT
If anything fails, nothing happened: no half-published catalog, no review
marked PUBLISHED for a release that doesn't exist.
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, ConflictError, ForbiddenError, NotFoundError
from app.domain.content_diff import diff
from app.models import AuditAction, AuditLogEntry, ContentReview, ReviewStatus, User, UserRole
from app.services.audit import record
from app.services.catalog_import import ImportResult, load_published_content, publish_content, take_publish_lock
from app.services.draft_service import (
    DraftInvalidError,
    assemble_draft,
    ensure_draft,
    open_draft_for_reading,
    problems_as_errors,
    supersede_open_reviews,
)

REVIEW_LIST_LIMIT = 50
AUDIT_PAGE_DEFAULT = 50


class ReviewStaleError(ConflictError):
    code = "REVIEW_STALE"


class ReviewStateError(ConflictError):
    """Approving a rejected review, publishing one that isn't approved, ..."""

    code = "REVIEW_STATE"


class NothingToReviewError(BusinessRuleError):
    code = "NOTHING_TO_REVIEW"


class ReviewService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    # ------------------------------------------------------------- editor

    async def submit(self, note: str | None) -> ContentReview:
        await take_publish_lock(self.db)
        workspace = await ensure_draft(self.db)
        content, problems = await assemble_draft(self.db)
        if content is None:
            raise DraftInvalidError("Fix the draft before submitting it.", errors=problems_as_errors(problems))
        changes = diff(await load_published_content(self.db), content)
        if changes["isEmpty"]:
            raise NothingToReviewError("The draft is the same as the published catalog: nothing to review.")

        await supersede_open_reviews(self.db)
        review = ContentReview(
            draft_revision=workspace.revision,
            status=ReviewStatus.SUBMITTED,
            summary=changes["summary"],
            note=note,
            submitted_by=self.user_id,
            submitted_at=clock.utc_now(),
        )
        self.db.add(review)
        await self.db.flush()  # review.id is needed for the audit row
        record(
            self.db,
            self.user_id,
            AuditAction.REVIEW_SUBMITTED,
            "review",
            str(review.id),
            details={"draftRevision": workspace.revision, "summary": changes["summary"]},
        )
        await self.db.commit()
        return review

    # ------------------------------------------------------------- reading

    async def list(self, status: ReviewStatus | None) -> list[ContentReview]:
        query = select(ContentReview)
        if status is not None:
            query = query.where(ContentReview.status == status)
        query = query.order_by(ContentReview.submitted_at.desc(), ContentReview.id).limit(REVIEW_LIST_LIMIT)
        return list(await self.db.scalars(query))

    async def get(self, review_id: uuid.UUID) -> tuple[ContentReview, int, dict | None]:
        """(review, current draft revision, the diff to look at, if the review is still current)."""
        review = await self._find(review_id)
        workspace = await open_draft_for_reading(self.db)
        changes = None
        is_open = review.status in (ReviewStatus.SUBMITTED, ReviewStatus.APPROVED)
        if is_open and review.draft_revision == workspace.revision:
            content, _problems = await assemble_draft(self.db)
            if content is not None:
                changes = diff(await load_published_content(self.db), content)
        return review, workspace.revision, changes

    # ------------------------------------------------------------- admin

    async def approve(self, review_id: uuid.UUID, comment: str | None) -> ContentReview:
        return await self._decide(review_id, ReviewStatus.APPROVED, comment)

    async def reject(self, review_id: uuid.UUID, comment: str) -> ContentReview:
        return await self._decide(review_id, ReviewStatus.REJECTED, comment)

    async def _decide(self, review_id: uuid.UUID, decision: ReviewStatus, comment: str | None) -> ContentReview:
        await take_publish_lock(self.db)
        review = await self._find(review_id)
        if review.status != ReviewStatus.SUBMITTED:
            raise ReviewStateError(f"This review is {review.status.value}; only a SUBMITTED review can be decided.")
        if review.submitted_by == self.user_id:
            # FOUR EYES: the point of a review is a SECOND person.
            raise ForbiddenError("You can't review your own submission: ask another admin.")
        workspace = await ensure_draft(self.db)
        if decision == ReviewStatus.APPROVED and workspace.revision != review.draft_revision:
            raise ReviewStaleError(
                f"The draft changed after this review was submitted (revision {review.draft_revision} -> "
                f"{workspace.revision}). Submit a new review."
            )

        review.status = decision
        review.reviewed_by = self.user_id
        review.reviewed_at = clock.utc_now()
        review.review_comment = comment
        action = AuditAction.REVIEW_APPROVED if decision == ReviewStatus.APPROVED else AuditAction.REVIEW_REJECTED
        record(self.db, self.user_id, action, "review", str(review.id), details={"comment": comment})
        await self.db.commit()
        return review

    async def publish(self, review_id: uuid.UUID, note: str | None) -> tuple[ContentReview, ImportResult]:
        await take_publish_lock(self.db)
        review = await self._find(review_id)
        if review.status != ReviewStatus.APPROVED:
            raise ReviewStateError(f"This review is {review.status.value}; only an APPROVED review can be published.")
        workspace = await ensure_draft(self.db)
        if workspace.revision != review.draft_revision:
            raise ReviewStaleError(
                f"The draft changed after this review was approved (revision {review.draft_revision} -> "
                f"{workspace.revision}). Submit and approve it again."
            )
        content, problems = await assemble_draft(self.db)
        if content is None:  # can't happen for an approved, current review; checked anyway
            raise DraftInvalidError("The draft isn't valid.", errors=problems_as_errors(problems))

        result = await publish_content(self.db, content, note=note or review.note, published_by=self.user_id)
        review.status = ReviewStatus.PUBLISHED
        review.release = result.release
        workspace.based_on_release = result.release
        record(
            self.db,
            self.user_id,
            AuditAction.RELEASE_PUBLISHED,
            "release",
            str(result.release),
            details={
                "reviewId": str(review.id),
                "changed": result.changed,
                "counts": result.counts,
                "changedRows": result.changed_rows,
                "retired": result.retired,
            },
        )
        await self.db.commit()
        return review, result

    async def _find(self, review_id: uuid.UUID) -> ContentReview:
        review = await self.db.get(ContentReview, review_id, populate_existing=True)
        if review is None:
            raise NotFoundError("Review not found.")
        return review


class AdminService:
    """Roles and the audit log (admin only)."""

    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id

    async def find_users(self, email: str | None, role: UserRole | None) -> list[User]:
        query = select(User)
        if email is not None:
            query = query.where(User.email == email.strip().lower())
        if role is not None:
            query = query.where(User.role == role)
        return list(await self.db.scalars(query.order_by(User.email).limit(50)))

    async def set_role(self, target_id: uuid.UUID, role: UserRole) -> User:
        if target_id == self.user_id:
            # An admin demoting themselves could leave NO admin at all; and a
            # role change should always be someone ELSE's decision.
            raise ForbiddenError("You can't change your own role.")
        target = await self.db.get(User, target_id, with_for_update=True)
        if target is None:
            raise NotFoundError("User not found.")
        if target.role == role:
            return target  # nothing to change, nothing to log
        before = {"role": target.role.value}
        target.role = role
        record(self.db, self.user_id, AuditAction.ROLE_CHANGED, "user", str(target.id), before=before, after={"role": role.value})
        await self.db.commit()
        return target

    async def audit(
        self,
        entity_kind: str | None,
        entity_id: str | None,
        actor_id: uuid.UUID | None,
        action: AuditAction | None,
        before_id: int | None,
        limit: int,
    ) -> tuple[list[AuditLogEntry], int | None]:
        """
        Newest first, KEYSET paged by id (like the notes list): "?before=812"
        means "entries older than 812". Returns (entries, the next `before`).
        """
        query = select(AuditLogEntry)
        if entity_kind is not None:
            query = query.where(AuditLogEntry.entity_kind == entity_kind)
        if entity_id is not None:
            query = query.where(AuditLogEntry.entity_id == entity_id)
        if actor_id is not None:
            query = query.where(AuditLogEntry.actor_id == actor_id)
        if action is not None:
            query = query.where(AuditLogEntry.action == action)
        if before_id is not None:
            query = query.where(AuditLogEntry.id < before_id)
        rows = list(await self.db.scalars(query.order_by(AuditLogEntry.id.desc()).limit(limit + 1)))
        next_before = None
        if len(rows) > limit:  # one extra row = "there is another page"
            rows = rows[:limit]
            next_before = rows[-1].id
        return rows, next_before
