"""
MEASURE learning_events: ONE TABLE vs MONTHLY PARTITIONS + BRIN, at 50M rows.
Numbers for docs/PHASE_8_SUMMARY.md.

    .venv/bin/python -m scripts.measure_partitions            # 50M events (~25 min, ~20 GB of disk)
    .venv/bin/python -m scripts.measure_partitions --small    # 2M, a quick run
    .venv/bin/python -m scripts.measure_partitions --keep     # leave the tables for psql afterwards

USES THE TEST DATABASE (TEST_DATABASE_URL), in its own schema `measure`
(dropped and rebuilt; the test suite's tables are untouched). Never your
dev data.

THE DATA: 2 years of history (730 days up to 2026-12-03), 200,000 learners,
some far more active than others (one learner has ~15,000 events, most a
few hundred). Rows go in in TIME ORDER, as they would in production: what
makes a BRIN index possible.

TWO COPIES OF THE SAME ROWS
    measure.events_plain   one table, PRIMARY KEY (id), B-tree (user_id, local_date),
                           and a B-tree on local_date for the all-learners query
    measure.events_part    PARTITIONED BY RANGE (local_date), one table per month,
                           PRIMARY KEY (id, local_date), the same (user_id, local_date)
                           B-tree, and a BRIN on local_date

WHAT IT MEASURES
    - sizes of tables and indexes; index build times
    - the app's queries on both, warm, median of 5 runs:
        streak (one learner, all history)     app/services/activity.py
        one week (one learner, 7 days)        the analytics shape
        export (one learner, ORDER BY id)     app/jobs/export_jobs.py
        all learners, 30 days                 GET /admin/stats/activity
        deletion batch (5,000 rows)           app/jobs/account_jobs.py (rolled back)
      and how many partitions each one opens
    - VACUUM after deleting 10,000 recent rows: the whole table vs one month
"""

import argparse
import asyncio
import statistics
import time
from datetime import date, timedelta

import asyncpg

from app.core.config import settings

END = date(2026, 12, 3)
DAYS = 730
LEARNERS = 200_000

COLUMNS = """
    id           bigint GENERATED ALWAYS AS IDENTITY,
    user_id      uuid        NOT NULL,
    kind         text        NOT NULL,
    topic_id     varchar(60),
    challenge_id varchar(60),
    occurred_at  timestamptz NOT NULL,
    local_date   date        NOT NULL,
    recorded_at  timestamptz NOT NULL
"""

# One day of events: learners chosen with a skew (power 1.5: a few learners
# are very active), kinds in realistic proportions, times spread over the day.
DAY_INSERT = """
INSERT INTO measure.events_plain (user_id, kind, topic_id, challenge_id, occurred_at, local_date, recorded_at)
SELECT learner, kind,
       CASE WHEN kind LIKE 'TOPIC%' THEN 'topic-' || (random() * 66)::int END,
       CASE WHEN kind LIKE 'CHALLENGE%' THEN 'challenge-' || (random() * 12)::int END,
       at, day, at + interval '2 seconds'
FROM (
    SELECT md5(floor($2 * power(random(), 1.5))::int::text)::uuid AS learner,
           CASE WHEN r < 0.70 THEN 'TOPIC_COMPLETED'
                WHEN r < 0.85 THEN 'TOPIC_REVIEWED'
                WHEN r < 0.95 THEN 'CHALLENGE_COMPLETED'
                ELSE 'TOPIC_UNCOMPLETED' END AS kind,
           $1::date + (n * interval '1 day' / $3) AS at,
           $1::date AS day
    FROM (SELECT n, random() AS r FROM generate_series(0, $3 - 1) AS n) AS numbers
) AS rows
"""

