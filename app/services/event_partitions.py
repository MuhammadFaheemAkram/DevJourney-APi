"""
KEEPING learning_events' MONTHLY PARTITIONS AHEAD OF TIME (Phase 8).

    await ensure_partitions(connection, today)   -> ["learning_events_y2027m01", ...] created

PostgreSQL doesn't create partitions by itself (pg_partman, an extension,
does; we keep it in plain SQL to see what it does). A row whose month has
no table lands in learning_events_default. So the worker runs this every
night (app/jobs/maintenance_jobs.py, and at startup) and it:

  1. takes an advisory lock: two workers never create the same month twice;
  2. creates every month from this one to MONTHS_AHEAD months ahead that
     doesn't exist yet;
  3. empties the DEFAULT partition: a month that got rows there (the worker
     was down for weeks, or a learner far ahead of UTC on the 31st) gets its
     own table, and the rows MOVE into it.

WHY STEP 3 IS NEEDED
A month's table can't be created while DEFAULT holds rows of that month:
PostgreSQL would then have two places for the same date, so it refuses
("updated partition constraint for default partition would be violated").
So, under a lock on DEFAULT (inserts of OTHER months, into OTHER tables,
keep going):

    CREATE TABLE learning_events_y2027m01 (LIKE learning_events)     a plain table
    WITH moved AS (DELETE FROM learning_events_default WHERE <month> RETURNING *)
        INSERT INTO learning_events_y2027m01 SELECT * FROM moved      move the rows (if any)
    ALTER TABLE learning_events ATTACH PARTITION learning_events_y2027m01 ...

ATTACH checks the rows fit the range, copies the parent's indexes and
foreign keys onto the table, and from then on it's a normal month. Every
month is created this way, even an empty one: see _create_month for the
lock it saves.

THE COST: while this transaction holds DEFAULT's lock (milliseconds when
DEFAULT is empty, as it should be), a query that must visit every month
(the streak query) waits for it. Once a night, at 03:17 UTC.

ONE TRANSACTION for everything: a crash in the middle leaves nothing half
done (DDL is transactional in PostgreSQL, unlike MySQL).
"""

import logging
from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

logger = logging.getLogger(__name__)

PARENT = "learning_events"
DEFAULT = "learning_events_default"
MONTHS_AHEAD = 3
# Any constant: pg_advisory_xact_lock() takes a number, and the lock is
# released at COMMIT/ROLLBACK by itself.
ADVISORY_LOCK_ID = 8008_0001


def month_start(day: date) -> date:
    return day.replace(day=1)


def add_months(first_of_month: date, count: int) -> date:
    """add_months(date(2026, 11, 1), 3) -> date(2027, 2, 1)"""
    month_index = first_of_month.year * 12 + (first_of_month.month - 1) + count
    return date(month_index // 12, month_index % 12 + 1, 1)


def partition_name(first_of_month: date) -> str:
    """learning_events_y2026m12: sorts by name in psql's \\dt, like the months do."""
    return f"{PARENT}_y{first_of_month.year}m{first_of_month.month:02d}"


async def _exists(connection: AsyncConnection, name: str) -> bool:
    # to_regclass: NULL instead of an error when the table doesn't exist.
    return await connection.scalar(text("SELECT to_regclass(:name) IS NOT NULL"), {"name": name})


async def _create_month(connection: AsyncConnection, first: date) -> int:
    """Creates one month's partition; returns how many rows it took over from DEFAULT."""
    name = partition_name(first)
    end = add_months(first, 1)
    # Names and dates come from date objects, never from a request: safe to
    # format into DDL (DDL can't take bind parameters).
    bounds = f"FOR VALUES FROM ('{first.isoformat()}') TO ('{end.isoformat()}')"

    # ALWAYS "create a plain table, then ATTACH", never CREATE TABLE ...
    # PARTITION OF: that one locks the PARENT in ACCESS EXCLUSIVE mode (every
    # read and write of learning_events waits), ATTACH only in SHARE UPDATE
    # EXCLUSIVE mode (reads and writes go on).
    # LIKE copies the columns (not the identity: a partition shares the
    # parent's sequence) and the CHECK constraints.
    await connection.execute(text(f"CREATE TABLE {name} (LIKE {PARENT} INCLUDING DEFAULTS INCLUDING CONSTRAINTS)"))
    result = await connection.execute(
        text(
            f"""
            WITH moved AS (
                DELETE FROM {DEFAULT} WHERE local_date >= :start AND local_date < :end RETURNING *
            )
            INSERT INTO {name} SELECT * FROM moved
            """
        ),
        {"start": first, "end": end},
    )
    # ATTACH checks every row fits the range and creates the parent's
    # indexes and foreign keys on the new table (instant when it's empty).
    await connection.execute(text(f"ALTER TABLE {PARENT} ATTACH PARTITION {name} {bounds}"))
    return result.rowcount


async def ensure_partitions(connection: AsyncConnection, today: date, months_ahead: int = MONTHS_AHEAD) -> list[str]:
    """
    Creates the missing months (this one .. months_ahead ahead, plus any month
    with rows stuck in DEFAULT). Runs inside the caller's transaction; the
    caller commits. Idempotent: a second run creates nothing.
    """
    await connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": ADVISORY_LOCK_ID})
    # From here until COMMIT, nobody can insert into DEFAULT: what we count
    # there is what we move. (Inserts into existing months aren't blocked.)
    await connection.execute(text(f"LOCK TABLE {DEFAULT} IN ACCESS EXCLUSIVE MODE"))

    wanted = set()
    first = month_start(today)
    for offset in range(months_ahead + 1):
        wanted.add(add_months(first, offset))
    stuck = await connection.scalars(text(f"SELECT DISTINCT date_trunc('month', local_date::timestamp)::date FROM {DEFAULT}"))
    for month in stuck:
        wanted.add(month)

    created = []
    for month in sorted(wanted):
        name = partition_name(month)
        if await _exists(connection, name):
            continue
        moved = await _create_month(connection, month)
        if moved:
            logger.warning("partition %s created with %d rows moved out of %s", name, moved, DEFAULT)
        created.append(name)
    return created


async def partition_sizes(connection: AsyncConnection) -> list[tuple[str, int, int]]:
    """(name, approximate rows, bytes incl. indexes) per partition, oldest first: for psql-free checks."""
    rows = await connection.execute(
        text(
            """
            SELECT child.relname, child.reltuples::bigint, pg_total_relation_size(child.oid)
            FROM pg_inherits
            JOIN pg_class parent ON parent.oid = pg_inherits.inhparent
            JOIN pg_class child ON child.oid = pg_inherits.inhrelid
            WHERE parent.relname = :parent
            ORDER BY child.relname
            """
        ),
        {"parent": PARENT},
    )
    return [(row[0], max(row[1], 0), row[2]) for row in rows]
