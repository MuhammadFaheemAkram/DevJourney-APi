"""
Your learning progress (under /api/v1, login required):

    PUT  /me/progress/topics/{topicId}   complete / uncomplete one topic
    POST /me/progress/batch              several at once, all or nothing ("Mark section complete")
    GET  /me/progress                    all your completions + challenge attempts
    PUT  /me/challenges/{challengeId}    your status + solution for a challenge
    GET  /me/roadmaps                    roadmap cards with your completion %
    GET  /me/roadmaps/{roadmapId}        a roadmap with isCompleted / isBookmarked per topic

HOW THE APPS USE THESE (their 8A phases)
  - a tap changes the local database at once (the screen updates offline),
    and puts the request in an OUTBOX;
  - the outbox sends it when online, and retries on failure: safe, because
    every write is an idempotent PUT of the whole new state with its time;
  - the response is the state that WON; the app stores it (it can differ
    from what it sent if another device made a newer change);
  - GET /me/progress after login (and on pull-to-refresh) rebuilds the
    local progress tables.

Personal answers: `Cache-Control: private, no-store` (set by the
middleware for every /me path), never cached by a CDN.
"""

from fastapi import APIRouter

from app.api.deps import LearnerViewServiceDep, ProgressServiceDep
from app.schemas.learning import (
    ChallengeAttemptResponse,
    ChallengeAttemptUpdate,
    MyRoadmapDetail,
    MyRoadmapSummary,
    ProgressResponse,
    TopicProgressBatch,
    TopicProgressResponse,
    TopicProgressUpdate,
)

router = APIRouter(prefix="/me", tags=["Learning"])


@router.put("/progress/topics/{topic_id}", response_model=TopicProgressResponse)
async def set_topic_progress(topic_id: str, body: TopicProgressUpdate, service: ProgressServiceDep):
    """
    `{"completed": true, "occurredAt": "2026-12-03T09:15:00Z"}`. Uncomplete with `"completed": false`.

    Last write wins by `occurredAt`: an older change than the one the server
    has is ignored, and the answer is the current state (check `changedAt`).
    A future `occurredAt` is recorded as now.

    **404** unknown topic · **422** `OCCURRED_AT_TOO_OLD` (more than 30 days ago).
    """
    return await service.set_topic(topic_id, body)


@router.post("/progress/batch", response_model=list[TopicProgressResponse])
async def set_topic_progress_batch(body: TopicProgressBatch, service: ProgressServiceDep):
    """
    Up to 100 items, each like the single PUT, in ONE transaction: all saved
    or none. Answers in the order sent.

    **422** a topic twice, an unknown topic (`BUSINESS_RULE`), or `OCCURRED_AT_TOO_OLD`.
    """
    return await service.set_topics(body)


@router.get("/progress", response_model=ProgressResponse)
async def read_progress(service: ProgressServiceDep):
    """Your completed topics (oldest first) and all your challenge attempts."""
    return await service.get_all()


@router.put("/challenges/{challenge_id}", response_model=ChallengeAttemptResponse)
async def set_challenge_attempt(challenge_id: str, body: ChallengeAttemptUpdate, service: ProgressServiceDep):
    """
    `{"status": "COMPLETED", "solutionNotes": "Used a hash map", "occurredAt": "..."}`.
    Moving from COMPLETED back to IN_PROGRESS reopens it. Last write wins, as for topics.

    **404** unknown challenge · **422** `OCCURRED_AT_TOO_OLD`.
    """
    return await service.set_challenge(challenge_id, body)


@router.get("/roadmaps", response_model=list[MyRoadmapSummary])
async def read_my_roadmaps(service: LearnerViewServiceDep):
    """The catalog's roadmap cards plus `completedTopicCount` and `completionPercent`."""
    return await service.roadmaps()


@router.get("/roadmaps/{roadmap_id}", response_model=MyRoadmapDetail)
async def read_my_roadmap(roadmap_id: str, service: LearnerViewServiceDep):
    """One roadmap with your state on every topic. **404** unknown roadmap."""
    return await service.roadmap(roadmap_id)
