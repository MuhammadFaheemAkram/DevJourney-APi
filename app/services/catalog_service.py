"""
CatalogService: reading the published catalog.

Every catalog endpoint answers from a CatalogSnapshot: the whole published
catalog for ONE release, already shaped into responses, kept in memory.

    request -> "what is the newest release?" (1 tiny query)
            -> snapshot for that release in memory?  yes -> answer, no more SQL
                                                     no  -> build it (5 queries), keep it, answer

A CACHE KEYED BY VERSION NEVER NEEDS INVALIDATING
-------------------------------------------------
The hard part of caching is knowing when the cached copy is out of date.
Here the question answers itself: the catalog changes ONLY by publishing a
new release, so "snapshot for release 3" is correct forever. When release
4 appears, the next request simply doesn't find "4" in memory and builds it.
No timers, no "delete the cache when X changes", no stale reads.

It also works with SEVERAL server processes: each keeps its own snapshot,
and each checks the newest release in the shared database on every request.

The limit: the snapshot must fit in memory. Ours is ~67 topics (~100 KB).
A catalog of millions of rows would need a different shape (pages, Redis,
a CDN); Phase 8 measures where that line is.

READING A CONSISTENT CATALOG: REPEATABLE READ
---------------------------------------------
Building a snapshot takes 6 queries (release, roadmaps, sections, topics,
resources, challenges). If an import COMMITTED between query 1 and query 4,
the default READ COMMITTED isolation would let us see release 3's number
with release 4's topics: a snapshot labeled "3" holding a mix. REPEATABLE
READ makes all queries of the transaction see the database as it was at
the FIRST one (one MVCC snapshot), so the label and the rows always agree.
(Momentum's /sync/changes used the same tool, Phase 4.)
"""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ConflictError, NotFoundError
from app.core.sql_lists import id_in
from app.domain.graph import topological_order
from app.models import (
    CatalogRelease,
    Challenge,
    Difficulty,
    Resource,
    ResourceType,
    Roadmap,
    Section,
    Topic,
    TopicPrerequisite,
)
from app.schemas import (
    CatalogChangesResponse,
    CatalogResponse,
    ChallengeResponse,
    ResourceResponse,
    RoadmapDetail,
    RoadmapSummary,
    SectionResponse,
    TopicDetail,
    TopicResponse,
)
from app.schemas.catalog import TopicRef, TopicRow

logger = logging.getLogger(__name__)


class CatalogNotPublishedError(NotFoundError):
    """No release yet (a fresh database: run scripts/import_content.py)."""

    code = "CATALOG_NOT_PUBLISHED"


class CatalogResyncError(ConflictError):
    """
    `since` is NEWER than the newest release: the app's copy came from a
    different database (a reset dev server, a restored backup). A delta
    can't fix that: download the whole catalog again (GET /catalog).
    """

    code = "CATALOG_RESYNC"


def hours_rounded_up(minutes: int) -> int:
    """95 min -> 2 h. Plain integer arithmetic: (minutes + 59) // 60."""
    return (minutes + 59) // 60


@dataclass
class CatalogSnapshot:
    """The published catalog of ONE release, ready to answer every catalog endpoint."""

    release: int
    published_at: datetime
    roadmaps: list[RoadmapDetail]
    resources: list[ResourceResponse]
    challenges: list[ChallengeResponse]
    roadmaps_by_id: dict[str, RoadmapDetail] = field(default_factory=dict)
    topics_by_id: dict[str, TopicDetail] = field(default_factory=dict)
    resources_by_id: dict[str, ResourceResponse] = field(default_factory=dict)
    challenges_by_id: dict[str, ChallengeResponse] = field(default_factory=dict)
    # GET /catalog, already serialized: the biggest answer is built once per release.
    catalog_json: bytes = b""
    # Phase 5: THE LEARNING GRAPH, ready for every learner's request.
    prerequisites: dict[str, list[str]] = field(default_factory=dict)  # topic -> what it needs
    dependents: dict[str, list[str]] = field(default_factory=dict)  # topic -> what needs it
    path: list[str] = field(default_factory=list)  # every topic, each after its prerequisites
    path_by_roadmap: dict[str, list[str]] = field(default_factory=dict)
    path_rank: dict[str, int] = field(default_factory=dict)  # topic -> its index in `path`

    def summaries(self) -> list[RoadmapSummary]:
        results = []
        for roadmap in self.roadmaps:
            # model_validate(roadmap) keeps the summary fields, drops `sections`.
            results.append(RoadmapSummary.model_validate(roadmap.model_dump()))
        return results


