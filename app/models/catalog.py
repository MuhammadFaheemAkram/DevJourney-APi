"""
THE CATALOG: the learning content every learner sees, the same for everyone.

    roadmaps ──< sections ──< topics ──< resources
                                  └────< challenges (optional link)
    catalog_releases: one row per published version of all of the above

(The README's "The catalog" section explains what the catalog is, and why
both apps now share one.)

SHARED CONTENT vs PERSONAL STATE
--------------------------------
In both apps the catalog rows also carried the user's state: `isCompleted`
on topics, `isBookmarked` on resources, `status` + `solutionNotes` on
challenges. That only works with ONE user per database (the phone). On a
server, a topic is read by thousands of learners, and each has their own
"done". So these tables hold ONLY content; Phase 2 adds per-user tables
(progress, bookmarks, attempts) that point at the catalog's ids.

READABLE, STABLE IDS
--------------------
Catalog ids are slugs written by editors ("android-room"), not UUIDs:
  - they are PUBLIC names, like URLs: a link to /topics/android-room
    reads well and survives forever;
  - the content files reference them (a challenge's `topic:`), so they
    must be typeable;
  - learners' progress points at them, so they NEVER change once published
    (renaming a topic's TITLE is fine; its id stays).

ORDER
-----
`sort_order` is the position in the content file. The API returns every
list in display order, so the apps never sort.

WHERE ARE THE ESTIMATED HOURS?
------------------------------
Android stored `estimatedHours` on each roadmap (96 h for Android), typed
by hand, unrelated to its topics' minutes. Here the roadmap's estimate is
COMPUTED from its topics (app/services/catalog_service.py), so the two can
never disagree.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import Difficulty, ResourceType, RoadmapCategory

SLUG_LENGTH = 60


class ReleaseTrackedMixin:
    """
    Phase 4: every catalog row remembers its place in the release history.

        changed_in_release   the release that last CHANGED this row (created,
                             edited, moved or retired). "What changed since
                             release 3?" is then `WHERE changed_in_release > 3`
                             (GET /catalog/changes, app/services/catalog_service.py).
        retired_in_release   NULL while the row is in the catalog; the release
                             that removed it otherwise.

    RETIRING INSTEAD OF DELETING
    Learners' progress, notes and history point at topics (Phase 2). A
    removed topic is therefore never deleted: it is RETIRED. It disappears
    from the catalog and from percentages, but the row stays, so every
    learner's history still points at something real, and an app that
    downloaded release 3 can be told "android-room was removed in release 5".
    If editors bring the id back, it is simply un-retired.
    """

    changed_in_release: Mapped[int] = mapped_column(Integer, index=True)
    retired_in_release: Mapped[int | None] = mapped_column(Integer)


class Roadmap(ReleaseTrackedMixin, Base):
    __tablename__ = "roadmaps"

    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    category: Mapped[RoadmapCategory] = mapped_column(Enum(RoadmapCategory, name="roadmap_category"))
    sort_order: Mapped[int] = mapped_column(Integer)


class Section(ReleaseTrackedMixin, Base):
    """
    NEW as a table. Both apps only had a `sectionTitle` string on each topic
    and grouped topics by it. Two problems with that:
      - renaming a section meant editing every topic in it;
      - two sections with the same title merged by accident (Android's
        "App architecture" appeared twice, and groupBy joined them).
    A real row with an id fixes both.
    """

    __tablename__ = "sections"
    __table_args__ = (
        # Needed by the composite foreign key on topics (below).
        UniqueConstraint("id", "roadmap_id", name="uq_sections_id_roadmap_id"),
        Index("ix_sections_roadmap_order", "roadmap_id", "sort_order"),
    )

    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    roadmap_id: Mapped[str] = mapped_column(ForeignKey("roadmaps.id"))
    title: Mapped[str] = mapped_column(String(120))
    sort_order: Mapped[int] = mapped_column(Integer)


class Topic(ReleaseTrackedMixin, Base):
    __tablename__ = "topics"
    __table_args__ = (
        # THE ROADMAP COPY MUST MATCH THE SECTION'S ROADMAP
        # `roadmap_id` is a copy (the section already knows its roadmap). We
        # keep it because "all topics of roadmap X" is the most common query
        # (progress %, Phase 2), and it saves a join. A copy can go wrong, so
        # this composite foreign key makes the DATABASE check it: the pair
        # (section_id, roadmap_id) must exist in sections. A topic can't claim
        # to be in roadmap "ios" while its section belongs to "android".
        #
        # DEFERRABLE INITIALLY DEFERRED: checked at COMMIT instead of after
        # each statement, so the importer can move a whole section to another
        # roadmap in two steps (app/services/catalog_import.py).
        ForeignKeyConstraint(
            ["section_id", "roadmap_id"],
            ["sections.id", "sections.roadmap_id"],
            name="fk_topics_section_roadmap_sections",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint("estimated_minutes > 0", name="estimated_minutes_positive"),
        # cardinality() = number of elements in a PostgreSQL array.
        CheckConstraint("cardinality(objectives) BETWEEN 1 AND 6", name="objectives_count"),
        Index("ix_topics_roadmap_order", "roadmap_id", "sort_order"),
        Index("ix_topics_section_id", "section_id"),
    )

    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    section_id: Mapped[str] = mapped_column(String(SLUG_LENGTH))
    roadmap_id: Mapped[str] = mapped_column(String(SLUG_LENGTH))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    difficulty: Mapped[Difficulty] = mapped_column(Enum(Difficulty, name="difficulty"))
    estimated_minutes: Mapped[int] = mapped_column(Integer)
    # NEW for a PostgreSQL ARRAY column: a list of strings IN the row.
    # Android stored the list in one TEXT column joined with \u001F (a
    # "unit separator" character) and split it again on read. An array is
    # typed, queryable (`'x' = ANY(objectives)`), and needs no separator.
    # Why not a separate `objectives` table? They are always read with their
    # topic, never on their own, and nothing points at one objective: a
    # child table would cost a join (or a query) for nothing.
    objectives: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # Position across the whole roadmap (0, 1, 2 ...), not within the section.
    sort_order: Mapped[int] = mapped_column(Integer)


class TopicPrerequisite(Base):
    """
    Phase 5: THE LEARNING GRAPH. One row = "learn `prerequisite_id` before
    `topic_id`". Prerequisites may cross roadmaps ("Vector indexing" needs
    the Backend roadmap's "Indexing").

        topic_id         the topic that needs something first
        prerequisite_id  the topic to learn first
        position         its place in the topic's list (display order)

    A DIRECTED ACYCLIC GRAPH (DAG): no topic may (even indirectly) require
    itself. "A needs B, B needs C, C needs A" would lock all three forever.
    The content check refuses cycles (Kahn's algorithm, app/domain/graph.py)
    and the publish checks again in SQL (a recursive CTE,
    app/services/catalog_import.py).

    Why a table and not a list column on topics? Foreign keys: the database
    guarantees every edge points at real topics. And SQL can walk the graph
    (WITH RECURSIVE) when it needs to.
    """

    __tablename__ = "topic_prerequisites"
    __table_args__ = (
        CheckConstraint("topic_id <> prerequisite_id", name="not_self"),
        Index("ix_topic_prerequisites_prerequisite_id", "prerequisite_id"),
    )

    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), primary_key=True)
    prerequisite_id: Mapped[str] = mapped_column(ForeignKey("topics.id"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer)


class Resource(ReleaseTrackedMixin, Base):
    __tablename__ = "resources"
    __table_args__ = (Index("ix_resources_topic_id", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id"))
    title: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(String(500))
    type: Mapped[ResourceType] = mapped_column(Enum(ResourceType, name="resource_type"))
    source: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(Text)
    # Position in the whole catalog (topic order, then file order).
    sort_order: Mapped[int] = mapped_column(Integer)


class Challenge(ReleaseTrackedMixin, Base):
    __tablename__ = "challenges"
    __table_args__ = (Index("ix_challenges_topic_id", "topic_id"),)

    id: Mapped[str] = mapped_column(String(SLUG_LENGTH), primary_key=True)
    # Nullable: "Two Sum" belongs to no single topic.
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id"))
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text)
    difficulty: Mapped[Difficulty] = mapped_column(Enum(Difficulty, name="difficulty"))
    sort_order: Mapped[int] = mapped_column(Integer)


class CatalogRelease(Base):
    """
    One row per PUBLISHED VERSION of the catalog: 1, 2, 3 ...

    Like an app release: the content files are the source code, and an
    import that finds changes ships them as the next numbered release.
    The number is the catalog's VERSION. It is what the API's ETag is built
    from ("catalog-r3"), so a phone can ask "anything newer than r3?" and
    get a tiny 304 when nothing changed (app/core/http_cache.py).
    Phase 4 builds on it: the CMS publishes drafts as releases, and
    GET /catalog/changes?since=3 answers "what changed since r3?".

        number         1, 2, 3 ... (the newest is the live catalog)
        content_hash   SHA-256 of the normalized content: an import of the
                       same content is "no change" and makes no release
        summary        counts, e.g. {"topics": 67, "resources": 24, ...}
    """

    __tablename__ = "catalog_releases"
    __table_args__ = (CheckConstraint("number > 0", name="number_positive"),)

    # NOT an auto-increment: the importer takes max + 1 while holding a lock
    # (app/services/catalog_import.py), so release numbers have no gaps.
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    content_hash: Mapped[str] = mapped_column(String(64))
    summary: Mapped[dict] = mapped_column(JSONB)
    note: Mapped[str | None] = mapped_column(Text)
    # Phase 4: the admin who published it through the CMS; NULL for the
    # command-line import (scripts/import_content.py), an operator action.
    published_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
