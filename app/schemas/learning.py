"""
JSON shapes for the learner's own data (Phase 2, all under /api/v1/me).

WRITES CARRY THE CLIENT'S TIME
Every write says WHEN it happened on the phone (`occurredAt` / `updatedAt`),
as ISO-8601 WITH an offset or Z ("2026-12-03T09:15:00Z"). A time without a
zone is refused: "09:15" in which country? (ClientDateTime does that check.)
What the server does with that time: app/domain/client_time.py.

WRITES ARE IDEMPOTENT
Every write is a PUT (or DELETE) of the WHOLE new state, never "toggle" or
"+1". Sending the same request twice gives the same result, so the apps'
outbox can retry after a timeout without double counting.
"""

import uuid
from typing import Annotated

from pydantic import ConfigDict, Field, StringConstraints, field_validator

from app.models.enums import ChallengeStatus, TopicState
from app.models.learning import NOTE_TITLE_LENGTH
from app.schemas.catalog import RoadmapSummary, TopicResponse
from app.schemas.common import CamelModel, ClientDateTime, UtcDateTime

NOTE_CONTENT_LENGTH = 20_000
SOLUTION_NOTES_LENGTH = 20_000
BATCH_LIMIT = 100

TopicId = Annotated[str, StringConstraints(min_length=1, max_length=60)]


class StrictModel(CamelModel):
    """Request bodies refuse unknown keys: a typo ("occuredAt") is a 422, not silently ignored."""

    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------- topic progress


class TopicProgressUpdate(StrictModel):
    """PUT /me/progress/topics/{topicId}: `{"completed": true, "occurredAt": "2026-12-03T09:15:00Z"}`."""

    completed: bool
    occurred_at: ClientDateTime


class TopicProgressItem(StrictModel):
    topic_id: TopicId
    completed: bool
    occurred_at: ClientDateTime


class TopicProgressBatch(StrictModel):
    """
    POST /me/progress/batch: "Mark section complete" (or any set of changes)
    in ONE all-or-nothing transaction.
    """

    items: list[TopicProgressItem] = Field(min_length=1, max_length=BATCH_LIMIT)

    @field_validator("items")
    @classmethod
    def one_item_per_topic(cls, items: list[TopicProgressItem]) -> list[TopicProgressItem]:
        seen = set()
        for item in items:
            if item.topic_id in seen:
                raise ValueError(f"topic '{item.topic_id}' appears twice; send one state per topic")
            seen.add(item.topic_id)
        return items


class TopicProgressResponse(CamelModel):
    """The state AFTER the write: the app stores exactly this (it may differ from what it sent, see changedAt)."""

    topic_id: str
    is_completed: bool
    completed_at: UtcDateTime | None
    changed_at: UtcDateTime = Field(
        description="When the state that won was decided. If it's newer than your occurredAt, another device's change won."
    )


# --------------------------------------------------------- challenge attempts


class ChallengeAttemptUpdate(StrictModel):
    """PUT /me/challenges/{challengeId}: the whole state of your attempt."""

    status: ChallengeStatus
    solution_notes: str | None = Field(default=None, max_length=SOLUTION_NOTES_LENGTH)
    occurred_at: ClientDateTime


class ChallengeAttemptResponse(CamelModel):
    challenge_id: str
    status: ChallengeStatus
    solution_notes: str | None
    completed_at: UtcDateTime | None
    changed_at: UtcDateTime


class ProgressResponse(CamelModel):
    """GET /me/progress: everything the apps need to rebuild their local progress tables."""

    completed_topics: list[TopicProgressResponse]
    challenge_attempts: list[ChallengeAttemptResponse]


# ------------------------------------------------------------------ bookmarks


class TopicBookmarkResponse(CamelModel):
    topic_id: str
    created_at: UtcDateTime


class ResourceBookmarkResponse(CamelModel):
    resource_id: str
    created_at: UtcDateTime


class BookmarksResponse(CamelModel):
    """GET /me/bookmarks, newest first. The apps join the ids with their local catalog."""

    topics: list[TopicBookmarkResponse]
    resources: list[ResourceBookmarkResponse]


# ---------------------------------------------------------------------- notes

NoteTitle = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=NOTE_TITLE_LENGTH)]


class NoteWrite(StrictModel):
    """
    PUT /me/notes/{id}: create OR update (the id is the phone's UUID).

    `updatedAt` decides last-write-wins: if the server already has a NEWER
    version, yours is ignored and the response is the server's version
    (store it). `createdAt` is only used when the note is new (default: updatedAt).
    """

    title: NoteTitle
    content: str = Field(max_length=NOTE_CONTENT_LENGTH)
    topic_id: TopicId | None = None
    created_at: ClientDateTime | None = None
    updated_at: ClientDateTime


class NoteResponse(CamelModel):
    id: uuid.UUID
    topic_id: str | None
    title: str
    content: str
    created_at: UtcDateTime
    updated_at: UtcDateTime
    deleted_at: UtcDateTime | None = Field(
        description="Set when the note is deleted. A PUT that lost to a newer delete returns it, so the app removes its copy."
    )


class NotePage(CamelModel):
    items: list[NoteResponse]
    next_cursor: str | None = Field(description="Pass as ?cursor= for the next page; null on the last page.")


# ---------------------------------------------------- my roadmaps (per viewer)


class MyTopic(TopicResponse):
    is_completed: bool
    completed_at: UtcDateTime | None
    is_bookmarked: bool
    # Phase 5: the learning graph, for me. A SOFT lock: the app shows a lock
    # and "Finish X first", but you can still open (and complete) the topic.
    state: TopicState = Field(description="DONE, READY (every prerequisite done) or LOCKED.")
    locked_by: list[str] = Field(description="LOCKED only: ids of the prerequisites still to do.")


class MySection(CamelModel):
    id: str
    title: str
    estimated_minutes: int
    completed_topic_count: int
    topics: list[MyTopic]


class MyRoadmapSummary(RoadmapSummary):
    completed_topic_count: int
    completion_percent: int = Field(description="0-100, rounded DOWN: 100 only when every topic is done.")


class MyRoadmapDetail(MyRoadmapSummary):
    sections: list[MySection]