# One per process: {release number: snapshot}. Only the newest is kept.
_snapshots: dict[int, CatalogSnapshot] = {}
# Many requests may miss the cache at the same moment (right after a release);
# the lock makes ONE of them build while the others wait for its result.
_build_lock = asyncio.Lock()


# GET /catalog/changes answers, serialized: {(newest release, since): JSON bytes}.
# At most one entry per older release, and only for the newest release.
_changes: dict[tuple[int, int], bytes] = {}


def forget_snapshots() -> None:
    """For the tests: start from an empty cache."""
    _snapshots.clear()
    _changes.clear()


class CatalogService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def newest_release(self) -> CatalogRelease:
        """The live release. Raises CatalogNotPublishedError on an empty database."""
        release = (
            await self.db.scalars(select(CatalogRelease).order_by(CatalogRelease.number.desc()).limit(1))
        ).first()
        if release is None:
            raise CatalogNotPublishedError("No catalog has been published yet.")
        return release

    async def snapshot(self) -> CatalogSnapshot:
        """The snapshot of the newest release, from memory or freshly built."""
        await self._begin_repeatable_read()
        release = await self.newest_release()
        cached = _snapshots.get(release.number)
        if cached is not None:
            await self.db.rollback()  # end the read-only transaction: the connection goes back to the pool
            return cached

        async with _build_lock:
            cached = _snapshots.get(release.number)  # built by someone else while we waited?
            if cached is None:
                cached = await self._build(release)
                _snapshots.clear()  # keep only the newest
                _snapshots[release.number] = cached
                logger.info("Built catalog snapshot for release %s", release.number)
        await self.db.rollback()
        return cached

    async def changes(self, since: int) -> tuple[int, bytes]:
        """
        GET /catalog/changes?since=N: (newest release, the JSON answer).

        Every catalog row carries `changed_in_release` (app/models/catalog.py),
        so "what changed after release N?" is one indexed query per table:

            WHERE changed_in_release > N
              retired_in_release IS NULL  -> an UPSERT (new or edited row)
              otherwise                   -> a REMOVAL (retired after N)

        One REPEATABLE READ transaction, like the snapshot: the release number
        and the rows come from the same moment. The answer for (newest, N)
        never changes, so it is built once and kept as bytes.
        """
        await self._begin_repeatable_read()
        release = (await self.newest_release()).number
        if since > release:
            await self.db.rollback()
            raise CatalogResyncError(
                f"Release {since} does not exist (the newest is {release}). Download GET /catalog again."
            )
        cached = _changes.get((release, since))
        if cached is not None:
            await self.db.rollback()
            return release, cached

        upserts = {"roadmaps": [], "sections": [], "topics": [], "resources": [], "challenges": []}
        removals = {"roadmaps": [], "sections": [], "topics": [], "resources": [], "challenges": []}
        for name, model in (
            ("roadmaps", Roadmap),
            ("sections", Section),
            ("topics", Topic),
            ("resources", Resource),
            ("challenges", Challenge),
        ):
            rows = await self.db.scalars(
                select(model).where(model.changed_in_release > since).order_by(model.sort_order, model.id)
            )
            for row in rows:
                if row.retired_in_release is None:
                    upserts[name].append(row)
                else:
                    removals[name].append(row.id)
        # Phase 5: a topic row carries its prerequisite list (the importer
        # stamps a topic whenever that list changes).
        topic_rows = []
        if upserts["topics"]:
            changed_ids = []
            for row in upserts["topics"]:
                changed_ids.append(row.id)
            needed: dict[str, list[str]] = {}
            edges = await self.db.scalars(
                select(TopicPrerequisite)
                .where(id_in(TopicPrerequisite.topic_id, changed_ids))  # one array parameter
                .order_by(TopicPrerequisite.position)
            )
            for edge in edges:
                needed.setdefault(edge.topic_id, []).append(edge.prerequisite_id)
            for row in upserts["topics"]:
                topic_rows.append(
                    TopicRow(
                        id=row.id,
                        section_id=row.section_id,
                        roadmap_id=row.roadmap_id,
                        title=row.title,
                        description=row.description,
                        difficulty=row.difficulty,
                        estimated_minutes=row.estimated_minutes,
                        objectives=list(row.objectives),
                        prerequisite_ids=needed.get(row.id, []),
                        sort_order=row.sort_order,
                    )
                )
        upserts["topics"] = topic_rows
        # Build the answer BEFORE rollback(): rollback expires the loaded rows,
        # and reading them afterwards would need hidden queries (MissingGreenlet).
        answer = CatalogChangesResponse.model_validate(
            {"from_release": since, "release": release, "upserts": upserts, "removals": removals}
        )
        await self.db.rollback()
        body = answer.model_dump_json(by_alias=True).encode("utf-8")
        for key in list(_changes):
            if key[0] != release:  # answers for an older newest release are useless now
                del _changes[key]
        _changes[(release, since)] = body
        return release, body

    async def _begin_repeatable_read(self) -> None:
        """
        Must run BEFORE the first query of the transaction (the isolation level
        is chosen when the transaction starts). Harmless if already set.
        """
        if not self.db.in_transaction():
            await self.db.connection(execution_options={"isolation_level": "REPEATABLE READ"})

    # ------------------------------------------------------------ building

    async def _build(self, release: CatalogRelease) -> CatalogSnapshot:
        """
        6 queries (roadmaps, sections, topics, resources, challenges, the
        prerequisite edges), then everything else is Python over those rows.
        """
        # Phase 4: RETIRED rows stay in the tables (history points at them)
        # but are not part of the catalog.
        def live(model):
            return select(model).where(model.retired_in_release.is_(None))

        roadmap_rows = list(await self.db.scalars(live(Roadmap).order_by(Roadmap.sort_order)))
        section_rows = list(await self.db.scalars(live(Section).order_by(Section.roadmap_id, Section.sort_order)))
        topic_rows = list(await self.db.scalars(live(Topic).order_by(Topic.roadmap_id, Topic.sort_order)))
        resource_rows = list(await self.db.scalars(live(Resource).order_by(Resource.sort_order)))
        challenge_rows = list(await self.db.scalars(live(Challenge).order_by(Challenge.sort_order)))
        edge_rows = list(await self.db.scalars(select(TopicPrerequisite).order_by(TopicPrerequisite.position)))

        prerequisites: dict[str, list[str]] = {}
        dependents: dict[str, list[str]] = {}
        for edge in edge_rows:
            prerequisites.setdefault(edge.topic_id, []).append(edge.prerequisite_id)
            dependents.setdefault(edge.prerequisite_id, []).append(edge.topic_id)

        # THE PATH (Phase 5): the catalog's topic order (roadmap by roadmap,
        # file order), re-ordered only where a prerequisite comes later.
        roadmap_rank = {}
        for index, roadmap_row in enumerate(roadmap_rows):
            roadmap_rank[roadmap_row.id] = index
        file_order = []
        for topic_row in sorted(topic_rows, key=lambda row: (roadmap_rank[row.roadmap_id], row.sort_order)):
            file_order.append(topic_row.id)
        path = topological_order(file_order, prerequisites)
        path_rank = {}
        for index, topic_id in enumerate(path):
            path_rank[topic_id] = index
        roadmap_of = {}
        title_of = {}
        for topic_row in topic_rows:
            roadmap_of[topic_row.id] = topic_row.roadmap_id
            title_of[topic_row.id] = topic_row.title
        path_by_roadmap: dict[str, list[str]] = {}
        for topic_id in path:
            path_by_roadmap.setdefault(roadmap_of[topic_id], []).append(topic_id)

        def refs(topic_ids: list[str]) -> list[TopicRef]:
            results = []
            for topic_id in topic_ids:
                results.append(TopicRef(id=topic_id, title=title_of[topic_id], roadmap_id=roadmap_of[topic_id]))
            return results

        resources = []
        resources_by_topic: dict[str, list[ResourceResponse]] = {}
        for row in resource_rows:
            resource = ResourceResponse.model_validate(row)
            resources.append(resource)
            resources_by_topic.setdefault(row.topic_id, []).append(resource)

        challenges = []
        challenges_by_topic: dict[str, list[ChallengeResponse]] = {}
        for row in challenge_rows:
            challenge = ChallengeResponse.model_validate(row)
            challenges.append(challenge)
            if row.topic_id is not None:
                challenges_by_topic.setdefault(row.topic_id, []).append(challenge)

        topics_by_section: dict[str, list[Topic]] = {}
        for row in topic_rows:
            topics_by_section.setdefault(row.section_id, []).append(row)

        sections_by_roadmap: dict[str, list[Section]] = {}
        for row in section_rows:
            sections_by_roadmap.setdefault(row.roadmap_id, []).append(row)

        roadmaps = []
        roadmaps_by_id = {}
        topics_by_id = {}
        for roadmap_row in roadmap_rows:
            sections = []
            ordered_topics: list[tuple[Topic, Section]] = []  # the roadmap's topics in path order
            roadmap_minutes = 0
            topic_count = 0
            for section_row in sections_by_roadmap.get(roadmap_row.id, []):
                topics = []
                section_minutes = 0
                for topic_row in topics_by_section.get(section_row.id, []):
                    topics.append(
                        TopicResponse(
                            id=topic_row.id,
                            title=topic_row.title,
                            description=topic_row.description,
                            difficulty=topic_row.difficulty,
                            estimated_minutes=topic_row.estimated_minutes,
                            objectives=list(topic_row.objectives),
                            prerequisite_ids=prerequisites.get(topic_row.id, []),
                        )
                    )
                    ordered_topics.append((topic_row, section_row))
                    section_minutes = section_minutes + topic_row.estimated_minutes
                sections.append(
                    SectionResponse(
                        id=section_row.id, title=section_row.title, estimated_minutes=section_minutes, topics=topics
                    )
                )
                roadmap_minutes = roadmap_minutes + section_minutes
                topic_count = topic_count + len(topics)

            roadmap = RoadmapDetail(
                id=roadmap_row.id,
                title=roadmap_row.title,
                description=roadmap_row.description,
                category=roadmap_row.category,
                section_count=len(sections),
                topic_count=topic_count,
                estimated_minutes=roadmap_minutes,
                estimated_hours=hours_rounded_up(roadmap_minutes),
                sections=sections,
            )
            roadmaps.append(roadmap)
            roadmaps_by_id[roadmap.id] = roadmap

            # Previous / next follow the PATH, so "Next topic" never jumps
            # ahead of a prerequisite.
            roadmap_path = path_by_roadmap.get(roadmap_row.id, [])
            for topic_row, section_row in ordered_topics:
                index = roadmap_path.index(topic_row.id)
                previous_id = None
                next_id = None
                if index > 0:
                    previous_id = roadmap_path[index - 1]
                if index < len(roadmap_path) - 1:
                    next_id = roadmap_path[index + 1]
                topics_by_id[topic_row.id] = TopicDetail(
                    id=topic_row.id,
                    roadmap_id=roadmap_row.id,
                    roadmap_title=roadmap_row.title,
                    section_id=section_row.id,
                    section_title=section_row.title,
                    title=topic_row.title,
                    description=topic_row.description,
                    difficulty=topic_row.difficulty,
                    estimated_minutes=topic_row.estimated_minutes,
                    objectives=list(topic_row.objectives),
                    resources=resources_by_topic.get(topic_row.id, []),
                    challenges=challenges_by_topic.get(topic_row.id, []),
                    prerequisites=refs(prerequisites.get(topic_row.id, [])),
                    unlocks=refs(dependents.get(topic_row.id, [])),
                    previous_topic_id=previous_id,
                    next_topic_id=next_id,
                )

        snapshot = CatalogSnapshot(
            release=release.number,
            published_at=release.published_at,
            roadmaps=roadmaps,
            resources=resources,
            challenges=challenges,
            roadmaps_by_id=roadmaps_by_id,
            topics_by_id=topics_by_id,
            prerequisites=prerequisites,
            dependents=dependents,
            path=path,
            path_by_roadmap=path_by_roadmap,
            path_rank=path_rank,
        )
        # Phase 2: "does this id exist?" for every personal write, answered from memory.
        for resource in resources:
            snapshot.resources_by_id[resource.id] = resource
        for challenge in challenges:
            snapshot.challenges_by_id[challenge.id] = challenge
        catalog = CatalogResponse(
            release=release.number,
            published_at=release.published_at,
            roadmaps=roadmaps,
            resources=resources,
            challenges=challenges,
        )
        # by_alias: camelCase keys, exactly as FastAPI would send them.
        snapshot.catalog_json = catalog.model_dump_json(by_alias=True).encode("utf-8")
        return snapshot


