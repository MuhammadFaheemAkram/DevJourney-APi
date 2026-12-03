"""
PERSONAL LEARNING STATE (Phase 2): each row belongs to ONE learner and points
at the catalog by id.

    topic_progress       is topic X completed for me? (current state)
    learning_events      what happened, when (append-only history)
    topic_bookmarks      my saved topics
    resource_bookmarks   my saved links
    notes                my notes (client UUIDs)
    challenge_attempts   my status + solution for a challenge

This is the "personal state" column of the README's catalog table: the
catalog rows stay the same for everyone; these rows say what *I* did with them.

LAST WRITE WINS BY THE CLIENT'S CLOCK
-------------------------------------
Both apps work offline. A change made on a plane reaches the server hours
later, maybe AFTER a newer change made on another phone. So every writable
row remembers WHEN (on the learner's clock) its current value was decided:

    topic_progress.changed_at, challenge_attempts.changed_at, notes.updated_at

and a write only wins if it is NEWER than that (app/services/progress_service.py).
An uncompleted topic keeps its row (completed_at NULL, changed_at = when):
that row is the "tombstone" that stops an older, delayed "completed" from
resurrecting it. Momentum built a full sync engine for this; here every
row is a simple last-write-wins register, which is all these shapes need.

FOREIGN KEYS TO THE CATALOG: CASCADE or RESTRICT?
-------------------------------------------------
What should happen to my data if editors remove a topic from the files?
  - bookmarks: CASCADE. A bookmark of something that no longer exists is
    worth nothing, so it goes with it.
  - progress, events, notes, challenge attempts: RESTRICT. They are the
    learner's history and writing; deleting them silently would be data
    loss. Since Phase 4, a removed topic is RETIRED, never deleted
    (app/services/catalog_import.py): it leaves the catalog, its row stays,
    and the history keeps pointing at it. RESTRICT is the safety net that
    makes the database refuse a delete if code ever tried one.
  - (bookmarks of RETIRED topics are deleted by the publish itself: the
    row they point at still exists, so CASCADE wouldn't fire.)
Users: CASCADE everywhere (account deletion, Phase 7, removes everything).
"""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Computed,
    DDL,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    event,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import ChallengeStatus, LearningEventKind, ReviewResult
from app.models.search import weighted_vector_sql

NOTE_TITLE_LENGTH = 120


def _user_fk():
    return ForeignKey("users.id", ondelete="CASCADE")


