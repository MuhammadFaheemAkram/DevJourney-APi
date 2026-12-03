"""
The learning graph for YOU (under /api/v1, login required; Phase 5):

    GET  /me/roadmaps/{id}/path    the roadmap in path order: DONE / READY / LOCKED (+ lockedBy)
    GET  /me/next?limit=5          what to learn next, ranked, with reasons
    GET  /me/reviews/due           spaced reviews due today, most overdue first
    POST /me/reviews/{topicId}     {result: REMEMBERED | FORGOT, occurredAt}

LOCKS ARE SOFT: a LOCKED topic can still be opened and completed (you may
already know Kotlin from somewhere else). The lock is advice, shown as
"Finish X first"; the server never refuses progress because of it.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import RecommendationServiceDep, SpacedReviewServiceDep
from app.schemas.graph import DueReviewsResponse, NextResponse, ReviewWrite, RoadmapPathResponse, TopicReviewResponse
from app.services.recommendation_service import DEFAULT_NEXT_LIMIT, MAX_NEXT_LIMIT

router = APIRouter(prefix="/me", tags=["Learning graph"])


@router.get("/roadmaps/{roadmap_id}/path", response_model=RoadmapPathResponse)
async def read_roadmap_path(roadmap_id: str, service: RecommendationServiceDep):
    """
    Every topic of the roadmap, each AFTER its prerequisites (usually the
    sections' order), with my state. 404 for an unknown roadmap.
    """
    return await service.path(roadmap_id)


@router.get("/next", response_model=NextResponse)
async def read_next(
    service: RecommendationServiceDep,
    limit: Annotated[int, Query(ge=1, le=MAX_NEXT_LIMIT)] = DEFAULT_NEXT_LIMIT,
):
    """READY topics only (every prerequisite done), best first, each with the reasons for its place."""
    return await service.next(limit)


@router.get("/reviews/due", response_model=DueReviewsResponse)
async def read_due_reviews(service: SpacedReviewServiceDep):
    """Completed topics due for a quick review today or earlier (1, 3, 7, 21 days after)."""
    return await service.due()


@router.post("/reviews/{topic_id}", response_model=TopicReviewResponse)
async def review_topic(topic_id: str, data: ReviewWrite, service: SpacedReviewServiceDep):
    """
    REMEMBERED moves to the next, longer gap (after 21 days: graduated);
    FORGOT starts again at 1 day. 422 REVIEW_NOT_DUE before its day; a
    retried (same or older occurredAt) review changes nothing.
    """
    return await service.review(topic_id, data)
