"""
The CMS's JSON shapes (Phase 4, under /api/v1/admin; editors and admins only).
See app/services/draft_service.py and app/services/review_service.py.
"""

import uuid
from datetime import date
from typing import Annotated, Any

from pydantic import ConfigDict, Field, StrictInt, StringConstraints

from app.models.enums import AuditAction, DraftKind, ReviewStatus, UserRole
from app.schemas.common import CamelModel, UtcDateTime

ReviewNote = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


# ------------------------------------------------------------------- draft


class DraftEntityWrite(CamelModel):
    """
    PUT /admin/draft/{kind}/{id}. `data` = the entity's own fields, exactly
    as in the content files (camelCase), e.g. for a topic:
    {"title": "Room", "difficulty": "INTERMEDIATE", "estimatedMinutes": 40,
     "description": "...", "objectives": ["..."]}
    """

    model_config = ConfigDict(extra="forbid")

    parent_id: str | None = Field(
        default=None,
        max_length=60,
        description="section -> roadmap, topic -> section, resource -> topic, challenge -> topic or null; "
        "roadmap: null. Changing it MOVES the entity.",
    )
    # StrictInt: Pydantic would otherwise read `false` as 0 and `true` as 1
    # (Phase 8, found by Schemathesis). A boolean here is a CMS bug.
    position: StrictInt | None = Field(
        default=None,
        ge=0,
        le=100_000,
        description="Sort key among its siblings (ties: by id). Omit: keep it, or go last under a new parent.",
    )
    data: dict[str, Any]


class DraftEntityResponse(CamelModel):
    kind: DraftKind
    id: str
    parent_id: str | None
    position: int
    data: dict[str, Any]
    version: int = Field(description='Also the ETag: "v{version}". Send it back in If-Match.')
    updated_by: uuid.UUID | None
    updated_at: UtcDateTime


class DraftOverviewResponse(CamelModel):
    revision: int = Field(description="+1 on every draft change; reviews are pinned to one.")
    based_on_release: int | None
    has_changes: bool = Field(description="Publishing now would change the catalog.")
    problems: list[str] = Field(description="Why the draft can't be submitted yet (empty = it can).")
    summary: dict[str, dict[str, int]] | None = Field(
        description='{"topic": {"added": 1, "changed": 2, "removed": 0}, ...}; null while there are problems.'
    )


class DraftDiffResponse(CamelModel):
    """The draft compared with the published catalog (app/domain/content_diff.py)."""

    revision: int
    is_empty: bool
    summary: dict[str, dict[str, int]]
    kinds: dict[str, dict[str, list[dict[str, Any]]]]


# ----------------------------------------------------------------- reviews


class ReviewSubmit(CamelModel):
    model_config = ConfigDict(extra="forbid")

    note: ReviewNote | None = Field(default=None, description="What this change is about, for the reviewer.")


class ReviewApprove(CamelModel):
    model_config = ConfigDict(extra="forbid")

    comment: ReviewNote | None = None


class ReviewReject(CamelModel):
    model_config = ConfigDict(extra="forbid")

    comment: ReviewNote = Field(description="Required: tell the editor what to fix.")


class ReviewResponse(CamelModel):
    id: uuid.UUID
    status: ReviewStatus
    draft_revision: int
    summary: dict[str, dict[str, int]]
    note: str | None
    submitted_by: uuid.UUID | None
    submitted_at: UtcDateTime
    reviewed_by: uuid.UUID | None
    reviewed_at: UtcDateTime | None
    review_comment: str | None
    release: int | None = Field(description="The release it became, once PUBLISHED.")


class ReviewDetailResponse(ReviewResponse):
    current_draft_revision: int
    is_current: bool = Field(description="The draft is still exactly what was submitted.")
    diff: DraftDiffResponse | None = Field(description="What publishing it would change (while it's open and current).")


class PublishRequest(CamelModel):
    model_config = ConfigDict(extra="forbid")

    review_id: uuid.UUID
    note: ReviewNote | None = Field(default=None, description="The release note (default: the review's note).")


class PublishResponse(CamelModel):
    release: int
    changed: bool = Field(description="false: the catalog already had exactly this content (no new release).")
    review_id: uuid.UUID
    counts: dict[str, int]
    changed_rows: dict[str, int] = Field(description="Rows created, edited, moved or brought back, per table.")
    retired: dict[str, int] = Field(description="Rows that left the catalog, per table.")


# ------------------------------------------------------------ users, audit


class AdminUserResponse(CamelModel):
    id: uuid.UUID
    email: str
    name: str
    role: UserRole


class RoleUpdate(CamelModel):
    model_config = ConfigDict(extra="forbid")

    role: UserRole


class AuditEntryResponse(CamelModel):
    id: int
    actor_id: uuid.UUID | None
    action: AuditAction
    entity_kind: str | None
    entity_id: str | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    details: dict[str, Any] | None
    request_id: str | None
    at: UtcDateTime


class AuditPage(CamelModel):
    items: list[AuditEntryResponse]
    next_before: int | None = Field(description="Pass as ?before= for older entries; null on the last page.")


class DayActivityResponse(CamelModel):
    date: date
    events: int
    active_learners: int
    topics_completed: int
    challenges_completed: int
    reviews: int


class ActivityStatsResponse(CamelModel):
    start: date
    end: date
    active_learners: int = Field(description="Distinct learners active on ANY day of the range (not the sum of the days).")
    events: int
    days: list[DayActivityResponse]
