"""
PER-VIEWER READS: the catalog WITH my progress on it.

    GET /me/roadmaps        the roadmap cards with my completion %
    GET /me/roadmaps/{id}   sections and topics with isCompleted / isBookmarked

THE N+1 TRAP, AND HOW THIS AVOIDS IT
The obvious code loops over topics and asks "is this one completed? is it
bookmarked?" for each: 1 + 67 + 67 queries for the full list. That's the
"N+1 query" problem: fine with 3 topics in a test, slow with 67, terrible
with 1,000 (and every extra query holds a pooled connection longer).

Here a request costs a FIXED number of queries, whatever the catalog size:
    1. "newest release?"   -> the catalog from memory (the Phase 1 snapshot)
    2. ONE query for ALL my topic state:
           SELECT topic_id, completed_at, 'COMPLETED' FROM topic_progress  WHERE user_id = me AND completed_at IS NOT NULL
           UNION ALL
           SELECT topic_id, created_at,   'BOOKMARKED' FROM topic_bookmarks WHERE user_id = me
    3. Python lays the state over the catalog with two dictionaries.
(+1 for the login check, as every /me request.) tests/test_learner_views.py
counts the queries to keep it that way.

Android analogy: instead of a DAO call inside every RecyclerView item,
load the whole state once into a Map and look items up in it.

PHASE 5: each topic also gets its STATE (DONE / READY / LOCKED + lockedBy).
No extra query: the prerequisite edges live in the catalog snapshot, and
my completed ids are already loaded. topic_states() (app/domain/graph.py)
is pure Python over those two.
"""

import uuid
from datetime import datetime

from sqlalchemy import literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.graph import topic_states
from app.models import TopicBookmark, TopicProgress, TopicState, User
from app.schemas.catalog import RoadmapDetail, TopicDetail
from app.schemas.insights import RecommendedTopic
from app.schemas.learning import MyRoadmapDetail, MyRoadmapSummary, MySection, MyTopic
from app.services.catalog_service import CatalogService, CatalogSnapshot, find_roadmap


def percent_down(done: int, total: int) -> int:
    """Rounded DOWN, so 66 of 67 topics is 98%, never a misleading 100%."""
    if total == 0:
        return 0
    return done * 100 // total


async def my_topic_state(db: AsyncSession, user_id: uuid.UUID) -> tuple[dict[str, datetime], set[str]]:
    """
    ONE query: {topic_id: completed_at} and {bookmarked topic ids}.
    Shared with the dashboard (app/services/insights_service.py).
    """
    completed_part = select(
        TopicProgress.topic_id.label("topic_id"),
        TopicProgress.completed_at.label("at"),
        literal("COMPLETED").label("kind"),
    ).where(TopicProgress.user_id == user_id, TopicProgress.completed_at.is_not(None))
    bookmarked_part = select(
        TopicBookmark.topic_id.label("topic_id"),
        TopicBookmark.created_at.label("at"),
        literal("BOOKMARKED").label("kind"),
    ).where(TopicBookmark.user_id == user_id)

    completed: dict[str, datetime] = {}
    bookmarked: set[str] = set()
    for topic_id, at, kind in await db.execute(union_all(completed_part, bookmarked_part)):
        if kind == "COMPLETED":
            completed[topic_id] = at
        else:
            bookmarked.add(topic_id)
    return completed, bookmarked


def count_done(roadmap: RoadmapDetail, completed: dict[str, datetime]) -> int:
    """
    Counts only topics IN the current catalog: progress on a topic that
    has left it (Phase 4 retirement) doesn't inflate the percentage.
    """
    done = 0
    for section in roadmap.sections:
        for topic in section.topics:
            if topic.id in completed:
                done = done + 1
    return done


def recommended_topic(topic: TopicDetail) -> RecommendedTopic:
    return RecommendedTopic(
        id=topic.id,
        title=topic.title,
        roadmap_id=topic.roadmap_id,
        section_title=topic.section_title,
        difficulty=topic.difficulty,
        estimated_minutes=topic.estimated_minutes,
    )


def first_ready_in_path(snapshot: CatalogSnapshot, roadmap_id: str, completed: dict) -> TopicDetail | None:
    """
    "Continue learning": the first topic of the roadmap's PATH that I can
    start now (every prerequisite done, in any roadmap). If every
    unfinished topic is locked (its prerequisites are in another roadmap),
    the first unfinished one: the lock explains what to do first.
    Shared by the dashboard and GET /me/next.
    """
    roadmap_path = snapshot.path_by_roadmap.get(roadmap_id, [])
    statuses = topic_states(roadmap_path, snapshot.prerequisites, completed)
    first_unfinished = None
    for topic_id in roadmap_path:
        state = statuses[topic_id].state
        if state == TopicState.READY:
            return snapshot.topics_by_id[topic_id]
        if state == TopicState.LOCKED and first_unfinished is None:
            first_unfinished = topic_id
    if first_unfinished is None:
        return None
    return snapshot.topics_by_id[first_unfinished]


class LearnerViewService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def roadmaps(self) -> list[MyRoadmapSummary]:
        snapshot = await CatalogService(self.db).snapshot()
        completed, _bookmarked = await my_topic_state(self.db, self.user_id)
        results = []
        for roadmap in snapshot.roadmaps:
            done = count_done(roadmap, completed)
            results.append(
                MyRoadmapSummary(
                    **roadmap.model_dump(exclude={"sections"}),
                    completed_topic_count=done,
                    completion_percent=percent_down(done, roadmap.topic_count),
                )
            )
        return results

    async def roadmap(self, roadmap_id: str) -> MyRoadmapDetail:
        snapshot = await CatalogService(self.db).snapshot()
        roadmap = find_roadmap(snapshot, roadmap_id)  # 404 before any personal query
        completed, bookmarked = await my_topic_state(self.db, self.user_id)
        topic_ids = []
        for section in roadmap.sections:
            for topic in section.topics:
                topic_ids.append(topic.id)
        statuses = topic_states(topic_ids, snapshot.prerequisites, completed)

        sections = []
        roadmap_done = 0
        for section in roadmap.sections:
            topics = []
            section_done = 0
            for topic in section.topics:
                completed_at = completed.get(topic.id)
                if completed_at is not None:
                    section_done = section_done + 1
                topics.append(
                    MyTopic(
                        **topic.model_dump(),
                        is_completed=completed_at is not None,
                        completed_at=completed_at,
                        is_bookmarked=topic.id in bookmarked,
                        state=statuses[topic.id].state,
                        locked_by=statuses[topic.id].locked_by,
                    )
                )
            sections.append(
                MySection(
                    id=section.id,
                    title=section.title,
                    estimated_minutes=section.estimated_minutes,
                    completed_topic_count=section_done,
                    topics=topics,
                )
            )
            roadmap_done = roadmap_done + section_done

        return MyRoadmapDetail(
            **roadmap.model_dump(exclude={"sections"}),
            completed_topic_count=roadmap_done,
            completion_percent=percent_down(roadmap_done, roadmap.topic_count),
            sections=sections,
        )
