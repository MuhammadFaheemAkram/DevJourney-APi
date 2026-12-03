"""
THE CMS API (Phase 4), under /api/v1/admin. EDITOR or ADMIN role required
(403 for learners); the admin-only endpoints say so.

    Draft (editors)
      GET    /admin/draft                      revision, problems, change summary
      GET    /admin/draft/diff                 the full diff vs the published catalog
      GET    /admin/draft/{kind}               ?parentId=   kind: roadmap|section|topic|resource|challenge
      GET    /admin/draft/{kind}/{id}          + ETag: "v3"
      PUT    /admin/draft/{kind}/{id}          If-Match: "v3" (update) | If-None-Match: * (create)
      DELETE /admin/draft/{kind}/{id}          If-Match: "v3"

    Reviews
      POST   /admin/reviews                    editors: submit the draft
      GET    /admin/reviews                    ?status=
      GET    /admin/reviews/{id}               with the diff while it's current
      POST   /admin/reviews/{id}/approve       ADMIN, not your own
      POST   /admin/reviews/{id}/reject        ADMIN, with a comment

    Releases, users, audit (ADMIN)
      POST   /admin/releases                   {reviewId}: publish
      GET    /admin/users                      ?email= ?role=
      PUT    /admin/users/{id}/role            {role}
      GET    /admin/audit                      ?entityKind= &entityId= &actorId= &action= &before= &limit=

    Stats (editors, Phase 8)
      GET    /admin/stats/activity             ?days=30: learning across ALL learners, per day

Every answer is `Cache-Control: private, no-store` (middleware): drafts and
the audit log are not for shared caches.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status

from app.api.deps import AdminReviewServiceDep, AdminServiceDep, DbSession, DraftServiceDep, EditorReviewServiceDep, EditorUser
from app.api.openapi_errors import errors
from app.api.params import BIGINT_MAX
from app.core import clock
from app.models import AuditAction, DraftKind, ReviewStatus, UserRole
from app.schemas.admin import (
    ActivityStatsResponse,
    AdminUserResponse,
    AuditEntryResponse,
    AuditPage,
    DraftDiffResponse,
    DraftEntityResponse,
    DraftEntityWrite,
    DraftOverviewResponse,
    PublishRequest,
    PublishResponse,
    ReviewApprove,
    ReviewDetailResponse,
    ReviewReject,
    ReviewResponse,
    ReviewSubmit,
    RoleUpdate,
)
from app.services.activity_stats import MAX_DAYS, activity_stats
from app.services.draft_service import DraftWrite, etag_for

router = APIRouter(prefix="/admin", tags=["CMS (admin)"])

IfMatch = Annotated[
    str | None, Header(alias="If-Match", min_length=1, description='The ETag you loaded, e.g. "v3". Required to update or delete.')
]
IfNoneMatch = Annotated[
    str | None, Header(alias="If-None-Match", min_length=1, description="`*` = create; fail with 412 if it already exists.")
]
AUDIT_PAGE_SIZE = 50


# -------------------------------------------------------------------- draft


@router.get("/draft", response_model=DraftOverviewResponse)
async def read_draft(service: DraftServiceDep):
    """The draft at a glance. Created from the published catalog the first time anyone opens it."""
    overview = await service.overview()
    return DraftOverviewResponse(
        revision=overview.revision,
        based_on_release=overview.based_on_release,
        has_changes=overview.has_changes,
        problems=overview.problems,
        summary=overview.summary,
    )


@router.get("/draft/diff", response_model=DraftDiffResponse)
async def read_draft_diff(service: DraftServiceDep):
    """Field-by-field: what publishing the draft would add, change and retire. **422** `DRAFT_INVALID`."""
    revision, changes = await service.full_diff()
    return DraftDiffResponse(
        revision=revision, is_empty=changes["isEmpty"], summary=changes["summary"], kinds=changes["kinds"]
    )


@router.get("/draft/{kind}", response_model=list[DraftEntityResponse])
async def list_draft_entities(
    kind: DraftKind,
    service: DraftServiceDep,
    parent_id: Annotated[str | None, Query(alias="parentId", max_length=60)] = None,
):
    return await service.list(kind, parent_id)


@router.get("/draft/{kind}/{entity_id}", response_model=DraftEntityResponse)
async def read_draft_entity(kind: DraftKind, entity_id: str, response: Response, service: DraftServiceDep):
    entity = await service.get(kind, entity_id)
    response.headers["ETag"] = etag_for(entity)
    return entity


@router.put("/draft/{kind}/{entity_id}", response_model=DraftEntityResponse, responses=errors(412, 428))
async def put_draft_entity(
    kind: DraftKind,
    entity_id: str,
    body: DraftEntityWrite,
    response: Response,
    service: DraftServiceDep,
    if_match: IfMatch = None,
    if_none_match: IfNoneMatch = None,
):
    """
    **201** created · **200** updated (or unchanged: same version back).
    **412** `PRECONDITION_FAILED`: someone changed it since you loaded it (or it already exists).
    **428** `PRECONDITION_REQUIRED`: no If-Match / If-None-Match.
    **422** `CONTENT_INVALID` (the fields, with `errors`) or `BUSINESS_RULE` (the parent).
    """
    write = DraftWrite(parent_id=body.parent_id, position=body.position, data=body.data)
    entity, created = await service.put(kind, entity_id, write, if_match, if_none_match)
    response.headers["ETag"] = etag_for(entity)
    if created:
        response.status_code = status.HTTP_201_CREATED
    return entity


@router.delete("/draft/{kind}/{entity_id}", status_code=status.HTTP_204_NO_CONTENT, responses=errors(412, 428))
async def delete_draft_entity(kind: DraftKind, entity_id: str, service: DraftServiceDep, if_match: IfMatch = None):
    """
    Removes it from the DRAFT; publishing then RETIRES it in the catalog
    (learners' history stays). **409** `HAS_CHILDREN`: delete or move its
    children first. **412** / **428** as for PUT.
    """
    await service.delete(kind, entity_id, if_match)


# ------------------------------------------------------------------ reviews


def _review(review) -> ReviewResponse:
    return ReviewResponse.model_validate(review)


@router.post("/reviews", response_model=ReviewResponse, status_code=status.HTTP_201_CREATED)
async def submit_review(body: ReviewSubmit, service: EditorReviewServiceDep):
    """
    Ask an admin to publish the draft as it is NOW (pinned to its revision).
    An older open review is SUPERSEDED. **422** `DRAFT_INVALID` (with the
    problems) or `NOTHING_TO_REVIEW`.
    """
    return _review(await service.submit(body.note))


@router.get("/reviews", response_model=list[ReviewResponse])
async def list_reviews(service: EditorReviewServiceDep, status_filter: Annotated[ReviewStatus | None, Query(alias="status")] = None):
    """Newest first (the last 50)."""
    reviews = await service.list(status_filter)
    results = []
    for review in reviews:
        results.append(_review(review))
    return results


@router.get("/reviews/{review_id}", response_model=ReviewDetailResponse)
async def read_review(review_id: uuid.UUID, service: EditorReviewServiceDep):
    review, current_revision, changes = await service.get(review_id)
    diff_response = None
    if changes is not None:
        diff_response = DraftDiffResponse(
            revision=current_revision, is_empty=changes["isEmpty"], summary=changes["summary"], kinds=changes["kinds"]
        )
    return ReviewDetailResponse(
        **_review(review).model_dump(),
        current_draft_revision=current_revision,
        is_current=review.draft_revision == current_revision,
        diff=diff_response,
    )


@router.post("/reviews/{review_id}/approve", response_model=ReviewResponse)
async def approve_review(review_id: uuid.UUID, body: ReviewApprove, service: AdminReviewServiceDep):
    """
    ADMIN. **403** your own submission (four eyes). **409** `REVIEW_STALE`
    (the draft changed since) or `REVIEW_STATE` (not SUBMITTED).
    """
    return _review(await service.approve(review_id, body.comment))


@router.post("/reviews/{review_id}/reject", response_model=ReviewResponse)
async def reject_review(review_id: uuid.UUID, body: ReviewReject, service: AdminReviewServiceDep):
    """ADMIN. **403** your own submission. **409** `REVIEW_STATE`."""
    return _review(await service.reject(review_id, body.comment))


# ----------------------------------------------------------------- releases


@router.post("/releases", response_model=PublishResponse, status_code=status.HTTP_201_CREATED)
async def publish_release(body: PublishRequest, service: AdminReviewServiceDep):
    """
    ADMIN. Publishes the APPROVED review's draft as the next catalog release,
    in one transaction. Apps see it on their next GET /catalog (or
    /catalog/changes). **409** `REVIEW_STALE` / `REVIEW_STATE`.
    """
    review, result = await service.publish(body.review_id, body.note)
    return PublishResponse(
        release=result.release,
        changed=result.changed,
        review_id=review.id,
        counts=result.counts,
        changed_rows=result.changed_rows,
        retired=result.retired,
    )


# ------------------------------------------------------------ users, audit


@router.get("/users", response_model=list[AdminUserResponse])
async def find_users(
    service: AdminServiceDep,
    email: Annotated[str | None, Query(max_length=320)] = None,
    role: UserRole | None = None,
):
    """ADMIN. Find an account by exact email, or list everyone with a role (first 50)."""
    return await service.find_users(email, role)


@router.put("/users/{user_id}/role", response_model=AdminUserResponse)
async def set_user_role(user_id: uuid.UUID, body: RoleUpdate, service: AdminServiceDep):
    """ADMIN. **403** your own role (another admin must change it). Audited."""
    return await service.set_role(user_id, body.role)


@router.get("/audit", response_model=AuditPage)
async def read_audit_log(
    service: AdminServiceDep,
    entity_kind: Annotated[str | None, Query(alias="entityKind", max_length=20)] = None,
    entity_id: Annotated[str | None, Query(alias="entityId", max_length=100)] = None,
    actor_id: Annotated[uuid.UUID | None, Query(alias="actorId")] = None,
    action: AuditAction | None = None,
    before: Annotated[int | None, Query(ge=1, le=BIGINT_MAX, description="Only entries older than this id (paging).")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = AUDIT_PAGE_SIZE,
):
    """ADMIN. Newest first. "Who changed android-room?": ?entityKind=topic&entityId=android-room."""
    rows, next_before = await service.audit(entity_kind, entity_id, actor_id, action, before, limit)
    items = []
    for row in rows:
        items.append(AuditEntryResponse.model_validate(row))
    return AuditPage(items=items, next_before=next_before)


# -------------------------------------------------------------------- stats


@router.get("/stats/activity", response_model=ActivityStatsResponse)
async def read_activity_stats(
    db: DbSession,
    user: EditorUser,
    days: Annotated[int, Query(ge=1, le=MAX_DAYS)] = 30,
):
    """
    EDITOR. Learning across all learners for the last `days` days (learners'
    own calendar days), every day listed. app/services/activity_stats.py.
    """
    return await activity_stats(db, clock.utc_now().date(), days)