STREAK = """
WITH learning_days AS (
    SELECT DISTINCT local_date FROM {table}
    WHERE user_id = $1 AND kind IN ('TOPIC_COMPLETED', 'CHALLENGE_COMPLETED', 'TOPIC_REVIEWED') AND local_date <= $2
), islands AS (
    SELECT local_date, local_date - CAST(ROW_NUMBER() OVER (ORDER BY local_date) AS integer) AS island FROM learning_days
)
SELECT MIN(local_date), MAX(local_date), COUNT(*) FROM islands GROUP BY island ORDER BY MAX(local_date) DESC
"""
WEEK = """
SELECT local_date, kind, count(*) FROM {table}
WHERE user_id = $1 AND local_date >= $2::date - 6 AND local_date <= $2
GROUP BY local_date, kind
"""
EXPORT = "SELECT id, kind, topic_id, challenge_id, occurred_at, local_date FROM {table} WHERE user_id = $1 ORDER BY id"
ALL_LEARNERS = """
SELECT local_date, count(*), count(DISTINCT user_id),
       count(*) FILTER (WHERE kind = 'TOPIC_COMPLETED')
FROM {table}
WHERE local_date BETWEEN $1::date - ($2 - 1) AND $1
GROUP BY GROUPING SETS ((local_date), ())
"""
DELETE_BATCH = {
    "plain": "DELETE FROM measure.events_plain WHERE id IN (SELECT id FROM measure.events_plain WHERE user_id = $1 LIMIT 5000)",
    "partitioned, (id, local_date) IN": "DELETE FROM measure.events_part WHERE (id, local_date) IN "
    "(SELECT id, local_date FROM measure.events_part WHERE user_id = $1 LIMIT 5000)",
    # What app/jobs/account_jobs.py does: user_id on the outer DELETE too.
    "partitioned, + user_id outside": "DELETE FROM measure.events_part WHERE user_id = $1 AND (id, local_date) IN "
    "(SELECT id, local_date FROM measure.events_part WHERE user_id = $1 LIMIT 5000)",
}


