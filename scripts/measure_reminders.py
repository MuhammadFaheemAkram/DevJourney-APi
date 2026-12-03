"""
MEASURE PHASE 7'S BACKGROUND WORK AT SCALE. Numbers for docs/PHASE_7_SUMMARY.md.

    .venv/bin/python -m scripts.measure_reminders            # 100,000 learners
    .venv/bin/python -m scripts.measure_reminders --small    # a quick run

USES THE TEST DATABASE (TEST_DATABASE_URL) and EMPTIES IT, like the test
suite; and Redis database 13 (the tests' one), which it FLUSHES. Never your
dev data. Pushes go to a counting fake, never to FCM.

What it builds:
  - the real catalog (release 1);
  - 100,000 learners across 10 time zones; 40% in Karachi. Half have the
    daily reminder on; everyone has the streak alert and the weekly summary
    (the defaults). In Karachi the daily time is 09:00 for all of them: the
    worst case, 20,000 reminders due in the SAME minute;
  - one "power learner" with 20,000 notes and 3,000 learning events.

What it measures:
  - an idle minute (nothing due): the cron's cost when there's no work;
  - the claim query's plan at the 09:00 spike (EXPLAIN ANALYZE, BUFFERS);
  - the spike itself: claim + advance + queue 20,000 reminders into real Redis (arq);
  - send_reminder per learner (rules + text + push), median / p95, and its SQL count;
  - an export of the power learner, and the deletion of that account.
"""

import argparse
import asyncio
import random
import statistics
import time
import uuid
import tempfile
from datetime import UTC, datetime, time as clock_time, timedelta
from pathlib import Path

import asyncpg
from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import event, update
from sqlalchemy.ext.asyncio import async_sessionmaker

import app.core.clock as clock_module
from app.core.config import PROJECT_ROOT, settings
from app.core.database import create_db_engine
from app.domain.content import load_content
from app.domain.reminders import next_fire_at
from app.jobs.account_jobs import delete_account
from app.jobs.export_jobs import build_export
from app.jobs.reminder_jobs import CLAIM_SQL, schedule_reminders, send_reminder
from app.models import Base, DataExport, ExportStatus, ReminderKind, User
from app.services.catalog_import import import_content

ZONES = [
    ("Asia/Karachi", 0.40),
    ("Europe/Berlin", 0.10),
    ("America/New_York", 0.10),
    ("Asia/Kolkata", 0.08),
    ("Europe/London", 0.07),
    ("America/Los_Angeles", 0.07),
    ("Asia/Tokyo", 0.06),
    ("Australia/Sydney", 0.05),
    ("America/Sao_Paulo", 0.04),
    ("Africa/Lagos", 0.03),
]
START = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)  # Thursday, 17:00 in Karachi
SPIKE = datetime(2026, 12, 4, 4, 0, 1, tzinfo=UTC)  # Friday 09:00:01 in Karachi


class CountingPush:
    def __init__(self):
        self.sent = 0

    async def send(self, messages):
        from app.core.push import PushResult

        self.sent = self.sent + len(messages)
        return [PushResult(token=message.token, ok=True) for message in messages]


def set_clock(instant: datetime) -> None:
    clock_module.utc_now = lambda: instant


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, int(len(ordered) * share) - 1)]


