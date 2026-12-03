"""
The learning graph's JSON shapes for ONE learner (Phase 5):

    GET  /me/roadmaps/{id}/path    every topic in path order: DONE / READY / LOCKED (+ why)
    GET  /me/next                  ranked recommendations, each with its reasons
    GET  /me/reviews/due           topics due for a spaced review today
    POST /me/reviews/{topicId}     "I reviewed it": REMEMBERED / FORGOT
"""

from datetime import date
from enum import StrEnum

from pydantic import Field

from app.models.enums import Difficulty, ReviewResult, TopicState
from app.schemas.catalog import TopicRef
from app.schemas.common import CamelModel, ClientDateTime, UtcDateTime
from app.schemas.insights import RecommendedTopic
from app.schemas.learning import StrictModel

# ---------------------------------------------------------------------- path


class PathTopic(CamelModel):
    position: int = Field(description="1, 2, 3 ... in this roadmap's path.")
    id: str
    title: str
    section_id: str
    section_title: str
    difficulty: Difficulty
    estimated_minutes: int
    state: TopicState
    locked_by: list[TopicRef] = Field(
        description="LOCKED only: the prerequisites still to do (any roadmap). Empty otherwise."
    )


class RoadmapPathResponse(CamelModel):
    """
    The roadmap as ONE ordered list: every topic after its prerequisites.
    Usually the sections' order; a topic moves only when a prerequisite
    comes later in the file (e.g. Vector Search before RAG Pipelines).
    """

    roadmap_id: str
    title: str
    done_count: int
    ready_count: int
    locked_count: int
    topics: list[PathTopic]


# ------------------------------------------------------------- recommendations


class RecommendationReason(StrEnum):
    """Why a topic is recommended. The apps turn each into a short label."""

    ACTIVE_ROADMAP = "ACTIVE_ROADMAP"  # in the roadmap you're working on
    NEXT_IN_PATH = "NEXT_IN_PATH"  # the first READY topic of its roadmap's path
    STARTED_ROADMAP = "STARTED_ROADMAP"  # a roadmap you've started (not the active one)
    UNLOCKS_TOPICS = "UNLOCKS_TOPICS"  # finishing it unlocks other topics
    FITS_GOAL = "FITS_GOAL"  # short enough for what your open goal still needs


class Recommendation(CamelModel):
    topic: RecommendedTopic
    score: int = Field(description="Higher = better. Only for ordering; the reasons explain it.")
    reasons: list[RecommendationReason]
    unlocks_count: int = Field(description="Topics (not done yet) that list this one as a prerequisite.")


class NextResponse(CamelModel):
    """GET /me/next: only READY topics (every prerequisite done), best first."""

    items: list[Recommendation]
    reviews_due: int = Field(description="Spaced reviews due today (GET /me/reviews/due): a good warm-up.")


# ------------------------------------------------------------------- reviews


class ReviewWrite(StrictModel):
    """POST /me/reviews/{topicId}."""

    result: ReviewResult
    occurred_at: ClientDateTime = Field(description="When the learner reviewed it, on the phone (the outbox may send it later).")


class TopicReviewResponse(CamelModel):
    """The review schedule AFTER the write; the app stores exactly this."""

    topic_id: str
    step: int = Field(description="0-3: the interval in use (1, 3, 7, 21 days).")
    due_on: date | None = Field(description="The next review, on your calendar. null = graduated: no more reviews.")
    is_graduated: bool
    reviewed_count: int
    last_result: ReviewResult | None
    last_reviewed_at: UtcDateTime | None


class DueReview(CamelModel):
    topic_id: str
    title: str
    roadmap_id: str
    roadmap_title: str
    estimated_minutes: int
    step: int
    due_on: date
    overdue_days: int = Field(description="0 = due today.")
    next_interval_days: int | None = Field(description="If you remember it: the next gap. null = it graduates.")


class DueReviewsResponse(CamelModel):
    today: date
    due_count: int = Field(description="All due reviews (items may be limited).")
    items: list[DueReview] = Field(description="Most overdue first.")