class TopicProgress(Base):
    """
    ONE row per (learner, topic) the learner ever touched.

        completed_at   when it was completed (NULL = not completed now)
        changed_at     the client time of the last change that WON (completed
                       or uncompleted); older writes lose against it

    The primary key (user_id, topic_id) is also the index for "all my
    progress": its first column is user_id.
    """

    __tablename__ = "topic_progress"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id", ondelete="RESTRICT"), primary_key=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LearningEvent(Base):
    """
    APPEND-ONLY HISTORY: one row per change of state, never updated, never
    deleted (except with the account).

    WHY, IF topic_progress ALREADY HAS THE STATE?
    Today both apps keep ONE completedAt per topic and overwrite it. Uncomplete
    then re-complete a topic and Tuesday's learning disappears from the streak.
    State answers "what is true now"; history answers "what did I do on
    Tuesday?". Streaks, goal progress and analytics (Phase 3) are computed
    from this table.

        occurred_at   the client's time (checked and clamped, app/domain/client_time.py)
        local_date    the CALENDAR DAY in the learner's time zone at that
                      moment. "Learned on Tuesday" depends on where you were:
                      23:30 in Karachi is still Tuesday there but already
                      Wednesday in Tokyo. Computed once, at write time, so
                      Phase 3's streak query is a simple GROUP BY local_date.
        recorded_at   when the server received it (debugging, auditing)

    BIGINT identity id: this is the table that grows fastest; 2 billion rows
    is reachable, 9 quintillion isn't.

    MONTHLY PARTITIONS (Phase 8)
    ----------------------------
    The table is PARTITIONED BY RANGE (local_date): one real table per month
    (learning_events_y2026m12, ...) behind one name. Code still reads and
    writes `learning_events`; PostgreSQL routes each row to its month and
    skips the months a query can't touch ("partition pruning").

        learning_events                  the parent: no rows of its own
          learning_events_y2026m11       local_date in [2026-11-01, 2026-12-01)
          learning_events_y2026m12       ...
          learning_events_default        anything no month covers (a safety
                                         net: should stay EMPTY)

    Android analogy: one Room @Dao over several @Entity tables, where the
    database itself picks the table.

    What it buys (measured at 50M rows in docs/PHASE_8_SUMMARY.md):
      - queries over a date range read only those months;
      - VACUUM, index builds and backups work month by month, and old
        months stop changing (they're never vacuumed again);
      - a month can later be detached to cheaper storage in one statement.
    What it costs:
      - the PRIMARY KEY must contain the partition key: (id, local_date);
      - a query WITHOUT local_date visits every month's index (the streak
        query, the export, the deletion): measured, still milliseconds;
      - someone must create next month's table before it starts. That's
        the worker's daily `maintain_partitions` job
        (app/services/event_partitions.py), 3 months ahead.

    BRIN INDEX on local_date: events arrive in time order, so the rows of
    one day sit next to each other on disk. A BRIN index stores only "this
    block range holds dates X..Y": a few KB where a B-tree needs hundreds of
    MB, and enough for "what happened across ALL learners in the last 30
    days" (GET /admin/stats/activity). Per-learner reads keep the B-tree
    (user_id, local_date).
    """

    __tablename__ = "learning_events"
    __table_args__ = (
        # A topic event names a topic; a challenge event names a challenge.
        CheckConstraint(
            "(kind IN ('TOPIC_COMPLETED', 'TOPIC_UNCOMPLETED', 'TOPIC_REVIEWED')"
            " AND topic_id IS NOT NULL AND challenge_id IS NULL)"
            " OR (kind IN ('CHALLENGE_COMPLETED', 'CHALLENGE_REOPENED') AND challenge_id IS NOT NULL AND topic_id IS NULL)",
            name="target_matches_kind",
        ),
        Index("ix_learning_events_user_occurred", "user_id", "occurred_at"),
        Index("ix_learning_events_user_local_date", "user_id", "local_date"),
        Index("ix_learning_events_local_date_brin", "local_date", postgresql_using="brin"),
        {"postgresql_partition_by": "RANGE (local_date)"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    kind: Mapped[LearningEventKind] = mapped_column(Enum(LearningEventKind, name="learning_event_kind"))
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id", ondelete="RESTRICT"), index=True)
    challenge_id: Mapped[str | None] = mapped_column(ForeignKey("challenges.id", ondelete="RESTRICT"), index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Part of the primary key: a partitioned table's unique keys must
    # include the partition key (each month checks uniqueness on its own).
    local_date: Mapped[date] = mapped_column(Date, primary_key=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


# Tables built from the models (the tests' create_all) get the DEFAULT
# partition right away, or no insert would have a table to land in. The
# migration creates the monthly ones; the worker keeps adding them.
event.listen(
    LearningEvent.__table__,
    "after_create",
    DDL("CREATE TABLE learning_events_default PARTITION OF learning_events DEFAULT"),
)


class TopicBookmark(Base):
    """
    TWO BOOKMARK TABLES INSTEAD OF ONE "POLYMORPHIC" TABLE
    Android had one table: (targetId, targetType = TOPIC | RESOURCE). Short,
    but the database can't check it: `targetId` can't have a foreign key,
    because it points at a different table depending on `targetType`. A
    bookmark of a deleted topic, or a typo'd id, is stored happily.
    One table per target gives each a REAL foreign key (and CASCADE).
    The cost: one more table, and a UNION if you want "all my bookmarks"
    in one list. Worth it. (docs/PHASE_2_SUMMARY.md compares both.)
    """

    __tablename__ = "topic_bookmarks"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResourceBookmark(Base):
    __tablename__ = "resource_bookmarks"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("resources.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Note(Base):
    """
    A learner's note, optionally about a topic.

    THE ID COMES FROM THE PHONE (a UUID it generates when you create the note,
    as both apps already do). That makes "create" safe to retry: the outbox
    sends PUT /me/notes/{id} again after a timeout, and the same id can only
    ever be one note. With a server-generated id, a retried POST would create
    a duplicate note.

        created_at / updated_at   the CLIENT's times (future ones are clamped
                                  to now); updated_at decides last-write-wins
        deleted_at                soft delete: a tombstone, so an older edit
                                  arriving late can't bring the note back
        received_at               the server's time of the last accepted write
    """

    __tablename__ = "notes"
    __table_args__ = (CheckConstraint("created_at <= updated_at", name="created_before_updated"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk())
    topic_id: Mapped[str | None] = mapped_column(ForeignKey("topics.id", ondelete="RESTRICT"), index=True)
    title: Mapped[str] = mapped_column(String(NOTE_TITLE_LENGTH))
    content: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    # Phase 6: SEARCH. A STORED GENERATED column: PostgreSQL recomputes it
    # on every INSERT/UPDATE of title or content, so it can never be stale
    # (app/models/search.py explains the recipe). The app never writes it.
    # deferred=True: it is only read inside search SQL, never loaded with a note.
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(weighted_vector_sql("title", "A") + " || " + weighted_vector_sql("content", "C"), persisted=True),
        deferred=True,
    )

    __mapper_args__ = {"eager_defaults": True}


# The Notes screen: MY live notes, newest first, a page at a time.
# A PARTIAL index (WHERE deleted_at IS NULL): deleted notes are never listed,
# so they don't take space in it. Columns in the exact ORDER BY order
# (updated_at DESC, id DESC), so PostgreSQL reads the index in order and
# stops after one page: no sort step.
Index(
    "ix_notes_user_live_updated",
    Note.user_id,
    Note.updated_at.desc(),
    Note.id.desc(),
    postgresql_where=Note.deleted_at.is_(None),
)

# Phase 6: SEARCHING MY NOTES. A plain GIN index on the vector; PostgreSQL
# combines it with the (user_id, ...) index above as it sees fit:
#   rare word ("zanzibar")  -> this index: a handful of notes, then keep mine
#   common word ("state")   -> my notes via ix_notes_user_live_updated, then check each
# MEASURED (scripts/measure_search.py, a learner with 20,000 notes among
# 220,000): rare word 0.009 ms, common word 7 ms. A btree_gin index on
# (user_id, search_vector) was 0.06 ms and 3.4 ms: no clear winner, so we
# keep the simpler index (and one extension fewer).
# A TRAP met on the way: GIN adds new rows to an unsorted "pending list"
# (fastupdate) that VACUUM merges later. Right after a bulk load, the index
# that took the inserts looked 19x slower than a freshly built one. Compare
# indexes only after VACUUM (autovacuum does it in production).
# Partial: deleted notes are never searched.
Index(
    "ix_notes_search",
    Note.search_vector,
    postgresql_using="gin",
    postgresql_where=Note.deleted_at.is_(None),
)


class ChallengeAttempt(Base):
    """
    My state for one challenge. Android kept `status` and `solutionNotes` ON
    the challenge row (one user per phone); here the challenge is shared
    content and this row is mine.

        completed_at   set when the status becomes COMPLETED, cleared on reopen
        changed_at     client time of the last change that won
    """

    __tablename__ = "challenge_attempts"

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    challenge_id: Mapped[str] = mapped_column(ForeignKey("challenges.id", ondelete="RESTRICT"), primary_key=True)
    status: Mapped[ChallengeStatus] = mapped_column(Enum(ChallengeStatus, name="challenge_status"))
    solution_notes: Mapped[str | None] = mapped_column(Text)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TopicReview(Base):
    """
    SPACED REVIEW (Phase 5): a completed topic comes back after 1, 3, 7 and
    21 days. Remembering it moves it to the next, longer interval; after the
    21-day review it GRADUATES (no more reviews). Forgetting starts over at 1.

        step              0..3: which interval comes next (REVIEW_INTERVALS_DAYS)
        due_on            the learner's calendar day it is due; NULL = graduated
        reviewed_count    how many reviews so far
        last_reviewed_at  the newest review's time (the client's): a replayed
                          or older review changes nothing (outbox retries)
        last_result       REMEMBERED / FORGOT

    Why these intervals? Forgetting is fast at first and slower later (the
    "forgetting curve"); each successful recall makes the memory last
    longer, so the gaps grow. 1-3-7-21 is a common, simple ladder (Anki and
    Leitner boxes use the same idea with more steps).

    Created when a topic is COMPLETED (due tomorrow), removed when it is
    UNCOMPLETED (there's nothing to review), restarted when it is completed
    again (app/services/progress_service.py).
    """

    __tablename__ = "topic_reviews"
    __table_args__ = (
        CheckConstraint("step BETWEEN 0 AND 3", name="step_range"),
        # "What is due for me today?" reads only rows still in the ladder.
        Index("ix_topic_reviews_user_due", "user_id", "due_on", postgresql_where=text("due_on IS NOT NULL")),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(_user_fk(), primary_key=True)
    topic_id: Mapped[str] = mapped_column(ForeignKey("topics.id", ondelete="RESTRICT"), primary_key=True)
    step: Mapped[int] = mapped_column(SmallInteger)
    due_on: Mapped[date | None] = mapped_column(Date)
    reviewed_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[ReviewResult | None] = mapped_column(Enum(ReviewResult, name="review_result"))
    graduated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
