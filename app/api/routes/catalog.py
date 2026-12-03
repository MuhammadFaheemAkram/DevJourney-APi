"""
The PUBLIC catalog (under /api/v1, no login needed):

    GET /catalog            everything at once: the apps' offline copy
    GET /roadmaps           the roadmap cards
    GET /roadmaps/{id}      one roadmap: sections and topics
    GET /topics/{id}        one topic: objectives, resources, challenges, previous/next
    GET /resources          ?type=VIDEO&topicId=android-room
    GET /challenges         ?difficulty=BEGINNER&topicId=...
    GET /catalog/changes    ?since=3: only what changed after release 3 (Phase 4)

Every answer carries the same caching headers (app/core/http_cache.py):

    ETag: "catalog-r3-f1"   Cache-Control: public, max-age=300   X-Catalog-Release: 3

and a request with `If-None-Match: "catalog-r3-f1"` gets **304 Not Modified**
(no body) while release 3 is still the newest.

HOW THE APPS USE IT (their 8A phases)
  - on start and on pull-to-refresh: GET /catalog with the ETag they saved;
  - 304: nothing to do, the local copy is current;
  - 200: replace the local catalog tables in ONE transaction (as the demo
    seeders did), and save the new ETag.
  Phase 4: an app that already has release N asks GET /catalog/changes?since=N
  instead, and gets only the rows that changed (a typo fix = 1 row, not 60 KB).
Everything else works offline from the local copy, as today.
"""

from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.api.deps import CatalogServiceDep
from app.api.openapi_errors import errors
from app.api.params import BIGINT_MAX
from app.core.http_cache import (
    catalog_cache_headers,
    catalog_changes_etag,
    catalog_etag,
    if_none_match_matches,
    not_modified,
)
from app.models import Difficulty, ResourceType
from app.schemas import (
    CatalogChangesResponse,
    CatalogResponse,
    ChallengeResponse,
    ResourceResponse,
    RoadmapDetail,
    RoadmapSummary,
    TopicDetail,
)
from app.services.catalog_service import filter_challenges, filter_resources, find_roadmap, find_topic

router = APIRouter(tags=["Catalog"])

NOT_MODIFIED = {304: {"description": "Not Modified: your copy (If-None-Match) is still the newest release."}}


@router.get("/catalog", response_model=CatalogResponse, responses=NOT_MODIFIED)
async def read_catalog(request: Request, service: CatalogServiceDep):
    """
    The whole published catalog: 5 roadmaps with their sections and topics,
    every resource, every challenge. Send `If-None-Match` with the ETag you
    saved to get a 304 when nothing changed.

    **404** `CATALOG_NOT_PUBLISHED` on a fresh server (run `scripts/import_content.py`).
    """
    snapshot = await service.snapshot()
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    # Already-serialized JSON bytes: built once per release (app/services/catalog_service.py).
    return Response(
        content=snapshot.catalog_json,
        media_type="application/json",
        headers=catalog_cache_headers(snapshot.release),
    )


@router.get("/catalog/changes", response_model=CatalogChangesResponse, responses={**NOT_MODIFIED, **errors(409)})
async def read_catalog_changes(
    request: Request,
    service: CatalogServiceDep,
    since: Annotated[int, Query(ge=0, le=BIGINT_MAX, description="The release you have (0 = nothing yet: everything).")],
):
    """
    What changed after release `since`: rows to insert or replace, ids to
    delete. Apply it in ONE local transaction, then keep `release`.

    `since` = the newest release: empty lists (or 304 with the ETag).
    **409** `CATALOG_RESYNC`: `since` is newer than the server's newest
    release (a reset server): download `GET /catalog` instead.
    """
    release, body = await service.changes(since)
    etag = catalog_changes_etag(since, release)
    if if_none_match_matches(request, etag):
        return not_modified(release, etag)
    return Response(content=body, media_type="application/json", headers=catalog_cache_headers(release, etag))


@router.get("/roadmaps", response_model=list[RoadmapSummary], responses=NOT_MODIFIED)
async def list_roadmaps(request: Request, response: Response, service: CatalogServiceDep):
    snapshot = await service.snapshot()
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    response.headers.update(catalog_cache_headers(snapshot.release))
    return snapshot.summaries()


@router.get("/roadmaps/{roadmap_id}", response_model=RoadmapDetail, responses=NOT_MODIFIED)
async def read_roadmap(roadmap_id: str, request: Request, response: Response, service: CatalogServiceDep):
    """**404** unknown roadmap."""
    snapshot = await service.snapshot()
    roadmap = find_roadmap(snapshot, roadmap_id)  # 404 before 304: a cached copy of nothing isn't valid
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    response.headers.update(catalog_cache_headers(snapshot.release))
    return roadmap


@router.get("/topics/{topic_id}", response_model=TopicDetail, responses=NOT_MODIFIED)
async def read_topic(topic_id: str, request: Request, response: Response, service: CatalogServiceDep):
    """**404** unknown topic."""
    snapshot = await service.snapshot()
    topic = find_topic(snapshot, topic_id)
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    response.headers.update(catalog_cache_headers(snapshot.release))
    return topic


@router.get("/resources", response_model=list[ResourceResponse], responses=NOT_MODIFIED)
async def list_resources(
    request: Request,
    response: Response,
    service: CatalogServiceDep,
    type: Annotated[ResourceType | None, Query(description="Only this kind of resource.")] = None,
    topic_id: Annotated[str | None, Query(alias="topicId", description="Only this topic's resources.")] = None,
):
    """In display order. An unknown `topicId` is an empty list (a filter, not a lookup)."""
    snapshot = await service.snapshot()
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    response.headers.update(catalog_cache_headers(snapshot.release))
    return filter_resources(snapshot, type, topic_id)


@router.get("/challenges", response_model=list[ChallengeResponse], responses=NOT_MODIFIED)
async def list_challenges(
    request: Request,
    response: Response,
    service: CatalogServiceDep,
    difficulty: Annotated[Difficulty | None, Query()] = None,
    topic_id: Annotated[str | None, Query(alias="topicId")] = None,
):
    snapshot = await service.snapshot()
    if if_none_match_matches(request, catalog_etag(snapshot.release)):
        return not_modified(snapshot.release)
    response.headers.update(catalog_cache_headers(snapshot.release))
    return filter_challenges(snapshot, difficulty, topic_id)
