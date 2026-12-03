"""
Topic progress, the batch, challenge attempts and the learning-event history:
last write wins by the client's time, clock rules, races, all-or-nothing.
(The test clock is frozen at 2026-12-03 12:00:30 UTC.)
"""

import asyncio
from datetime import date

from sqlalchemy import func, select

from app.models import LearningEvent, LearningEventKind, TopicProgress
from tests.conftest import API, warm_up_pool

ROOM = "android-room"
NULL_SAFETY = "android-kotlin-null-safety"


async def set_topic(client, topic_id, completed, occurred_at):
    return await client.put(
        f"{API}/me/progress/topics/{topic_id}", json={"completed": completed, "occurredAt": occurred_at}
    )


async def events(db, kind=None) -> list[LearningEvent]:
    query = select(LearningEvent).order_by(LearningEvent.id)
    if kind is not None:
        query = query.where(LearningEvent.kind == kind)
    return list(await db.scalars(query))


# ---------------------------------------------------------------- one topic


async def test_complete_a_topic(user_client, published, db):
    response = await set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z")
    assert response.status_code == 200, response.text
    assert response.json() == {
        "topicId": ROOM,
        "isCompleted": True,
        "completedAt": "2026-12-03T09:15:00.000Z",
        "changedAt": "2026-12-03T09:15:00.000Z",
    }
    history = await events(db)
    assert len(history) == 1
    assert history[0].kind == LearningEventKind.TOPIC_COMPLETED
    assert history[0].local_date == date(2026, 12, 3)


async def test_the_same_request_twice_is_one_change(user_client, published, db):
    """The outbox retried after a timeout: same state, one history row."""
    first = await set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z")
    again = await set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z")
    assert first.json() == again.json()
    assert len(await events(db)) == 1


async def test_uncomplete_keeps_the_history(user_client, published, db):
    await set_topic(user_client, ROOM, True, "2026-12-01T09:00:00Z")
    response = await set_topic(user_client, ROOM, False, "2026-12-02T09:00:00Z")
    assert response.json()["isCompleted"] is False
    assert response.json()["completedAt"] is None
    # Re-completing on the 3rd: the 1st is NOT lost (the apps overwrote it).
    await set_topic(user_client, ROOM, True, "2026-12-03T09:00:00Z")
    kinds = []
    days = []
    for event in await events(db):
        kinds.append(event.kind)
        days.append(event.local_date.day)
    assert kinds == ["TOPIC_COMPLETED", "TOPIC_UNCOMPLETED", "TOPIC_COMPLETED"]
    assert days == [1, 2, 3]


async def test_completing_again_keeps_the_first_completion_time(user_client, published, db):
    await set_topic(user_client, ROOM, True, "2026-12-01T09:00:00Z")
    response = await set_topic(user_client, ROOM, True, "2026-12-02T09:00:00Z")
    assert response.json()["completedAt"] == "2026-12-01T09:00:00.000Z"
    assert response.json()["changedAt"] == "2026-12-02T09:00:00.000Z"
    assert len(await events(db)) == 1


async def test_an_older_change_arriving_late_loses(user_client, published, db):
    """Phone A completes at 10:00; phone B's uncomplete from 09:00 arrives afterwards."""
    await set_topic(user_client, ROOM, True, "2026-12-03T10:00:00Z")
    late = await set_topic(user_client, ROOM, False, "2026-12-03T09:00:00Z")
    assert late.status_code == 200
    assert late.json()["isCompleted"] is True
    assert late.json()["changedAt"] == "2026-12-03T10:00:00.000Z"  # tells the app another change won
    assert len(await events(db)) == 1


async def test_the_uncompleted_row_is_a_tombstone(user_client, published):
    """Uncompleted at 11:00, then an older 'completed' from 10:30 arrives: it must not resurrect it."""
    await set_topic(user_client, ROOM, False, "2026-12-03T11:00:00Z")
    late = await set_topic(user_client, ROOM, True, "2026-12-03T10:30:00Z")
    assert late.json()["isCompleted"] is False


async def test_local_date_is_the_learners_calendar_day(user_client, published, db):
    """20:30 UTC on Dec 2 is 01:30 on Dec 3 in Karachi (UTC+5)."""
    await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    await set_topic(user_client, ROOM, True, "2026-12-02T20:30:00Z")
    assert (await events(db))[0].local_date == date(2026, 12, 3)


# -------------------------------------------------------------- clock rules


async def test_a_future_time_is_recorded_as_now(user_client, published):
    response = await set_topic(user_client, ROOM, True, "2027-06-01T00:00:00Z")
    assert response.json()["completedAt"] == "2026-12-03T12:00:30.000Z"


async def test_older_than_30_days_is_refused(user_client, published, db):
    ok = await set_topic(user_client, ROOM, True, "2026-11-03T12:00:30Z")  # exactly 30 days: allowed
    assert ok.status_code == 200
    old = await set_topic(user_client, NULL_SAFETY, True, "2026-11-03T12:00:29Z")
    assert old.status_code == 422
    assert old.json()["code"] == "OCCURRED_AT_TOO_OLD"
    assert len(await events(db)) == 1


async def test_a_time_without_a_zone_is_refused(user_client, published):
    response = await set_topic(user_client, ROOM, True, "2026-12-03T09:15:00")
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "occurredAt"


async def test_unknown_topic_and_no_catalog(user_client, published):
    response = await set_topic(user_client, "nope", True, "2026-12-03T09:15:00Z")
    assert response.status_code == 404


async def test_progress_needs_a_published_catalog(user_client):
    response = await set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z")
    assert response.json()["code"] == "CATALOG_NOT_PUBLISHED"


# ---------------------------------------------------------------- the batch