async def main(small: bool) -> None:
    if settings.test_database_url is None or settings.test_database_url == settings.database_url:
        raise SystemExit("Set TEST_DATABASE_URL (a separate database): this script empties it.")
    settings.export_dir = Path(tempfile.mkdtemp(prefix="devjourney-measure-exports-"))
    engine = create_db_engine(settings.test_database_url)
    Session = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    raw_dsn = settings.test_database_url.replace("postgresql+asyncpg", "postgresql")
    rng = random.Random(7)
    learners = 5_000 if small else 100_000
    power_notes = 2_000 if small else 20_000

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    async with Session() as db:
        await import_content(db, load_content(PROJECT_ROOT / "content"), note="measure")

    # ------------------------------------------------------------ the learners
    started = time.perf_counter()
    users, user_settings, schedules, devices = [], [], [], []
    names = [zone for zone, _ in ZONES]
    weights = [share for _, share in ZONES]
    for number in range(learners):
        user_id = uuid.uuid4()
        zone = rng.choices(names, weights=weights)[0]
        daily = rng.random() < 0.5
        at = clock_time(9, 0) if zone == "Asia/Karachi" else clock_time(rng.randrange(6, 23), rng.choice((0, 15, 30, 45)))
        users.append((user_id, f"learner{number}@example.com", "Learner", "x"))
        user_settings.append((user_id, zone, daily, at, True, True))
        devices.append((uuid.uuid4(), user_id, "ANDROID", f"fcm-token-{user_id}", START))
        for kind in ReminderKind:
            if kind == ReminderKind.DAILY and not daily:
                continue
            # As if the cron had run every minute until just before the spike.
            schedules.append((user_id, kind.value, next_fire_at(kind, zone, at, after=SPIKE - timedelta(minutes=1))))
    connection = await asyncpg.connect(raw_dsn)
    await connection.copy_records_to_table("users", records=users, columns=["id", "email", "name", "hashed_password"])
    await connection.copy_records_to_table(
        "user_settings",
        records=user_settings,
        columns=["user_id", "time_zone", "reminder_enabled", "reminder_time", "streak_reminder_enabled", "weekly_digest_enabled"],
    )
    await connection.copy_records_to_table(
        "devices", records=devices, columns=["installation_id", "user_id", "platform", "push_token", "last_seen_at"]
    )
    await connection.copy_records_to_table(
        "reminder_schedules", records=schedules, columns=["user_id", "kind", "next_fire_at"]
    )
    await connection.execute("VACUUM ANALYZE")
    due_at_spike = 0
    for _, _, due in schedules:
        if due <= SPIKE:
            due_at_spike = due_at_spike + 1
    print(f"{learners:,} learners, {len(schedules):,} schedule rows, built in {time.perf_counter() - started:.1f} s")
    print(f"Due at Friday 09:00:01 Karachi (04:00:01 UTC): {due_at_spike:,}")

    # ------------------------------------------------------------ Redis (db 13)
    redis_settings = RedisSettings.from_dsn("redis://localhost:6379/13")
    queue = await create_pool(redis_settings)
    await queue.flushdb()
    ctx = {"sessions": Session, "redis": queue, "push": CountingPush()}

    # An idle minute: nothing due (a minute before the spike).
    set_clock(SPIKE - timedelta(seconds=50))
    durations = []
    for _ in range(20):
        begin = time.perf_counter()
        await schedule_reminders(ctx)
        durations.append((time.perf_counter() - begin) * 1000)
    print(f"Idle minute (nothing due): median {statistics.median(durations):.2f} ms")

    # The claim's plan at the spike.
    plan = await connection.fetch(
        "EXPLAIN (ANALYZE, BUFFERS) " + str(CLAIM_SQL).replace(":now", "$1").replace(":limit", "1000"), SPIKE
    )
    print("Claim plan (LIMIT 1000):")
    for row in plan:
        print("   ", row[0])

    # The spike: everything due at 09:00:01 Karachi.
    set_clock(SPIKE)
    begin = time.perf_counter()
    result = await schedule_reminders(ctx)
    spike_ms = (time.perf_counter() - begin) * 1000
    claimed = int(result.split(" ")[0])
    queued = await queue.zcard("arq:queue")
    print(f"Spike: {result} in {spike_ms:,.0f} ms = {claimed / spike_ms * 1000:,.0f} reminders/s claimed, advanced and queued")
    print(f"  arq queue length afterwards: {queued:,}")

    # One reminder each: the per-learner job, on 300 of the queued ones.
    job_ids = await queue.zrange("arq:queue", 0, 299)
    statement_count = {"value": 0}

    def count_statement(*_):
        statement_count["value"] = statement_count["value"] + 1

    event.listen(engine.sync_engine, "before_cursor_execute", count_statement)
    durations = []
    statements = []
    for job_id in job_ids:
        _, user_id, kind, due = job_id.decode().split(":", 3)
        due_at = datetime.fromtimestamp(int(due), UTC)
        statement_count["value"] = 0
        begin = time.perf_counter()
        await send_reminder(ctx, user_id, kind, due_at.isoformat())
        durations.append((time.perf_counter() - begin) * 1000)
        statements.append(statement_count["value"])
    event.remove(engine.sync_engine, "before_cursor_execute", count_statement)
    print(
        f"send_reminder (300 learners): median {statistics.median(durations):.1f} ms, p95 {percentile(durations, 0.95):.1f} ms, "
        f"{statistics.median(statements):.0f} SQL statements (median), {ctx['push'].sent} pushes"
    )
    workers_needed = claimed * statistics.median(durations) / 1000 / settings.worker_max_jobs
    print(f"  -> {claimed:,} jobs x {statistics.median(durations):.1f} ms / {settings.worker_max_jobs} slots "
          f"= ~{workers_needed:,.0f} s for ONE worker process (if the database keeps up)")
    await queue.flushdb()
    await queue.aclose()

    # ------------------------------------------------------------ export + deletion
    power_id = uuid.uuid4()
    await connection.copy_records_to_table(
        "users", records=[(power_id, "power@example.com", "Power", "x")], columns=["id", "email", "name", "hashed_password"]
    )
    await connection.execute("INSERT INTO user_settings (user_id, time_zone) VALUES ($1, 'Asia/Karachi')", power_id)
    topic_ids = [row[0] for row in await connection.fetch("SELECT id FROM topics ORDER BY id")]
    notes = []
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for number in range(power_notes):
        at = base + timedelta(minutes=number * 20)
        content = " ".join(rng.choice(["kotlin", "flow", "room", "compose", "state", "test"]) for _ in range(90))
        notes.append((uuid.uuid4(), power_id, rng.choice(topic_ids), f"Note {number}: {content[:30]}", content, at, at, at))
    await connection.copy_records_to_table(
        "notes",
        records=notes,
        columns=["id", "user_id", "topic_id", "title", "content", "created_at", "updated_at", "received_at"],
    )
    events = []
    for number in range(3_000):
        at = base + timedelta(hours=number * 2)
        events.append((power_id, "TOPIC_COMPLETED", rng.choice(topic_ids), at, at.date()))
    await connection.copy_records_to_table(
        "learning_events", records=events, columns=["user_id", "kind", "topic_id", "occurred_at", "local_date"]
    )
    await connection.execute("VACUUM ANALYZE notes, learning_events")

    async with Session() as db:
        export = DataExport(user_id=power_id, status=ExportStatus.PENDING, created_at=SPIKE)
        db.add(export)
        await db.commit()
    begin = time.perf_counter()
    result = await build_export({"sessions": Session, "redis": None}, str(export.id))
    export_ms = (time.perf_counter() - begin) * 1000
    size = (settings.export_dir / f"{export.id}.zip").stat().st_size
    raw_bytes = await connection.fetchval("SELECT sum(length(title) + length(content)) FROM notes WHERE user_id = $1", power_id)
    print(f"Export of {power_notes:,} notes + 3,000 events: {export_ms:,.0f} ms, ZIP {size / 1e6:.1f} MB "
          f"(the notes' text alone: {raw_bytes / 1e6:.1f} MB) -> {result}")

    async with Session() as db:
        await db.execute(update(User).where(User.id == power_id).values(deletion_requested_at=SPIKE))
        await db.commit()
    begin = time.perf_counter()
    result = await delete_account({"sessions": Session, "redis": None}, str(power_id))
    print(f"Account deletion: {(time.perf_counter() - begin) * 1000:,.0f} ms ({result})")

    await connection.close()
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--small", action="store_true")
    asyncio.run(main(parser.parse_args().small))
