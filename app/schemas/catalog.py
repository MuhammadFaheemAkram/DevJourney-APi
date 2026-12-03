"""
The catalog's JSON shapes (every list is in DISPLAY ORDER; the apps never sort).

    GET /catalog          CatalogResponse: everything, for the apps' offline copy
    GET /roadmaps         [RoadmapSummary]
    GET /roadmaps/{id}    RoadmapDetail: the roadmap with its sections and topics
    GET /topics/{id}      TopicDetail: one topic with its resources and challenges
    GET /resources        [ResourceResponse]  (?type=VIDEO&topicId=...)
    GET /challenges       [ChallengeResponse] (?difficulty=BEGINNER&topicId=...)

No personal data anywhere in here (no "completed", no "bookmarked"): these
answers are the same for every learner, which is what makes them cacheable
by a CDN (app/core/http_cache.py). Your own progress comes from /me/...
endpoints (Phase 2), and the apps combine both in their local database,
exactly like they combine their Room/SwiftData tables today.
"""

from pydantic import Field

from app.models.enums import Difficulty, ResourceType, RoadmapCategory
from app.schemas.common import CamelModel, UtcDateTime


class TopicResponse(CamelModel):
    """A topic inside a roadmap. Objectives included: Topic Detail works offline."""

    id: str
    title: str
    description: str
    difficulty: Difficulty
    estimated_minutes: int
    objectives: list[str]


class SectionResponse(CamelModel):
    id: str
    title: str
    estimated_minutes: int
    topics: list[TopicResponse]


class RoadmapSummary(CamelModel):
    """
    One card on the Roadmaps screen. The counts and estimates are COMPUTED
    from the topics, never typed by hand, so they can't drift.
    """

    id: str
    title: str
    description: str
    category: RoadmapCategory
    section_count: int
    topic_count: int
    estimated_minutes: int
    estimated_hours: int = Field(description="estimatedMinutes rounded UP to whole hours (Android shows '13h').")


class RoadmapDetail(RoadmapSummary):
    sections: list[SectionResponse]


class ResourceResponse(CamelModel):
    id: str
    topic_id: str
    title: str
    url: str
    type: ResourceType
    source: str
    description: str


class ChallengeResponse(CamelModel):
    id: str
    topic_id: str | None = Field(description="null for challenges that belong to no single topic (e.g. Two Sum).")
    title: str
    description: str
    difficulty: Difficulty


class TopicDetail(CamelModel):
    """One topic with everything Topic Detail shows, plus where it sits in its roadmap."""

    id: str
    roadmap_id: str
    roadmap_title: str
    section_id: str
    section_title: str
    title: str
    description: str
    difficulty: Difficulty
    estimated_minutes: int
    objectives: list[str]
    resources: list[ResourceResponse]
    challenges: list[ChallengeResponse]
    # NEW (a practical addition): "Next topic" / "Previous topic" buttons
    # without the app re-deriving the roadmap's order. null at either end.
    previous_topic_id: str | None
    next_topic_id: str | None


class CatalogResponse(CamelModel):
    """
    GET /catalog: the WHOLE published catalog in one answer, the same data
    the apps' demo seeders inserted on first launch, now from the server.
    """

    release: int = Field(description="The catalog version (also in the ETag and X-Catalog-Release).")
    published_at: UtcDateTime
    roadmaps: list[RoadmapDetail]
    resources: list[ResourceResponse]
    challenges: list[ChallengeResponse]
