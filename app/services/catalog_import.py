"""
PUBLISHING the content files as a catalog release.

    content/*.yaml --load_content()--> Content --import_content()--> tables + release N
    CMS draft      --assemble------->  Content --publish_content()-> (same)

Called by scripts/import_content.py, by the CMS publish (Phase 4) and by
the tests. One publish is ONE transaction:

    1. take the publishing lock (one publish at a time)
    2. compare the content hash with the newest release: same -> stop, no release
    3. upsert every roadmap, section, topic, resource and challenge,
       stamping the rows that really changed with the new release number
    4. replace the prerequisite edges (Phase 5), stamp the topics whose
       prerequisites changed, and check the graph for cycles IN SQL
    5. RETIRE the rows that are no longer in the content (never delete)
    6. refresh the search index for the rows this release changed (Phase 6,
       app/services/search_index.py)
    7. write the release row (number = newest + 1)
    8. COMMIT

ATOMIC PUBLISHING (why one transaction matters)
-----------------------------------------------
An import touches ~130 rows. If readers could see them change one by one,
a phone downloading the catalog half-way through could get a topic whose
section doesn't exist yet. PostgreSQL's MVCC prevents that for free: until
COMMIT, every reader keeps seeing the OLD catalog, complete; at COMMIT, the
new one appears all at once. Readers never wait and never see a mix.
(Android analogy: Room's withTransaction, which the app's DemoDataSeeder
used for the same reason.)

THE PUBLISHING LOCK: pg_advisory_xact_lock
------------------------------------------
Two imports at the same moment (two deploys, or an editor double-clicking
"publish" in Phase 4) would both read "newest release = 3" and both try to
create release 4. An ADVISORY lock is a lock on a NUMBER we choose, not on a
row or table: PostgreSQL just guarantees that only one transaction holds
number 4242 at a time. The second import waits at step 1 until the first
commits, then reads "newest = 4, same hash" and stops. The `_xact_` variant
is released automatically at COMMIT/ROLLBACK, so it can never leak.
(tests/test_catalog_import.py runs two imports at once to prove it.)

DEFERRED CONSTRAINT: moving a section to another roadmap
--------------------------------------------------------
topics.(section_id, roadmap_id) must match a section (app/models/catalog.py).
If an editor moves a whole section to another roadmap, step 3 updates the
section first and its topics a moment later. Checked after EACH statement,
the foreign key would fail in between. It is DEFERRABLE INITIALLY DEFERRED,
so PostgreSQL checks it at COMMIT, when both sides agree again.

RETIRING, NOT DELETING (Phase 4)
--------------------------------
A topic removed from the content is never deleted: it is RETIRED
(retired_in_release = N). It leaves the catalog, the snapshot and every
percentage, but its row stays, so learners' progress, notes and history
still point at something real (the RESTRICT foreign keys of
app/models/learning.py never fire). Bookmarks on retired topics and
resources ARE deleted, in the same transaction: a bookmark is a pointer to
"something I want to open", and a retired thing can't be opened.
If editors bring the id back, the upsert un-retires it.
(Phases 1-3 deleted, and refused the import when learners had history.)

ONLY REAL CHANGES COUNT
-----------------------
Every row remembers the release that last changed it (changed_in_release).
The upsert only updates a row whose values really differ:

    INSERT ... ON CONFLICT (id) DO UPDATE SET ..., changed_in_release = N
    WHERE (topics.title, topics.estimated_minutes, ...) differ from the new values

so a release that fixes one typo marks exactly ONE row as changed, and
GET /catalog/changes?since=N-1 sends that one row (app/services/catalog_service.py).

WHO CALLS WHAT
    publish_content()   the work, inside the CALLER's transaction (no commit):
                        the CMS publish (app/services/review_service.py) adds
                        its review and audit rows to the same transaction
    import_content()    publish_content() + COMMIT: the tests and older callers
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sql_lists import batches, id_in, id_not_in
from app.domain.content import Content, ContentError
from app.services.search_index import refresh_search_index
from app.models import (
    CatalogRelease,
    Challenge,
    Resource,
    ResourceBookmark,
    Roadmap,
    Section,
    Topic,
    TopicBookmark,
    TopicPrerequisite,
)

logger = logging.getLogger(__name__)

# Any constant number works; it just has to be the same for every importer.
PUBLISH_LOCK_KEY = 4242


@dataclass
class ImportResult:
    changed: bool
    release: int | None  # the new release, or the current one when nothing changed
    counts: dict[str, int] = field(default_factory=dict)
    changed_rows: dict[str, int] = field(default_factory=dict)  # created, edited, moved or un-retired
    retired: dict[str, int] = field(default_factory=dict)  # left the catalog in this release


def _rows(content: Content) -> dict[str, list[dict]]:
    """The content as plain row dicts per table, with sort orders from the file order."""
    roadmaps = []
    sections = []
    topics = []
    resources = []
    challenges = []
    edges = []  # Phase 5: topic_prerequisites rows
    resource_order = 0
    for roadmap_index, roadmap in enumerate(content.roadmaps):
        roadmaps.append(
            {
                "id": roadmap.id,
                "title": roadmap.title,
                "description": roadmap.description,
                "category": roadmap.category,
                "sort_order": roadmap_index,
            }
        )
        topic_index = 0  # counts across the whole roadmap
        for section_index, section in enumerate(roadmap.sections):
            sections.append(
                {"id": section.id, "roadmap_id": roadmap.id, "title": section.title, "sort_order": section_index}
            )
            for topic in section.topics:
                topics.append(
                    {
                        "id": topic.id,
                        "section_id": section.id,
                        "roadmap_id": roadmap.id,
                        "title": topic.title,
                        "description": topic.description,
                        "difficulty": topic.difficulty,
                        "estimated_minutes": topic.estimated_minutes,
                        "objectives": list(topic.objectives),
                        "sort_order": topic_index,
                    }
                )
                topic_index = topic_index + 1
                for position, prerequisite_id in enumerate(topic.prerequisites):
                    edges.append({"topic_id": topic.id, "prerequisite_id": prerequisite_id, "position": position})
                for resource in topic.resources:
                    resources.append(
                        {
                            "id": resource.id,
                            "topic_id": topic.id,
                            "title": resource.title,
                            "url": resource.url,
                            "type": resource.type,
                            "source": resource.source,
                            "description": resource.description,
                            "sort_order": resource_order,
                        }
                    )
                    resource_order = resource_order + 1
    for challenge_index, challenge in enumerate(content.challenges):
        challenges.append(
            {
                "id": challenge.id,
                "topic_id": challenge.topic,
                "title": challenge.title,
                "description": challenge.description,
                "difficulty": challenge.difficulty,
                "sort_order": challenge_index,
            }
        )
    return {
        "roadmaps": roadmaps,
        "sections": sections,
        "topics": topics,
        "resources": resources,
        "challenges": challenges,
        "prerequisites": edges,
    }


# The five tables in the order rows must be WRITTEN (parents before children).
TABLES = (
    ("roadmaps", Roadmap),
    ("sections", Section),
    ("topics", Topic),
    ("resources", Resource),
    ("challenges", Challenge),
)


async def _upsert(db: AsyncSession, model, rows: list[dict], release: int) -> set[str]:
    """
    INSERT ... ON CONFLICT (id) DO UPDATE, but only for rows that really
    changed (or come back from retirement). Returns the ids that were
    inserted or updated (RETURNING id: skipped, unchanged rows return
    nothing). `excluded` is PostgreSQL's name for "the row I tried to insert".
    """
    changed: set[str] = set()
    # In batches: one multi-row INSERT can't carry more than 32,767 values
    # (app/core/sql_lists.py). Same transaction, so still all or nothing.
    for batch in batches(rows):
        values = []
        for row in batch:
            values.append({**row, "changed_in_release": release, "retired_in_release": None})
        statement = insert(model).values(values)

        new_values = {"changed_in_release": release, "retired_in_release": None}
        differences = [model.retired_in_release.is_not(None)]  # coming back counts as a change
        for column_name in rows[0]:
            if column_name == "id":
                continue
            new_values[column_name] = statement.excluded[column_name]
            column = getattr(model, column_name)
            # IS DISTINCT FROM: like !=, but NULL vs 'x' is "different" (!= would say NULL).
            differences.append(column.is_distinct_from(statement.excluded[column_name]))

        statement = statement.on_conflict_do_update(
            index_elements=["id"], set_=new_values, where=or_(*differences)
        ).returning(model.id)
        changed = changed | set(await db.scalars(statement))
    return changed


# THE SQL CROSS-CHECK FOR CYCLES
# The content check already refused cycles (Kahn's algorithm in Python,
# app/domain/graph.py). This asks the DATABASE the same question about the
# edges it now holds, a second opinion from an independent implementation.
#
# WITH RECURSIVE walks the graph: start with every edge (topic -> its
# prerequisite), then repeatedly follow the prerequisite's own edges.
# PostgreSQL's CYCLE clause (PG 14+) remembers the path of each walk and
# marks the step where a topic appears a second time: that walk went round
# a cycle. Without CYCLE, the recursion would never end on a cyclic graph.
CYCLE_SQL = text(
    """
    WITH RECURSIVE walk(start_id, topic_id) AS (
        SELECT topic_id, prerequisite_id FROM topic_prerequisites
        UNION ALL
        SELECT walk.start_id, edge.prerequisite_id
        FROM walk JOIN topic_prerequisites AS edge ON edge.topic_id = walk.topic_id
    ) CYCLE topic_id SET is_cycle USING path
    SELECT start_id, path::text FROM walk WHERE is_cycle LIMIT 1
    """
)


async def sql_cycle(db: AsyncSession) -> str | None:
    """None, or a description of one cycle found by the recursive CTE."""
    row = (await db.execute(CYCLE_SQL)).first()
    if row is None:
        return None
    return f"starting at {row.start_id}: {row.path}"


async def _sync_prerequisites(db: AsyncSession, edges: list[dict], release: int) -> set[str]:
    """
    Make topic_prerequisites match the content, and stamp every topic whose
    prerequisite LIST changed with the release (so GET /catalog/changes
    sends it: the list travels on the topic row). Returns those topic ids.
    """
    before: dict[str, list[str]] = {}
    for edge in await db.scalars(select(TopicPrerequisite).order_by(TopicPrerequisite.position)):
        before.setdefault(edge.topic_id, []).append(edge.prerequisite_id)
    after: dict[str, list[str]] = {}
    for edge in edges:  # already in position order
        after.setdefault(edge["topic_id"], []).append(edge["prerequisite_id"])

    changed = set()
    for topic_id in set(before) | set(after):
        if before.get(topic_id, []) != after.get(topic_id, []):
            changed.add(topic_id)

    # The table is small (one row per edge): replacing it is simpler than
    # working out each insert and delete, and it's inside the publish transaction.
    await db.execute(delete(TopicPrerequisite))
    for batch in batches(edges):
        await db.execute(insert(TopicPrerequisite).values(batch))

    cycle = await sql_cycle(db)
    if cycle is not None:  # can't happen after the Python check; if it does, publish nothing
        raise ContentError([f"the database found a prerequisite cycle {cycle}"])

    if changed:
        await db.execute(
            update(Topic)
            .where(id_in(Topic.id, changed), Topic.changed_in_release != release)
            .values(changed_in_release=release)
        )
    return changed


async def _retire_missing(db: AsyncSession, model, keep_ids: list[str], release: int) -> int:
    """Rows that are live but no longer in the content leave the catalog in this release."""
    result = await db.execute(
        update(model)
        .where(id_not_in(model.id, keep_ids), model.retired_in_release.is_(None))
        .values(retired_in_release=release, changed_in_release=release)
    )
    return result.rowcount


async def _forget_bookmarks_of_retired(db: AsyncSession, release: int) -> None:
    retired_topics = select(Topic.id).where(Topic.retired_in_release == release)
    await db.execute(delete(TopicBookmark).where(TopicBookmark.topic_id.in_(retired_topics)))
    retired_resources = select(Resource.id).where(Resource.retired_in_release == release)
    await db.execute(delete(ResourceBookmark).where(ResourceBookmark.resource_id.in_(retired_resources)))


async def _keep_retired_topics_with_their_section(db: AsyncSession) -> None:
    """
    A retired topic still points at its section, and topics.(section_id,
    roadmap_id) must match the section (a deferred foreign key). If editors
    MOVE that section to another roadmap, the live topics move with it (the
    upsert), and this moves the retired ones too, so the check at COMMIT passes.
    """
    await db.execute(
        update(Topic)
        .where(Topic.section_id == Section.id, Topic.roadmap_id != Section.roadmap_id)
        .values(roadmap_id=Section.roadmap_id)
    )


async def newest_release(db: AsyncSession) -> CatalogRelease | None:
    return (await db.scalars(select(CatalogRelease).order_by(CatalogRelease.number.desc()).limit(1))).first()


async def take_publish_lock(db: AsyncSession) -> None:
    """
    THE CATALOG LOCK. Every write to the catalog AND to the CMS draft takes
    it first (app/services/draft_service.py), always in that order, so
    publishes and draft edits run one at a time and can never deadlock.
    Held until COMMIT / ROLLBACK.
    """
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PUBLISH_LOCK_KEY})


async def publish_content(
    db: AsyncSession, content: Content, note: str | None = None, published_by: uuid.UUID | None = None
) -> ImportResult:
    """
    Publish `content` as the next release INSIDE the caller's transaction
    (no commit). Unchanged content (same hash) publishes nothing.
    """
    await take_publish_lock(db)

    newest = await newest_release(db)
    content_hash = content.content_hash()
    if newest is not None and newest.content_hash == content_hash:
        return ImportResult(changed=False, release=newest.number, counts=content.counts())

    # The number comes FIRST now: every changed row is stamped with it.
    number = 1 if newest is None else newest.number + 1
    rows = _rows(content)

    changed_ids = {}
    for name, model in TABLES:  # parents before children, so every foreign key finds its row
        changed_ids[name] = await _upsert(db, model, rows[name], number)
    # Phase 5: after the topics exist (the edges' foreign keys point at them).
    changed_ids["topics"] = changed_ids["topics"] | await _sync_prerequisites(db, rows["prerequisites"], number)
    changed_rows = {}
    for name, ids in changed_ids.items():
        changed_rows[name] = len(ids)

    retired = {}
    for name, model in reversed(TABLES):  # children first, for symmetry with the old deletes
        keep = []
        for row in rows[name]:
            keep.append(row["id"])
        retired[name] = await _retire_missing(db, model, keep, number)

    await _keep_retired_topics_with_their_section(db)
    await _forget_bookmarks_of_retired(db, number)
    await refresh_search_index(db, number)

    db.add(
        CatalogRelease(
            number=number,
            content_hash=content_hash,
            summary=content.counts(),
            note=note,
            published_by=published_by,
        )
    )
    await db.flush()
    logger.info("Publishing catalog release %s (%s)", number, content.counts())
    return ImportResult(
        changed=True, release=number, counts=content.counts(), changed_rows=changed_rows, retired=retired
    )


async def import_content(
    db: AsyncSession, content: Content, note: str | None = None, published_by: uuid.UUID | None = None
) -> ImportResult:
    """Publish `content` as the next release (or do nothing if it is unchanged), and COMMIT."""
    result = await publish_content(db, content, note=note, published_by=published_by)
    if result.changed:
        await db.commit()  # the deferred foreign key is checked here; readers switch to the new catalog
    else:
        await db.rollback()  # releases the lock; nothing to publish
    return result


# ----------------------------------------------- the reverse: tables -> Content


async def load_published_content(db: AsyncSession) -> Content | None:
    """
    The LIVE catalog (retired rows left out) as a Content object, exactly as
    if it had been read from the files. The CMS starts its draft from it and
    compares the draft with it (app/services/draft_service.py). None before
    the first release.
    """
    if await newest_release(db) is None:
        return None

    def live(model):
        return select(model).where(model.retired_in_release.is_(None)).order_by(model.sort_order, model.id)

    roadmap_rows = list(await db.scalars(live(Roadmap)))
    section_rows = list(await db.scalars(live(Section)))
    topic_rows = list(await db.scalars(live(Topic)))
    resource_rows = list(await db.scalars(live(Resource)))
    challenge_rows = list(await db.scalars(live(Challenge)))

    resources_by_topic: dict[str, list[dict]] = {}
    for row in resource_rows:
        resources_by_topic.setdefault(row.topic_id, []).append(
            {
                "id": row.id,
                "title": row.title,
                "type": row.type,
                "url": row.url,
                "source": row.source,
                "description": row.description,
            }
        )
    prerequisites_by_topic: dict[str, list[str]] = {}
    for edge in await db.scalars(select(TopicPrerequisite).order_by(TopicPrerequisite.position)):
        prerequisites_by_topic.setdefault(edge.topic_id, []).append(edge.prerequisite_id)

    topics_by_section: dict[str, list[dict]] = {}
    for row in topic_rows:
        topics_by_section.setdefault(row.section_id, []).append(
            {
                "id": row.id,
                "title": row.title,
                "difficulty": row.difficulty,
                "estimated_minutes": row.estimated_minutes,
                "description": row.description,
                "objectives": list(row.objectives),
                "prerequisites": prerequisites_by_topic.get(row.id, []),
                "resources": resources_by_topic.get(row.id, []),
            }
        )
    sections_by_roadmap: dict[str, list[dict]] = {}
    for row in section_rows:
        sections_by_roadmap.setdefault(row.roadmap_id, []).append(
            {"id": row.id, "title": row.title, "topics": topics_by_section.get(row.id, [])}
        )
    roadmaps = []
    for row in roadmap_rows:
        roadmaps.append(
            {
                "id": row.id,
                "title": row.title,
                "category": row.category,
                "description": row.description,
                "sections": sections_by_roadmap.get(row.id, []),
            }
        )
    challenges = []
    for row in challenge_rows:
        challenges.append(
            {
                "id": row.id,
                "title": row.title,
                "difficulty": row.difficulty,
                "description": row.description,
                "topic": row.topic_id,
            }
        )
    return Content.model_validate({"roadmaps": roadmaps, "challenges": challenges})
