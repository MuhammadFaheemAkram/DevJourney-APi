"""
THE CONTENT MANAGEMENT SYSTEM (Phase 4): where editors change the catalog
before it is published.

    draft_workspace   ONE row: the draft's revision counter
    draft_entities    the draft copy of the catalog, one row per entity
    content_reviews   "please review the draft at revision 42" (like a pull request)
    audit_log         who changed what, when, with before/after (append-only)

THE FLOW
    editor:  edits draft entities (If-Match on each one)  -> draft revision 42
    editor:  submits a review  -> pinned to revision 42
    admin:   reads the diff (draft vs published), approves (not their own!)
    admin:   publishes -> the draft becomes catalog release N (one transaction)
Any edit AFTER the approval moves the draft to revision 43, and the
approval no longer matches: the admin must review again. What gets
published is always exactly what was reviewed.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Enum, ForeignKey, Identity, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.catalog import SLUG_LENGTH
from app.models.enums import AuditAction, DraftKind, ReviewStatus


class DraftWorkspace(Base):
    """
    Exactly one row (id = 1, a CHECK makes sure).

        revision          +1 on EVERY draft change. A review pins it; a
                          publish checks it hasn't moved since.
        based_on_release  the release the draft started from / was last
                          published as

    Every draft write first takes the CATALOG LOCK (the publish advisory
    lock, app/services/catalog_import.py), then bumps the revision. So
    draft writes, review decisions and publishes happen one at a time: the
    revision has no races, and a publish can't slip in between an edit's
    check and its write. At editor scale (a few people), one lock is plenty.
    """

    __tablename__ = "draft_workspace"
    __table_args__ = (CheckConstraint("id = 1", name="single_row"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(BigInteger)
    based_on_release: Mapped[int | None] = mapped_column(Integer)


class DraftEntity(Base):
    """
    One catalog entity in the draft: a roadmap, section, topic, resource or challenge.

        (kind, id)   "topic", "android-room": the same ids as the catalog
        parent_id    section -> roadmap, topic -> section, resource -> topic,
                     challenge -> topic (or NULL: "Two Sum" has no topic)
        position     order among its siblings (0, 1, 2 ...)
        data         the entity's OWN fields as JSON, exactly as in the content
                     files ({"title": ..., "estimatedMinutes": 40, ...}),
                     checked by the Fields models in app/domain/content.py
        version      +1 on every change: the ETag for If-Match

    WHY JSONB AND NOT FIVE DRAFT TABLES? The draft is never queried by its
    fields (no "all draft topics under 30 minutes"); it is read whole,
    checked with the same Pydantic models as the files, and published. One
    generic table keeps the draft code to one path for all five kinds.
    The published catalog keeps its typed tables, where queries do happen.
    """

    __tablename__ = "draft_entities"
    __table_args__ = (
        CheckConstraint("position >= 0", name="position_not_negative"),
        Index("ix_draft_entities_parent", "parent_id"),
    )

    kind: Mapped[DraftKind] = mapped_column(
        Enum(DraftKind, name="draft_kind", values_callable=lambda kinds: [kind.value for kind in kinds]),
        primary_key=True,
    )
    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    parent_id: Mapped[str | None] = mapped_column(String(SLUG_LENGTH))
    position: Mapped[int] = mapped_column(Integer)
    data: Mapped[dict] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ContentReview(Base):
    """
    A request to publish the draft AS IT WAS at `draft_revision`.

    FOUR EYES: the admin who approves must not be the person who submitted.
    The summary (counts of added/changed/removed per kind) is stored so the
    review list shows what it was about, even after the draft moves on.
    """

    __tablename__ = "content_reviews"
    __table_args__ = (Index("ix_content_reviews_status", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    draft_revision: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[ReviewStatus] = mapped_column(Enum(ReviewStatus, name="review_status"))
    summary: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)  # the submitter's description
    submitted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_comment: Mapped[str | None] = mapped_column(Text)
    release: Mapped[int | None] = mapped_column(Integer)  # set when PUBLISHED


class AuditLogEntry(Base):
    """
    APPEND-ONLY: one row per change made through the CMS (and per publish),
    written IN THE SAME TRANSACTION as the change, so the log can never miss
    a change or record one that rolled back.

        actor_id       who (NULL = the command-line import, an operator)
        action         DRAFT_UPDATED, REVIEW_APPROVED, RELEASE_PUBLISHED ...
        entity_kind/id what it was about (e.g. "topic", "android-room")
        before/after   the entity's JSON before and after (NULL on create /
                       delete): "what exactly did they change?" answers itself
        details        anything else (review id, release number, counts)
        request_id     the X-Request-ID: links the entry to the server's logs
    """

    __tablename__ = "audit_log"
    __table_args__ = (Index("ix_audit_log_entity", "entity_kind", "entity_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[AuditAction] = mapped_column(Enum(AuditAction, name="audit_action"))
    entity_kind: Mapped[str | None] = mapped_column(String(20))
    entity_id: Mapped[str | None] = mapped_column(String(SLUG_LENGTH + 40))
    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)
    details: Mapped[dict | None] = mapped_column(JSONB)
    request_id: Mapped[str | None] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
