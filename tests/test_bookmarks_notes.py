"""
Bookmarks (an idempotent set) and notes (client UUIDs, last write wins,
tombstones, keyset pagination).
"""

import uuid

from tests.conftest import API

ROOM = "android-room"


# ----------------------------------------------------------------- bookmarks


async def test_bookmarks_are_an_idempotent_set(user_client, published, frozen_clock):
    for _ in range(2):
        assert (await user_client.put(f"{API}/me/bookmarks/topics/{ROOM}")).status_code == 204
    frozen_clock.set("2026-12-03T12:05:00Z")
    await user_client.put(f"{API}/me/bookmarks/topics/be-pg-indexing")
    await user_client.put(f"{API}/me/bookmarks/resources/res-room-guide")

    body = (await user_client.get(f"{API}/me/bookmarks")).json()
    topic_ids = []
    for bookmark in body["topics"]:
        topic_ids.append(bookmark["topicId"])
    assert topic_ids == ["be-pg-indexing", ROOM]  # newest first, and ROOM only once
    assert body["resources"][0]["resourceId"] == "res-room-guide"

    for _ in range(2):
        assert (await user_client.delete(f"{API}/me/bookmarks/topics/{ROOM}")).status_code == 204
    assert len((await user_client.get(f"{API}/me/bookmarks")).json()["topics"]) == 1


async def test_bookmarking_unknown_items_is_404(user_client, published):
    assert (await user_client.put(f"{API}/me/bookmarks/topics/nope")).status_code == 404
    assert (await user_client.put(f"{API}/me/bookmarks/resources/nope")).status_code == 404


async def test_bookmarks_are_private(user_client, other_client, published):
    await user_client.put(f"{API}/me/bookmarks/topics/{ROOM}")
    assert (await other_client.get(f"{API}/me/bookmarks")).json() == {"topics": [], "resources": []}


# --------------------------------------------------------------------- notes


def note_body(title="Room notes", content="Entities, DAOs, the database.", updated_at="2026-12-03T09:00:00Z", **extra):
    body = {"title": title, "content": content, "updatedAt": updated_at}
    body.update(extra)
    return body


async def test_create_a_note_with_the_apps_uuid(user_client, published):
    note_id = str(uuid.uuid4())
    response = await user_client.put(f"{API}/me/notes/{note_id}", json=note_body(topicId=ROOM))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == note_id
    assert body["topicId"] == ROOM
    assert body["createdAt"] == body["updatedAt"] == "2026-12-03T09:00:00.000Z"
    assert body["deletedAt"] is None
    assert (await user_client.get(f"{API}/me/notes/{note_id}")).json()["title"] == "Room notes"


async def test_a_retried_create_is_still_one_note(user_client, published):
    note_id = str(uuid.uuid4())
    for _ in range(2):
        await user_client.put(f"{API}/me/notes/{note_id}", json=note_body())
    assert len((await user_client.get(f"{API}/me/notes")).json()["items"]) == 1


async def test_last_write_wins_by_updated_at(user_client, published):
    note_id = str(uuid.uuid4())
    await user_client.put(f"{API}/me/notes/{note_id}", json=note_body(content="v2", updated_at="2026-12-03T10:00:00Z"))
    late = await user_client.put(f"{API}/me/notes/{note_id}", json=note_body(content="v1", updated_at="2026-12-03T09:00:00Z"))
    assert late.json()["content"] == "v2"  # the server's newer version: the app stores it
    newer = await user_client.put(f"{API}/me/notes/{note_id}", json=note_body(content="v3", updated_at="2026-12-03T11:00:00Z"))
    assert newer.json()["content"] == "v3"


