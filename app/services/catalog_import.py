"""
PUBLISHING the content files as a catalog release.

    content/*.yaml --load_content()--> Content --import_content()--> tables + release N

Called by scripts/import_content.py (and by the tests). One import is ONE
transaction:

    1. take the publishing lock (one import at a time)
    2. compare the content hash with the newest release: same -> stop, no release
    3. upsert every roadmap, section, topic, resource and challenge
    4. delete the rows that are no longer in the files
    5. write the release row (number = newest + 1)
    6. COMMIT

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

DELETING (Phase 1-3) vs RETIRING (Phase 4)
------------------------------------------
A topic removed from the files is deleted, UNLESS learners have history on
it: progress, learning events, notes (or, for a challenge, attempts). Then
the import stops BEFORE deleting anything and names the topics, and the
editor puts them back. The foreign keys are RESTRICT (app/models/learning.py),
so the database would refuse anyway; checking first turns a cryptic
IntegrityError into a message a person can act on. Bookmarks don't block:
they CASCADE away with the topic.
Phase 4 adds RETIRING: the topic leaves the catalog, but its row stays for
the history, so removing a topic never needs to be refused.
"""

import logging
from dataclasses import dataclass, field

from sqlalchemy import delete, exists, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.content import Content, ContentError
from app.models import (
    CatalogRelease,
    Challenge,
    ChallengeAttempt,
    LearningEvent,
    Note,
    Resource,
    Roadmap,
    Section,
    Topic,
    TopicProgress,
)

logger = logging.getLogger(__name__)

# Any constant number works; it just has to be the same for every importer.
PUBLISH_LOCK_KEY = 4242


@dataclass
class ImportResult:
    changed: bool
    release: int | None  # the new release, or the current one when nothing changed
    counts: dict[str, int] = field(default_factory=dict)
    removed: dict[str, int] = field(default_factory=dict)


def _rows(content: Content) -> dict[str, list[dict]]:
    """The content as plain row dicts per table, with sort orders from the file order."""
    roadmaps = []
    sections = []
    topics = []
    resources = []
    challenges = []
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
    }


async def _upsert(db: AsyncSession, model, rows: list[dict]) -> None:
    """
    INSERT ... ON CONFLICT (id) DO UPDATE SET every column = the new value.
    One statement per table: new rows are inserted, existing ones updated.
    `excluded` is PostgreSQL's name for "the row I tried to insert".
    """
    if not rows:
        return
    statement = insert(model).values(rows)
    new_values = {}
    for column_name in rows[0]:
        if column_name != "id":
            new_values[column_name] = statement.excluded[column_name]
    statement = statement.on_conflict_do_update(index_elements=["id"], set_=new_values)
    await db.execute(statement)


async def _delete_missing(db: AsyncSession, model, keep_ids: list[str]) -> int:
    result = await db.execute(delete(model).where(model.id.not_in(keep_ids)))
    return result.rowcount


async def _history_problems(db: AsyncSession, keep_topics: list[str], keep_challenges: list[str]) -> list[str]:
    """Topics / challenges missing from the files that learners have history on (one message each)."""
    problems = []
    topic_used = (
        exists().where(TopicProgress.topic_id == Topic.id)
        | exists().where(LearningEvent.topic_id == Topic.id)
        | exists().where(Note.topic_id == Topic.id)
    )
    used_topics = await db.scalars(
        select(Topic.id).where(Topic.id.not_in(keep_topics), topic_used).order_by(Topic.id)
    )
    for topic_id in used_topics:
        problems.append(
            f"topic '{topic_id}' was removed from the files, but learners have progress or notes on it; "
            "put it back (retiring topics arrives in Phase 4)"
        )

    challenge_used = exists().where(ChallengeAttempt.challenge_id == Challenge.id) | exists().where(
        LearningEvent.challenge_id == Challenge.id
    )
    used_challenges = await db.scalars(
        select(Challenge.id).where(Challenge.id.not_in(keep_challenges), challenge_used).order_by(Challenge.id)
    )
    for challenge_id in used_challenges:
        problems.append(f"challenge '{challenge_id}' was removed from the files, but learners have attempts on it; put it back")
    return problems


async def import_content(db: AsyncSession, content: Content, note: str | None = None) -> ImportResult:
    """Publish `content` as the next release (or do nothing if it is unchanged). Commits."""
    await db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PUBLISH_LOCK_KEY})

    newest = (
        await db.scalars(select(CatalogRelease).order_by(CatalogRelease.number.desc()).limit(1))
    ).first()
    content_hash = content.content_hash()
    if newest is not None and newest.content_hash == content_hash:
        # Read the number BEFORE rollback(): rollback expires every loaded
        # object, and reading an expired attribute would need a hidden query,
        # which async code can't run (MissingGreenlet; ConnectHub's lesson).
        current = newest.number
        await db.rollback()  # releases the lock; nothing to publish
        return ImportResult(changed=False, release=current, counts=content.counts())

    rows = _rows(content)
    # Parents before children, so every foreign key finds its row.
    await _upsert(db, Roadmap, rows["roadmaps"])
    await _upsert(db, Section, rows["sections"])
    await _upsert(db, Topic, rows["topics"])
    await _upsert(db, Resource, rows["resources"])
    await _upsert(db, Challenge, rows["challenges"])

    # Before deleting anything: would it erase a learner's history?
    keep_topics = []
    for row in rows["topics"]:
        keep_topics.append(row["id"])
    keep_challenges = []
    for row in rows["challenges"]:
        keep_challenges.append(row["id"])
    problems = await _history_problems(db, keep_topics, keep_challenges)
    if problems:
        await db.rollback()  # nothing was published
        raise ContentError(problems)

    # Children before parents when deleting (a topic can't go while its resources point at it).
    removed = {}
    for name, model in (
        ("challenges", Challenge),
        ("resources", Resource),
        ("topics", Topic),
        ("sections", Section),
        ("roadmaps", Roadmap),
    ):
        keep = []
        for row in rows[name]:
            keep.append(row["id"])
        removed[name] = await _delete_missing(db, model, keep)

    number = 1 if newest is None else newest.number + 1
    db.add(CatalogRelease(number=number, content_hash=content_hash, summary=content.counts(), note=note))
    await db.commit()  # the deferred foreign key is checked here; readers switch to the new catalog
    logger.info("Published catalog release %s (%s)", number, content.counts())
    return ImportResult(changed=True, release=number, counts=content.counts(), removed=removed)