# ------------------------------------------------------------- lookups
# Pure functions over a snapshot (no database), used by the routes.


def find_roadmap(snapshot: CatalogSnapshot, roadmap_id: str) -> RoadmapDetail:
    roadmap = snapshot.roadmaps_by_id.get(roadmap_id)
    if roadmap is None:
        raise NotFoundError("Roadmap not found.")
    return roadmap


def find_topic(snapshot: CatalogSnapshot, topic_id: str) -> TopicDetail:
    topic = snapshot.topics_by_id.get(topic_id)
    if topic is None:
        raise NotFoundError("Topic not found.")
    return topic


def filter_resources(
    snapshot: CatalogSnapshot, resource_type: ResourceType | None, topic_id: str | None
) -> list[ResourceResponse]:
    results = []
    for resource in snapshot.resources:
        if resource_type is not None and resource.type != resource_type:
            continue
        if topic_id is not None and resource.topic_id != topic_id:
            continue
        results.append(resource)
    return results


def filter_challenges(
    snapshot: CatalogSnapshot, difficulty: Difficulty | None, topic_id: str | None
) -> list[ChallengeResponse]:
    results = []
    for challenge in snapshot.challenges:
        if difficulty is not None and challenge.difficulty != difficulty:
            continue
        if topic_id is not None and challenge.topic_id != topic_id:
            continue
        results.append(challenge)
    return results