async def test_delete_leaves_a_tombstone(user_client, published):
    note_id = str(uuid.uuid4())
    url = f"{API}/me/notes/{note_id}"
    await user_client.put(url, json=note_body(updated_at="2026-12-03T09:00:00Z"))
    assert (await user_client.delete(url, params={"occurredAt": "2026-12-03T10:05:00Z"})).status_code == 204
    assert (await user_client.get(url)).status_code == 404
    assert (await user_client.get(f"{API}/me/notes")).json()["items"] == []

    # An OLDER edit arrives late: it must not bring the note back (Android's re-seed bug).
    late = await user_client.put(url, json=note_body(content="old edit", updated_at="2026-12-03T10:00:00Z"))
    assert late.json()["deletedAt"] == "2026-12-03T10:05:00.000Z"  # tells the app: delete your copy
    assert (await user_client.get(url)).status_code == 404

    # An edit made AFTER the delete (on another phone) wins: the note is back.
    newer = await user_client.put(url, json=note_body(content="rewritten", updated_at="2026-12-03T10:10:00Z"))
    assert newer.json()["deletedAt"] is None
    assert (await user_client.get(url)).json()["content"] == "rewritten"


async def test_deleting_is_idempotent_and_never_touches_others(user_client, other_client, published):
    note_id = str(uuid.uuid4())
    await user_client.put(f"{API}/me/notes/{note_id}", json=note_body())
    assert (await other_client.delete(f"{API}/me/notes/{note_id}")).status_code == 204  # quiet, but...
    assert (await user_client.get(f"{API}/me/notes/{note_id}")).status_code == 200  # ...nothing happened
    assert (await other_client.get(f"{API}/me/notes/{note_id}")).status_code == 404
    taken = await other_client.put(f"{API}/me/notes/{note_id}", json=note_body(updated_at="2026-12-03T11:00:00Z"))
    assert taken.status_code == 409
    for _ in range(2):
        assert (await user_client.delete(f"{API}/me/notes/{note_id}")).status_code == 204


async def test_note_validation(user_client, published):
    url = f"{API}/me/notes/{uuid.uuid4()}"
    assert (await user_client.put(url, json=note_body(topicId="nope"))).json()["code"] == "BUSINESS_RULE"
    assert (await user_client.put(url, json=note_body(title="   "))).status_code == 422
    assert (await user_client.put(url, json=note_body(updatedAt=None))).status_code == 422
    assert (await user_client.put(f"{API}/me/notes/not-a-uuid", json=note_body())).status_code == 422


async def test_note_times_are_checked(user_client, published):
    url = f"{API}/me/notes/{uuid.uuid4()}"
    body = note_body(updated_at="2030-01-01T00:00:00Z", createdAt="2031-01-01T00:00:00Z")
    response = await user_client.put(url, json=body)
    assert response.json()["updatedAt"] == "2026-12-03T12:00:30.000Z"  # the future is clamped to now
    assert response.json()["createdAt"] == "2026-12-03T12:00:30.000Z"  # and never after updatedAt
    # No 30-day limit for notes: an old updatedAt just loses (or wins on a new note).
    old = await user_client.put(f"{API}/me/notes/{uuid.uuid4()}", json=note_body(updated_at="2025-01-01T00:00:00Z"))
    assert old.status_code == 200


async def test_notes_page_with_a_cursor_and_no_repeats(user_client, published):
    created = []
    for minute in range(7):
        note_id = str(uuid.uuid4())
        created.append(note_id)
        topic_id = ROOM if minute % 2 == 0 else None
        await user_client.put(
            f"{API}/me/notes/{note_id}",
            json=note_body(title=f"Note {minute}", updated_at=f"2026-12-03T09:0{minute}:00Z", topicId=topic_id),
        )

    seen = []
    cursor = None
    pages = 0
    while True:
        params = {"limit": 3}
        if cursor is not None:
            params["cursor"] = cursor
        page = (await user_client.get(f"{API}/me/notes", params=params)).json()
        pages = pages + 1
        for note in page["items"]:
            seen.append(note["id"])
        cursor = page["nextCursor"]
        if cursor is None:
            break
    assert pages == 3
    assert seen == list(reversed(created))  # newest first, each exactly once

    about_room = (await user_client.get(f"{API}/me/notes", params={"topicId": ROOM})).json()["items"]
    assert len(about_room) == 4
    bad = await user_client.get(f"{API}/me/notes", params={"cursor": "not-ours"})
    assert bad.status_code == 422