def add_months(first: date, count: int) -> date:
    index = first.year * 12 + (first.month - 1) + count
    return date(index // 12, index % 12 + 1, 1)


async def timed(connection, sql: str, *args) -> float:
    begin = time.perf_counter()
    await connection.execute(sql, *args)
    return (time.perf_counter() - begin) * 1000


async def median_ms(connection, sql: str, *args, runs: int = 5) -> float:
    await connection.fetch(sql, *args)  # warm the cache
    durations = []
    for _ in range(runs):
        begin = time.perf_counter()
        await connection.fetch(sql, *args)
        durations.append((time.perf_counter() - begin) * 1000)
    return statistics.median(durations)


async def plan_summary(connection, sql: str, *args) -> str:
    """How many partitions the plan opens, and the buffers it touched."""
    lines = [row[0] for row in await connection.fetch("EXPLAIN (ANALYZE, BUFFERS) " + sql, *args)]
    scans = 0
    for line in lines:
        if "Bitmap Index Scan" in line:
            continue  # the index half of a bitmap scan: its table is counted on the Heap line
        if " on events_part_" in line or " on events_plain" in line:
            scans = scans + 1
    hit_read = ""
    for line in lines:
        if line.strip().startswith("Buffers:"):
            hit_read = line.strip()
            break
    return f"{scans} table scans, {hit_read}"


async def size(connection, relation: str) -> str:
    return await connection.fetchval("SELECT pg_size_pretty(pg_total_relation_size($1::regclass))", relation)


async def main(small: bool, keep: bool) -> None:
    if settings.test_database_url is None or settings.test_database_url == settings.database_url:
        raise SystemExit("Set TEST_DATABASE_URL (a separate database): this script writes to it.")
    per_day = 2_740 if small else 68_500  # x 730 days = 2M / 50M
    connection = await asyncpg.connect(settings.test_database_url.replace("postgresql+asyncpg", "postgresql"))
    await connection.execute("SET maintenance_work_mem = '1GB'")
    await connection.execute("SET work_mem = '64MB'")

    # ------------------------------------------------------------ the data
    await connection.execute("DROP SCHEMA IF EXISTS measure CASCADE")
    await connection.execute("CREATE SCHEMA measure")
    await connection.execute(f"CREATE TABLE measure.events_plain ({COLUMNS})")
    first_day = END - timedelta(days=DAYS - 1)
    begin = time.perf_counter()
    for offset in range(DAYS):
        await connection.execute(DAY_INSERT, first_day + timedelta(days=offset), LEARNERS, per_day)
        if offset % 73 == 72:
            print(f"  loaded {offset + 1} of {DAYS} days ({time.perf_counter() - begin:,.0f} s)", flush=True)
    rows = await connection.fetchval("SELECT count(*) FROM measure.events_plain")
    print(f"{rows:,} events loaded in {time.perf_counter() - begin:,.0f} s")

    # The partitioned copy: one table per month + DEFAULT, same rows, same ids.
    await connection.execute(
        f"CREATE TABLE measure.events_part ({COLUMNS}, PRIMARY KEY (id, local_date)) PARTITION BY RANGE (local_date)"
    )
    month = first_day.replace(day=1)
    months = 0
    while month <= END:
        following = add_months(month, 1)
        await connection.execute(
            f"CREATE TABLE measure.events_part_y{month.year}m{month.month:02d} PARTITION OF measure.events_part "
            f"FOR VALUES FROM ('{month}') TO ('{following}')"
        )
        month = following
        months = months + 1
    await connection.execute("CREATE TABLE measure.events_part_default PARTITION OF measure.events_part DEFAULT")
    begin = time.perf_counter()
    await connection.execute(
        # No ORDER BY: the rows were inserted in id order, a sequential scan reads them back that way.
        "INSERT INTO measure.events_part OVERRIDING SYSTEM VALUE SELECT * FROM measure.events_plain"
    )
    print(f"Partitioned copy ({months} months): {time.perf_counter() - begin:,.0f} s (its PRIMARY KEY built while loading)")

    # ------------------------------------------------------------ indexes
    print("\nIndex builds:")
    builds = [
        ("plain  PRIMARY KEY (id)", "ALTER TABLE measure.events_plain ADD PRIMARY KEY (id)"),
        ("plain  B-tree (user_id, local_date)", "CREATE INDEX plain_user_date ON measure.events_plain (user_id, local_date)"),
        ("plain  B-tree (local_date)", "CREATE INDEX plain_date ON measure.events_plain (local_date)"),
        ("part   B-tree (user_id, local_date)", "CREATE INDEX part_user_date ON measure.events_part (user_id, local_date)"),
        ("part   BRIN (local_date)", "CREATE INDEX part_date_brin ON measure.events_part USING brin (local_date)"),
    ]
    for label, sql in builds:
        print(f"  {label:38} {await timed(connection, sql) / 1000:7.1f} s")
    begin = time.perf_counter()
    await connection.execute("VACUUM ANALYZE measure.events_plain")
    print(f"  first VACUUM ANALYZE, plain             {time.perf_counter() - begin:7.1f} s")
    begin = time.perf_counter()
    await connection.execute("VACUUM ANALYZE measure.events_part")
    print(f"  first VACUUM ANALYZE, partitioned       {time.perf_counter() - begin:7.1f} s")

    print("\nSizes:")
    for label, relation in (
        ("plain table + all its indexes", "measure.events_plain"),
        ("  PRIMARY KEY (id)", "measure.events_plain_pkey"),
        ("  B-tree (user_id, local_date)", "measure.plain_user_date"),
        ("  B-tree (local_date)", "measure.plain_date"),
    ):
        print(f"  {label:38} {await size(connection, relation)}")
    total_part = await connection.fetchval(
        "SELECT pg_size_pretty(sum(pg_total_relation_size(inhrelid))) FROM pg_inherits"
        " WHERE inhparent = 'measure.events_part'::regclass"
    )
    print(f"  {'partitioned, all months + indexes':38} {total_part}")
    for label, parent in (("  PRIMARY KEY (id, local_date)", "measure.events_part_pkey"),
                          ("  B-tree (user_id, local_date)", "measure.part_user_date"),
                          ("  BRIN (local_date)", "measure.part_date_brin")):
        summed = await connection.fetchval(
            "SELECT pg_size_pretty(sum(pg_relation_size(inhrelid))) FROM pg_inherits WHERE inhparent = $1::regclass", parent
        )
        print(f"  {label:38} {summed}")
    one_month = await size(connection, f"measure.events_part_y{END.year}m{END.month - 1:02d}")
    print(f"  {'one month (table + indexes)':38} {one_month}")

    # ------------------------------------------------------------ queries
    learners = []
    for label, number in (("power learner", 0), ("regular learner", 20_000), ("occasional learner", 150_000)):
        learner = await connection.fetchval("SELECT md5($1::text)::uuid", str(number))
        count = await connection.fetchval("SELECT count(*) FROM measure.events_part WHERE user_id = $1", learner)
        learners.append((label, learner, count))

    print("\nQueries (warm, median of 5):            plain        partitioned")
    for label, learner, count in learners:
        print(f"  {label} ({count:,} events)")
        for name, template, args in (
            ("streak (all history)", STREAK, (learner, END)),
            ("one week", WEEK, (learner, END)),
            ("export (ORDER BY id)", EXPORT, (learner,)),
        ):
            plain = await median_ms(connection, template.format(table="measure.events_plain"), *args)
            part = await median_ms(connection, template.format(table="measure.events_part"), *args)
            print(f"    {name:34} {plain:8.2f} ms  {part:8.2f} ms")

    # 30 days spans most of two months: pruning already narrows it to them, so
    # BRIN has little to skip. 7 days is a quarter of ONE month: BRIN's case.
    sql_plain = ALL_LEARNERS.format(table="measure.events_plain")
    sql_part = ALL_LEARNERS.format(table="measure.events_part")
    for days in (30, 7):
        print(f"  all learners, last {days} days (GET /admin/stats/activity?days={days})")
        print(f"    plain, B-tree on local_date (331 MB) {await median_ms(connection, sql_plain, END, days, runs=3):9.0f} ms")
        await connection.execute("SET enable_indexscan = off; SET enable_bitmapscan = off")
        print(f"    plain, no index (full scan)         {await median_ms(connection, sql_plain, END, days, runs=3):9.0f} ms")
        print(f"    partitioned, pruning only           {await median_ms(connection, sql_part, END, days, runs=3):9.0f} ms")
        await connection.execute("RESET enable_indexscan; RESET enable_bitmapscan")
        print(f"    partitioned, pruning + BRIN         {await median_ms(connection, sql_part, END, days, runs=3):9.0f} ms")
        print("    plan, partitioned:", await plan_summary(connection, sql_part, END, days))

    label, learner, count = learners[0]
    print(f"  streak plan, partitioned ({label}):", await plan_summary(connection, STREAK.format(table="measure.events_part"), learner, END))

    print(f"  deletion, one batch of 5,000 ({label}, rolled back)")
    for name, sql in DELETE_BATCH.items():
        transaction = connection.transaction()
        await transaction.start()
        duration = await timed(connection, sql, learner)
        await transaction.rollback()
        print(f"    {name:34} {duration:8.1f} ms")

    # ------------------------------------------------------------ vacuum after deletes
    # 10,000 deletions in the last month (accounts deleted, say). VACUUM must
    # then clean EVERY index of the table: all 50M rows' worth for the plain
    # table, one month's worth for the partition.
    print("\nVACUUM after deleting 10,000 rows of the last month:")
    last_month = END.replace(day=1)
    for table, target in (("measure.events_plain", "measure.events_plain"),
                          ("measure.events_part", f"measure.events_part_y{last_month.year}m{last_month.month:02d}")):
        await connection.execute(
            f"DELETE FROM {table} WHERE (id, local_date) IN "
            f"(SELECT id, local_date FROM {table} WHERE local_date >= $1 ORDER BY id LIMIT 10000)",
            last_month,
        )
        begin = time.perf_counter()
        await connection.execute(f"VACUUM {target}")
        print(f"  VACUUM {target:44} {(time.perf_counter() - begin) * 1000:8.0f} ms")

    if not keep:
        await connection.execute("DROP SCHEMA measure CASCADE")
        print("\n(schema `measure` dropped; --keep to leave it)")
    await connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--small", action="store_true", help="2M events instead of 50M")
    parser.add_argument("--keep", action="store_true", help="keep the measure schema afterwards")
    arguments = parser.parse_args()
    asyncio.run(main(arguments.small, arguments.keep))
