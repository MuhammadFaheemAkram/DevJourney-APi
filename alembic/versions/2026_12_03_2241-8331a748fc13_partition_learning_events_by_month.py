"""partition learning_events by month

Phase 8: learning_events becomes a table PARTITIONED BY RANGE (local_date),
one partition per month, plus a DEFAULT partition and a BRIN index on
local_date. See app/models/learning.py (why) and
app/services/event_partitions.py (how the worker keeps adding months).

AN EXISTING TABLE CAN'T BE TURNED INTO A PARTITIONED ONE IN PLACE. So:

    1. rename the old table out of the way (and the names that must be
       unique in the whole schema: its primary key index, its sequence)
    2. create the new, partitioned learning_events
    3. create its months, from the oldest event to 3 months ahead + DEFAULT
    4. copy the rows, KEEPING their ids (OVERRIDING SYSTEM VALUE), and move
       the id sequence past the highest one
    5. build the indexes (after the copy: one sorted build per index is
       much faster than updating them row by row)
    6. drop the old table

All in ONE transaction (Alembic's default on PostgreSQL): the app sees the
old table or the new one, never half of each.

ON A BIG PRODUCTION TABLE you would NOT do this in one transaction: the
copy of 50M rows holds a lock that stops every write for minutes. There you
create the partitioned table next to the old one, write to both
(a trigger), copy in batches, then switch names in a short transaction.
At DevJourney's size today, the simple way is the right one.

Revision ID: 8331a748fc13
Revises: d17b25181f7f
Create Date: 2026-12-03 22:41:21.583125

"""
from datetime import date
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '8331a748fc13'
down_revision: Union[str, Sequence[str], None] = 'd17b25181f7f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = "id, user_id, kind, topic_id, challenge_id, occurred_at, local_date, recorded_at"
MONTHS_AHEAD = 3


def _columns() -> list[sa.Column]:
    kind = postgresql.ENUM(
        "TOPIC_COMPLETED", "TOPIC_UNCOMPLETED", "TOPIC_REVIEWED", "CHALLENGE_COMPLETED", "CHALLENGE_REOPENED",
        name="learning_event_kind",
        create_type=False,  # the type already exists (Phase 2)
    )
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", kind, nullable=False),
        sa.Column("topic_id", sa.String(length=60), nullable=True),
        sa.Column("challenge_id", sa.String(length=60), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("local_date", sa.Date(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def _constraints(primary_key: list[str]) -> list:
    return [
        sa.CheckConstraint(
            "(kind IN ('TOPIC_COMPLETED', 'TOPIC_UNCOMPLETED', 'TOPIC_REVIEWED')"
            " AND topic_id IS NOT NULL AND challenge_id IS NULL)"
            " OR (kind IN ('CHALLENGE_COMPLETED', 'CHALLENGE_REOPENED') AND challenge_id IS NOT NULL AND topic_id IS NULL)",
            name=op.f("ck_learning_events_target_matches_kind"),
        ),
        sa.ForeignKeyConstraint(["challenge_id"], ["challenges.id"], name=op.f("fk_learning_events_challenge_id_challenges"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["topic_id"], ["topics.id"], name=op.f("fk_learning_events_topic_id_topics"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_learning_events_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(*primary_key, name=op.f("pk_learning_events")),
    ]


def _move_old_table_aside() -> None:
    """Step 1: the old table becomes learning_events_old, with no schema-wide names left."""
    op.rename_table("learning_events", "learning_events_old")
    op.execute("ALTER TABLE learning_events_old RENAME CONSTRAINT pk_learning_events TO pk_learning_events_old")
    op.execute("ALTER SEQUENCE learning_events_id_seq RENAME TO learning_events_old_id_seq")
    for index in ("ix_learning_events_user_occurred", "ix_learning_events_user_local_date",
                  "ix_learning_events_topic_id", "ix_learning_events_challenge_id", "ix_learning_events_local_date_brin"):
        op.execute(f"DROP INDEX IF EXISTS {index}")


def _copy_rows_and_sequence() -> None:
    """Step 4: same ids as before, and the next id continues after the highest one."""
    op.execute(f"INSERT INTO learning_events ({COLUMNS}) OVERRIDING SYSTEM VALUE SELECT {COLUMNS} FROM learning_events_old")
    op.execute(
        "SELECT setval(pg_get_serial_sequence('learning_events', 'id'), max(id)) FROM learning_events HAVING max(id) IS NOT NULL"
    )


def _create_indexes(with_brin: bool) -> None:
    op.create_index(op.f("ix_learning_events_challenge_id"), "learning_events", ["challenge_id"])
    op.create_index(op.f("ix_learning_events_topic_id"), "learning_events", ["topic_id"])
    op.create_index("ix_learning_events_user_local_date", "learning_events", ["user_id", "local_date"])
    op.create_index("ix_learning_events_user_occurred", "learning_events", ["user_id", "occurred_at"])
    if with_brin:
        op.create_index("ix_learning_events_local_date_brin", "learning_events", ["local_date"], postgresql_using="brin")


def _add_months(first: date, count: int) -> date:
    index = first.year * 12 + (first.month - 1) + count
    return date(index // 12, index % 12 + 1, 1)


def upgrade() -> None:
    _move_old_table_aside()

    # Step 2.
    op.create_table(
        "learning_events",
        *_columns(),
        *_constraints(["id", "local_date"]),
        postgresql_partition_by="RANGE (local_date)",
    )

    # Step 3: every month that has events, up to 3 months ahead of today
    # (the DATABASE's today: the migration may run on another machine).
    bind = op.get_bind()
    oldest, today = bind.execute(sa.text("SELECT min(local_date), current_date FROM learning_events_old")).one()
    month = (oldest or today).replace(day=1)
    last = _add_months(today.replace(day=1), MONTHS_AHEAD)
    while month <= last:
        following = _add_months(month, 1)
        # Fine here (unlike in the worker): nobody uses the new table yet.
        op.execute(
            f"CREATE TABLE learning_events_y{month.year}m{month.month:02d} PARTITION OF learning_events "
            f"FOR VALUES FROM ('{month.isoformat()}') TO ('{following.isoformat()}')"
        )
        month = following
    op.execute("CREATE TABLE learning_events_default PARTITION OF learning_events DEFAULT")

    _copy_rows_and_sequence()
    _create_indexes(with_brin=True)
    op.drop_table("learning_events_old")
    # Fresh statistics for the planner on every partition.
    op.execute("ANALYZE learning_events")


def downgrade() -> None:
    """Back to ONE plain table (the partitions go with the partitioned one)."""
    _move_old_table_aside()
    op.create_table("learning_events", *_columns(), *_constraints(["id"]))
    _copy_rows_and_sequence()
    _create_indexes(with_brin=False)
    op.drop_table("learning_events_old")  # DROP of a partitioned table drops its partitions
