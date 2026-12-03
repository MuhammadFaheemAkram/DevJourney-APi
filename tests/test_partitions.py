"""
Phase 8: learning_events' monthly partitions (app/services/event_partitions.py).

The test tables are built from the models, so they start with the DEFAULT
partition only: every event of the other tests lands there. These tests
create months and check that rows MOVE out of DEFAULT, that nothing is
created twice, and that the app's reads don't notice.
"""

from datetime import date

import pytest
from sqlalchemy import text

from app.jobs.maintenance_jobs import maintain_partitions
from app.services.event_partitions import add_months, ensure_partitions, partition_name
from tests.conftest import API, test_engine


@pytest.fixture(autouse=True)
async def drop_monthly_partitions():
    """After each test: back to DEFAULT only, so every test starts the same."""
    yield
    async with test_engine.begin() as connection:
        names = await connection.scalars(
            text(
                "SELECT child.relname FROM pg_inherits"
                " JOIN pg_class child ON child.oid = pg_inherits.inhrelid"
                " WHERE pg_inherits.inhparent = 'learning_events'::regclass AND child.relname <> 'learning_events_default'"
            )
        )
        for name in list(names):
            await connection.execute(text(f"DROP TABLE {name}"))


async def rows_in(table: str) -> int:
    async with test_engine.connect() as connection:
        return await connection.scalar(text(f"SELECT count(*) FROM {table}"))


async def ensure(today: date) -> list[str]:
    async with test_engine.begin() as connection:
        return await ensure_partitions(connection, today)


async def complete(client, topic_id: str, occurred_at: str) -> None:
    response = await client.put(
        f"{API}/me/progress/topics/{topic_id}", json={"completed": True, "occurredAt": occurred_at}
    )
    assert response.status_code == 200, response.text


def test_month_arithmetic():
    assert add_months(date(2026, 11, 1), 3) == date(2027, 2, 1)
    assert add_months(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert partition_name(date(2027, 1, 1)) == "learning_events_y2027m01"


async def test_months_are_created_and_rows_move_out_of_default(user_client, published, frozen_clock):
    await complete(user_client, "android-datastore", "2026-12-02T09:00:00Z")
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")
    assert await rows_in("learning_events_default") == 2

    created = await ensure(date(2026, 12, 3))
    assert created == [
        "learning_events_y2026m12",
        "learning_events_y2027m01",
        "learning_events_y2027m02",
        "learning_events_y2027m03",
    ]
    assert await rows_in("learning_events_default") == 0
    assert await rows_in("learning_events_y2026m12") == 2

    # The app reads through the parent and doesn't notice: a 2-day streak.
    dashboard = (await user_client.get(f"{API}/me/dashboard")).json()
    assert dashboard["streak"]["currentDays"] == 2

    # New events go straight to their month; DEFAULT stays empty.
    await complete(user_client, "android-hilt", "2026-12-03T10:00:00Z")
    assert await rows_in("learning_events_y2026m12") == 3
    assert await rows_in("learning_events_default") == 0

    assert await ensure(date(2026, 12, 3)) == []  # idempotent


async def test_a_month_the_worker_missed_is_created_from_default(user_client, published):
    """The worker was down: events of an old month sit in DEFAULT until the next run."""
    await complete(user_client, "android-datastore", "2026-12-02T09:00:00Z")
    async with test_engine.begin() as connection:
        # An October event (older than the clock-skew window allows through the API).
        await connection.execute(
            text(
                "INSERT INTO learning_events (user_id, kind, topic_id, occurred_at, local_date)"
                " SELECT user_id, kind, 'android-room', occurred_at - interval '50 days', local_date - 50"
                " FROM learning_events"
            )
        )

    created = await ensure(date(2026, 12, 3))
    assert created[0] == "learning_events_y2026m10"  # not in the 3-months-ahead window, but it had rows
    assert await rows_in("learning_events_y2026m10") == 1
    assert await rows_in("learning_events_y2026m12") == 1
    assert await rows_in("learning_events_default") == 0
    # ATTACH gave the moved month the parent's indexes.
    async with test_engine.connect() as connection:
        indexes = await connection.scalar(
            text("SELECT count(*) FROM pg_indexes WHERE tablename = 'learning_events_y2026m10'")
        )
    assert indexes == 6  # primary key, 4 B-trees, BRIN


async def test_the_worker_job(recorded_jobs, frozen_clock):
    frozen_clock.set("2027-01-31T23:00:00Z")
    assert await maintain_partitions(recorded_jobs.context()) == "4 created"  # January .. April
    assert await maintain_partitions(recorded_jobs.context()) == "0 created"
