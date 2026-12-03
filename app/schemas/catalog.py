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
    prerequisite_ids: list[str] = Field(
        description="Phase 5: topics to learn first (any roadmap). With your progress they make a topic LOCKED or READY."
    )


class TopicRef(CamelModel):
    """A link to another topic, enough to show it ("Learn Coroutines first") and open it."""

    id: str
    title: str
    roadmap_id: str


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
    prerequisites: list[TopicRef] = Field(description="Learn these first (Phase 5).")
    unlocks: list[TopicRef] = Field(description="Topics that list this one as a prerequisite.")
    # NEW (a practical addition): "Next topic" / "Previous topic" buttons
    # without the app re-deriving the roadmap's order. null at either end.
    # Phase 5: in PATH order (every topic after its prerequisites).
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


# ------------------------------------------------- GET /catalog/changes (Phase 4)
# FLAT rows, one per table, exactly like the apps' local tables: each row
# says who its parent is and where it sorts. An app applies a delta with
# "insert or replace these rows, delete those ids", in one transaction.


class RoadmapRow(CamelModel):
    id: str
    title: str
    description: str
    category: RoadmapCategory
    sort_order: int


class SectionRow(CamelModel):
    id: str
    roadmap_id: str
    title: str
    sort_order: int


class TopicRow(CamelModel):
    id: str
    section_id: str
    roadmap_id: str
    title: str
    description: str
    difficulty: Difficulty
    estimated_minutes: int
    objectives: list[str]
    prerequisite_ids: list[str]
    sort_order: int = Field(description="Position in the whole roadmap (file order), not within the section.")


class ResourceRow(ResourceResponse):
    sort_order: int


class ChallengeRow(ChallengeResponse):
    sort_order: int


class CatalogUpserts(CamelModel):
    """Rows created or changed since your release: insert, or replace the row with the same id."""

    roadmaps: list[RoadmapRow]
    sections: list[SectionRow]
    topics: list[TopicRow]
    resources: list[ResourceRow]
    challenges: list[ChallengeRow]


class CatalogRemovals(CamelModel):
    """Ids that left the catalog since your release: delete them (and anything of yours shown under them)."""

    roadmaps: list[str]
    sections: list[str]
    topics: list[str]
    resources: list[str]
    challenges: list[str]


class CatalogChangesResponse(CamelModel):
    """
    GET /catalog/changes?since=3: what changed between release 3 and the
    newest one. Apply it, then remember `release` for the next call.
    Computed values (section minutes, roadmap counts and hours) are NOT in
    the rows: the app recomputes them, as it did before the server existed.
    """

    from_release: int = Field(description="The `since` you sent.")
    release: int = Field(description="The release you have after applying this.")
    upserts: CatalogUpserts
    removals: CatalogRemovals