def item(topic_id, completed=True, occurred_at="2026-12-03T09:00:00Z"):
    return {"topicId": topic_id, "completed": completed, "occurredAt": occurred_at}


async def test_mark_section_complete_in_one_request(user_client, published, db):
    topic_ids = ["android-room", "android-datastore", "android-flow"]
    body = {"items": []}
    for topic_id in topic_ids:
        body["items"].append(item(topic_id))
    response = await user_client.post(f"{API}/me/progress/batch", json=body)
    assert response.status_code == 200, response.text
    answered = []
    for result in response.json():
        answered.append(result["topicId"])
        assert result["isCompleted"] is True
    assert answered == topic_ids  # in the order sent
    assert len(await events(db)) == 3


async def test_the_batch_is_all_or_nothing(user_client, published, db):
    for bad_item in (item("nope"), item(NULL_SAFETY, occurred_at="2026-10-01T00:00:00Z")):
        response = await user_client.post(f"{API}/me/progress/batch", json={"items": [item(ROOM), bad_item]})
        assert response.status_code == 422, bad_item
    assert await db.scalar(select(func.count()).select_from(TopicProgress)) == 0
    assert await events(db) == []


async def test_the_batch_refuses_a_topic_twice_and_empty_batches(user_client, published):
    twice = await user_client.post(f"{API}/me/progress/batch", json={"items": [item(ROOM), item(ROOM, False)]})
    assert twice.status_code == 422
    empty = await user_client.post(f"{API}/me/progress/batch", json={"items": []})
    assert empty.status_code == 422


# -------------------------------------------------------------------- races


async def test_the_same_first_completion_twice_at_once(user_client, published, db):
    """Both find no row; INSERT ... ON CONFLICT DO NOTHING lets one create it, the other waits and locks it."""
    await warm_up_pool(4)
    results = await asyncio.gather(
        set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z"),
        set_topic(user_client, ROOM, True, "2026-12-03T09:15:00Z"),
    )
    assert [results[0].status_code, results[1].status_code] == [200, 200]
    assert await db.scalar(select(func.count()).select_from(TopicProgress)) == 1
    assert len(await events(db)) == 1


async def test_two_batches_in_opposite_orders_do_not_deadlock(user_client, published, db):
    """Rows are locked in topic-id order, whatever order the items came in."""
    await warm_up_pool(4)
    topic_ids = ["android-room", "android-datastore", "android-flow", "android-compose-state"]
    forward = []
    for topic_id in topic_ids:
        forward.append(item(topic_id, occurred_at="2026-12-03T09:00:00Z"))
    backward = []
    for topic_id in reversed(topic_ids):
        backward.append(item(topic_id, occurred_at="2026-12-03T09:00:01Z"))
    for _ in range(3):
        results = await asyncio.gather(
            user_client.post(f"{API}/me/progress/batch", json={"items": forward}),
            user_client.post(f"{API}/me/progress/batch", json={"items": backward}),
        )
        assert [results[0].status_code, results[1].status_code] == [200, 200]


# ------------------------------------------------------------------- reads


async def test_my_progress_is_mine_only(user_client, other_client, published):
    await set_topic(user_client, ROOM, True, "2026-12-03T09:00:00Z")
    await set_topic(user_client, NULL_SAFETY, True, "2026-12-02T09:00:00Z")
    await set_topic(user_client, "android-datastore", False, "2026-12-02T10:00:00Z")  # a tombstone, not listed

    mine = (await user_client.get(f"{API}/me/progress")).json()
    topic_ids = []
    for entry in mine["completedTopics"]:
        topic_ids.append(entry["topicId"])
    assert topic_ids == [NULL_SAFETY, ROOM]  # oldest first
    omars = (await other_client.get(f"{API}/me/progress")).json()
    assert omars == {"completedTopics": [], "challengeAttempts": []}


# -------------------------------------------------------------- challenges


async def put_challenge(client, status, occurred_at, notes=None, challenge_id="ch-two-sum"):
    return await client.put(
        f"{API}/me/challenges/{challenge_id}",
        json={"status": status, "solutionNotes": notes, "occurredAt": occurred_at},
    )


async def test_challenge_attempt_lifecycle(user_client, published, db):
    started = await put_challenge(user_client, "IN_PROGRESS", "2026-12-01T09:00:00Z", "dict of seen values")
    assert started.status_code == 200, started.text
    assert started.json()["completedAt"] is None

    done = await put_challenge(user_client, "COMPLETED", "2026-12-02T09:00:00Z", "one pass, O(n)")
    assert done.json()["completedAt"] == "2026-12-02T09:00:00.000Z"
    assert done.json()["solutionNotes"] == "one pass, O(n)"

    # NEW: reopening (Android's status only moved forward).
    reopened = await put_challenge(user_client, "IN_PROGRESS", "2026-12-03T09:00:00Z", "try two pointers")
    assert reopened.json()["completedAt"] is None

    kinds = []
    for event in await events(db):
        kinds.append(event.kind)
    assert kinds == ["CHALLENGE_COMPLETED", "CHALLENGE_REOPENED"]

    attempts = (await user_client.get(f"{API}/me/progress")).json()["challengeAttempts"]
    assert attempts[0]["status"] == "IN_PROGRESS"


async def test_challenge_last_write_wins_and_404(user_client, published):
    await put_challenge(user_client, "COMPLETED", "2026-12-03T10:00:00Z")
    late = await put_challenge(user_client, "NOT_STARTED", "2026-12-03T09:00:00Z")
    assert late.json()["status"] == "COMPLETED"
    unknown = await put_challenge(user_client, "COMPLETED", "2026-12-03T10:00:00Z", challenge_id="ch-nope")
    assert unknown.status_code == 404
