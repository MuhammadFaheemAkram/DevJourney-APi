"""
GET /search: the apps' Search screen in one answer (Phase 6).

ONE GROUP PER KIND, EACH WITH ITS OWN TYPE
The screen shows "Roadmaps (2)", "Topics (7)" ... and each row shows
different things (a roadmap's category, a topic's section, a resource's
type and link). So the answer has five FIXED keys, each a typed group,
instead of one mixed list with a "kind" field: Kotlin and Swift decode it
into plain data classes / structs, with no polymorphic decoding.

    {
      "query": "corutines",
      "correctedQuery": "coroutines",      <- "Showing results for coroutines"
      "matchedAllWords": true,             <- false: partial matches ("rag OR pipeline")
      "catalogRelease": 4,
      "topics": {"total": 3, "items": [{"id": "android-coroutines", "titleParts": [...], "snippet": [...]}]},
      "roadmaps": {"total": 1, "items": [...]},
      ...
    }

A group is null when it wasn't searched (?kind=TOPIC searches one group).
`total` counts every match; `items` is one page of them.
"""

import uuid
from typing import Generic, TypeVar

from pydantic import Field

from app.models import Difficulty, ResourceType, RoadmapCategory
from app.schemas.common import CamelModel, UtcDateTime


class HighlightPart(CamelModel):
    """A piece of text; `highlighted` pieces matched the query (show them bold)."""

    text: str
    highlighted: bool


class SearchHit(CamelModel):
    id: str
    title: str
    title_parts: list[HighlightPart] = Field(description="The title, split into highlighted and plain parts.")
    snippet: list[HighlightPart] = Field(
        description="Up to two short fragments of the description around the matches, joined with ' … '."
    )


class RoadmapHit(SearchHit):
    category: RoadmapCategory


class TopicHit(SearchHit):
    roadmap_id: str
    roadmap_title: str
    section_title: str
    difficulty: Difficulty
    estimated_minutes: int


class ResourceHit(SearchHit):
    topic_id: str
    type: ResourceType
    url: str
    source: str


class ChallengeHit(SearchHit):
    topic_id: str | None
    difficulty: Difficulty


class NoteHit(CamelModel):
    id: uuid.UUID
    title: str
    title_parts: list[HighlightPart]
    snippet: list[HighlightPart]
    topic_id: str | None
    updated_at: UtcDateTime


HitType = TypeVar("HitType")


class SearchGroup(CamelModel, Generic[HitType]):
    total: int = Field(description="All matches of this kind (items is one page of them).")
    items: list[HitType]


class SearchResponse(CamelModel):
    query: str
    corrected_query: str | None = Field(
        description="Set when your query found nothing and a corrected one did: the results are for THIS query. "
        "Show 'Showing results for …'."
    )
    matched_all_words: bool = Field(
        description="false when no result had ALL your words, so these match SOME of them (more words first). "
        "Show 'No results with all words; showing partial matches'."
    )
    catalog_release: int = Field(
        description="The release these results come from. Newer than your copy? A hit may be missing locally: "
        "sync the catalog (GET /catalog/changes)."
    )
    roadmaps: SearchGroup[RoadmapHit] | None
    topics: SearchGroup[TopicHit] | None
    resources: SearchGroup[ResourceHit] | None
    challenges: SearchGroup[ChallengeHit] | None
    notes: SearchGroup[NoteHit] | None
