"""
The CMS (Phase 4): roles, draft editing with If-Match, reviews with four
eyes, publishing, retirement, the audit log, and catalog deltas.

Cast: Sara (learner), Ed (editor), Ada and Ali (admins).
"""

import asyncio

from sqlalchemy import select

from app.models import ContentReview, ReviewStatus, Topic
from app.services.catalog_import import take_publish_lock
from app.services.draft_service import draft_matches_published, reset_draft
from tests.conftest import API, TestSessionLocal, real_content, warm_up_pool

ROOM = f"{API}/admin/draft/topic/android-room"


async def load(client, url: str) -> tuple[dict, str]:
    response = await client.get(url)
    assert response.status_code == 200, response.text
    return response.json(), response.headers["etag"]


async def save(client, url: str, body: dict, etag: str):
    return await client.put(url, json=body, headers={"If-Match": etag})


async def retitle_room(client, title: str = "Room, step by step"):
    room, etag = await load(client, ROOM)
    room["data"]["title"] = title
    response = await save(client, ROOM, {"parentId": room["parentId"], "data": room["data"]}, etag)
    assert response.status_code == 200, response.text
    return response


async def submit(client, note: str = "Clearer Room title") -> dict:
    response = await client.post(f"{API}/admin/reviews", json={"note": note})
    assert response.status_code == 201, response.text
    return response.json()


async def approve_and_publish(admin, review_id: str) -> dict:
    response = await admin.post(f"{API}/admin/reviews/{review_id}/approve", json={"comment": "LGTM"})
    assert response.status_code == 200, response.text
    response = await admin.post(f"{API}/admin/releases", json={"reviewId": review_id})
    assert response.status_code == 201, response.text
    return response.json()


# --------------------------------------------------------------------- roles


async def test_learners_cannot_open_the_cms(user_client, published):
    response = await user_client.get(f"{API}/admin/draft")
    assert response.status_code == 403
    assert (await user_client.get(f"{API}/me")).json()["role"] == "LEARNER"


async def test_editors_edit_but_only_admins_decide(editor_client, published):
    assert (await editor_client.get(f"{API}/admin/draft")).status_code == 200
    assert (await editor_client.get(f"{API}/admin/users")).status_code == 403
    assert (await editor_client.get(f"{API}/admin/audit")).status_code == 403
    response = await editor_client.post(f"{API}/admin/releases", json={"reviewId": "00000000-0000-0000-0000-000000000000"})
    assert response.status_code == 403


async def test_an_admin_gives_roles_but_not_to_themselves(admin_client, user_client, published):
    me = (await admin_client.get(f"{API}/me")).json()
    assert (await admin_client.put(f"{API}/admin/users/{me['id']}/role", json={"role": "LEARNER"})).status_code == 403

    sara = (await admin_client.get(f"{API}/admin/users", params={"email": "sara@example.com"})).json()[0]
    response = await admin_client.put(f"{API}/admin/users/{sara['id']}/role", json={"role": "EDITOR"})
    assert response.json()["role"] == "EDITOR"
    assert (await user_client.get(f"{API}/admin/draft")).status_code == 200  # the next request sees it

    audit = (await admin_client.get(f"{API}/admin/audit", params={"action": "ROLE_CHANGED"})).json()["items"]
    assert audit[0]["before"] == {"role": "LEARNER"}
    assert audit[0]["after"] == {"role": "EDITOR"}
    assert audit[0]["actorId"] == me["id"]


# ------------------------------------------------------------------- the draft


async def test_the_draft_starts_as_the_published_catalog(editor_client, published):
    overview = (await editor_client.get(f"{API}/admin/draft")).json()
    assert overview["revision"] == 0
    assert overview["basedOnRelease"] == 1
    assert overview["hasChanges"] is False
    assert overview["problems"] == []
    topics = (await editor_client.get(f"{API}/admin/draft/topic")).json()
    assert len(topics) == 67
    room, etag = await load(editor_client, ROOM)
    assert etag == '"v1"'
    assert room["parentId"] == "android-persistence"
    assert room["data"]["estimatedMinutes"] == 50


async def test_if_match_stops_lost_updates(editor_client, admin_client, published):
    room, etag = await load(editor_client, ROOM)

    room["data"]["title"] = "Room (Ed)"
    first = await save(editor_client, ROOM, {"parentId": room["parentId"], "data": room["data"]}, etag)
    assert first.status_code == 200
    assert first.headers["etag"] == '"v2"'

    room["data"]["title"] = "Room (Ada, from the old copy)"
    second = await save(admin_client, ROOM, {"parentId": room["parentId"], "data": room["data"]}, etag)
    assert second.status_code == 412
    assert second.json()["code"] == "PRECONDITION_FAILED"

    blind = await admin_client.put(ROOM, json={"parentId": room["parentId"], "data": room["data"]})
    assert blind.status_code == 428
    assert (await load(editor_client, ROOM))[0]["data"]["title"] == "Room (Ed)"


async def test_two_saves_at_the_same_moment_one_wins(editor_client, admin_client, published):
    """The catalog lock serializes them: the second one sees v2 and gets 412."""
    await warm_up_pool(2)
    room, etag = await load(editor_client, ROOM)

    async def change(client, title):
        data = dict(room["data"])
        data["title"] = title
        return await save(client, ROOM, {"parentId": room["parentId"], "data": data}, etag)

    results = await asyncio.gather(change(editor_client, "Room A"), change(admin_client, "Room B"))
    statuses = sorted([results[0].status_code, results[1].status_code])
    assert statuses == [200, 412]


async def test_saving_the_same_thing_twice_is_not_a_new_version(editor_client, published):
    room, etag = await load(editor_client, ROOM)
    response = await save(editor_client, ROOM, {"parentId": room["parentId"], "data": room["data"]}, etag)
    assert response.headers["etag"] == '"v1"'
    assert (await editor_client.get(f"{API}/admin/draft")).json()["revision"] == 0


async def test_create_with_if_none_match_and_the_content_rules(editor_client, published):
    url = f"{API}/admin/draft/topic/android-paging"
    topic = {
        "parentId": "android-persistence",
        "data": {
            "title": "Paging 3",
            "difficulty": "ADVANCED",
            "estimatedMinutes": 45,
            "description": "Load long lists page by page from Room and the network.",
            "objectives": ["Use PagingSource", "Combine Room and network with RemoteMediator"],
        },
    }
    created = await editor_client.put(url, json=topic, headers={"If-None-Match": "*"})
    assert created.status_code == 201, created.text
    assert created.json()["position"] == 2  # no position sent: last in its section (after Room, DataStore)
    again = await editor_client.put(url, json=topic, headers={"If-None-Match": "*"})
    assert again.status_code == 412

    bad = dict(topic)
    bad["data"] = {**topic["data"], "estimatedMinutes": 2, "colour": "red"}
    response = await editor_client.put(f"{API}/admin/draft/topic/android-x", json=bad, headers={"If-None-Match": "*"})
    assert response.status_code == 422
    assert response.json()["code"] == "CONTENT_INVALID"
    fields = set()
    for error in response.json()["errors"]:
        fields.add(error["field"])
    assert fields == {"data.estimatedMinutes", "data.colour"}

    bad_id = await editor_client.put(f"{API}/admin/draft/topic/Not_A_Slug", json=topic, headers={"If-None-Match": "*"})
    assert bad_id.json()["errors"][0]["field"] == "id"

    orphan = {**topic, "parentId": "no-such-section"}
    response = await editor_client.put(f"{API}/admin/draft/topic/android-y", json=orphan, headers={"If-None-Match": "*"})
    assert response.status_code == 422
    assert response.json()["code"] == "BUSINESS_RULE"


async def test_only_leaves_can_be_deleted(editor_client, published):
    _room, etag = await load(editor_client, ROOM)
    response = await editor_client.delete(ROOM, headers={"If-Match": etag})
    assert response.status_code == 409
    assert response.json()["code"] == "HAS_CHILDREN"
    assert "resource res-room-guide" in response.json()["detail"]

    guide_url = f"{API}/admin/draft/resource/res-room-guide"
    _guide, guide_etag = await load(editor_client, guide_url)
    assert (await editor_client.delete(guide_url)).status_code == 428
    assert (await editor_client.delete(guide_url, headers={"If-Match": guide_etag})).status_code == 204
    assert (await editor_client.delete(ROOM, headers={"If-Match": etag})).status_code == 204
    assert (await editor_client.get(f"{API}/admin/draft")).json()["revision"] == 2


async def test_the_whole_draft_is_checked(editor_client, published):
    section = {"parentId": "android", "data": {"title": "Coming soon"}}
    response = await editor_client.put(
        f"{API}/admin/draft/section/android-soon", json=section, headers={"If-None-Match": "*"}
    )
    assert response.status_code == 201
    overview = (await editor_client.get(f"{API}/admin/draft")).json()
    assert overview["problems"] == ["section 'android-soon' has no topics"]
    assert overview["summary"] is None

    response = await editor_client.post(f"{API}/admin/reviews", json={})
    assert response.status_code == 422
    assert response.json()["code"] == "DRAFT_INVALID"
    assert response.json()["errors"][0]["message"] == "section 'android-soon' has no topics"


async def test_an_unchanged_draft_has_nothing_to_review(editor_client, published):
    response = await editor_client.post(f"{API}/admin/reviews", json={})
    assert response.status_code == 422
    assert response.json()["code"] == "NOTHING_TO_REVIEW"


# --------------------------------------------------------- review and publish


async def test_edit_review_publish(editor_client, admin_client, user_client, published):
    await retitle_room(editor_client)
    review = await submit(editor_client)
    assert review["status"] == "SUBMITTED"
    assert review["summary"]["topic"] == {"added": 0, "changed": 1, "removed": 0}

    detail = (await admin_client.get(f"{API}/admin/reviews/{review['id']}")).json()
    assert detail["isCurrent"] is True
    change = detail["diff"]["kinds"]["topic"]["changed"][0]
    assert change == {"id": "android-room", "changes": {"title": {"before": "Room Database", "after": "Room, step by step"}}}

    published_now = await approve_and_publish(admin_client, review["id"])
    assert published_now["release"] == 2
    assert published_now["changedRows"]["topics"] == 1

    topic = await user_client.get(f"{API}/topics/android-room")
    assert topic.json()["title"] == "Room, step by step"
    assert topic.headers["x-catalog-release"] == "2"
    reviews = (await editor_client.get(f"{API}/admin/reviews", params={"status": "PUBLISHED"})).json()
    assert reviews[0]["release"] == 2
    overview = (await editor_client.get(f"{API}/admin/draft")).json()
    assert (overview["hasChanges"], overview["basedOnRelease"]) == (False, 2)


async def test_four_eyes(admin_client, second_admin_client, published):
    await retitle_room(admin_client)
    review = await submit(admin_client)
    own = await admin_client.post(f"{API}/admin/reviews/{review['id']}/approve", json={})
    assert own.status_code == 403
    other = await second_admin_client.post(f"{API}/admin/reviews/{review['id']}/approve", json={})
    assert other.json()["status"] == "APPROVED"
    # The submitter may PUBLISH once someone else approved.
    response = await admin_client.post(f"{API}/admin/releases", json={"reviewId": review["id"]})
    assert response.status_code == 201


async def test_an_edit_after_submit_makes_the_review_stale(editor_client, admin_client, published):
    await retitle_room(editor_client)
    review = await submit(editor_client)
    await retitle_room(editor_client, "Room, edited after the submit")
    response = await admin_client.post(f"{API}/admin/reviews/{review['id']}/approve", json={})
    assert response.status_code == 409
    assert response.json()["code"] == "REVIEW_STALE"


async def test_an_edit_after_approval_blocks_the_publish(editor_client, admin_client, published):
    await retitle_room(editor_client)
    review = await submit(editor_client)
    await admin_client.post(f"{API}/admin/reviews/{review['id']}/approve", json={})
    await retitle_room(editor_client, "Room, sneaked in after approval")
    response = await admin_client.post(f"{API}/admin/releases", json={"reviewId": review["id"]})
    assert response.status_code == 409
    assert response.json()["code"] == "REVIEW_STALE"


async def test_a_new_submit_supersedes_the_open_one(editor_client, admin_client, published):
    await retitle_room(editor_client)
    first = await submit(editor_client)
    await retitle_room(editor_client, "Room v2")
    await submit(editor_client)
    old = (await admin_client.get(f"{API}/admin/reviews/{first['id']}")).json()
    assert old["status"] == "SUPERSEDED"
    publish_old = await admin_client.post(f"{API}/admin/releases", json={"reviewId": first["id"]})
    assert publish_old.json()["code"] == "REVIEW_STATE"


async def test_reject_needs_a_comment(editor_client, admin_client, published):
    await retitle_room(editor_client)
    review = await submit(editor_client)
    assert (await admin_client.post(f"{API}/admin/reviews/{review['id']}/reject", json={})).status_code == 422
    response = await admin_client.post(f"{API}/admin/reviews/{review['id']}/reject", json={"comment": "Keep it short"})
    assert response.json()["status"] == "REJECTED"
    assert response.json()["reviewComment"] == "Keep it short"


async def test_deleting_in_the_cms_retires_and_keeps_history(editor_client, admin_client, user_client, published):
    await user_client.put(
        f"{API}/me/progress/topics/android-room", json={"completed": True, "occurredAt": "2026-12-03T09:00:00Z"}
    )
    guide_url = f"{API}/admin/draft/resource/res-room-guide"
    _guide, guide_etag = await load(editor_client, guide_url)
    await editor_client.delete(guide_url, headers={"If-Match": guide_etag})
    _room, etag = await load(editor_client, ROOM)
    await editor_client.delete(ROOM, headers={"If-Match": etag})
    result = await approve_and_publish(admin_client, (await submit(editor_client, "Drop Room"))["id"])
    assert result["retired"]["topics"] == 1

    assert (await user_client.get(f"{API}/topics/android-room")).status_code == 404
    week = (await user_client.get(f"{API}/me/analytics", params={"range": "WEEK"})).json()
    assert week["totals"]["topicsCompleted"] == 1  # history kept

    changes = (await user_client.get(f"{API}/catalog/changes", params={"since": 1})).json()
    assert changes["removals"]["topics"] == ["android-room"]
    assert changes["removals"]["resources"] == ["res-room-guide"]


async def test_moving_a_topic_is_one_change(editor_client, admin_client, user_client, published):
    room, etag = await load(editor_client, ROOM)
    response = await save(editor_client, ROOM, {"parentId": "android-architecture", "data": room["data"]}, etag)
    assert response.status_code == 200
    review = await submit(editor_client, "Room belongs with architecture")
    detail = (await admin_client.get(f"{API}/admin/reviews/{review['id']}")).json()
    changed = {}
    for entry in detail["diff"]["kinds"]["topic"]["changed"]:
        changed[entry["id"]] = entry["changes"]
    # ONE change for Room (a new parent, last in its new section) ...
    assert changed["android-room"]["parent"] == {"before": "android-persistence", "after": "android-architecture"}
    assert changed["android-room"]["position"] == {"before": 0, "after": 3}
    # ... and DataStore moves up to first place in Persistence: the order changed too.
    assert changed["android-datastore"] == {"position": {"before": 1, "after": 0}}
    assert detail["diff"]["summary"]["topic"] == {"added": 0, "changed": 2, "removed": 0}
    await approve_and_publish(admin_client, review["id"])
    topic = (await user_client.get(f"{API}/topics/android-room")).json()
    assert topic["sectionId"] == "android-architecture"


# ----------------------------------------------------------------- audit log


async def test_the_audit_log_answers_who_changed_what(editor_client, admin_client, published):
    await retitle_room(editor_client)
    await retitle_room(editor_client, "Room again")
    page = (
        await admin_client.get(
            f"{API}/admin/audit", params={"entityKind": "topic", "entityId": "android-room", "limit": 1}
        )
    ).json()
    newest = page["items"][0]
    assert newest["action"] == "DRAFT_UPDATED"
    assert newest["before"]["data"]["title"] == "Room, step by step"
    assert newest["after"]["data"]["title"] == "Room again"
    assert newest["requestId"]  # links the entry to the server's logs

    older = (
        await admin_client.get(
            f"{API}/admin/audit",
            params={"entityKind": "topic", "entityId": "android-room", "before": page["nextBefore"]},
        )
    ).json()
    assert len(older["items"]) == 1
    assert older["items"][0]["before"]["data"]["title"] == "Room Database"
    assert older["nextBefore"] is None


# --------------------------------------------- the files vs the draft (CLI)


async def test_the_files_wait_for_unpublished_draft_edits(editor_client, published):
    async with TestSessionLocal() as session:
        await take_publish_lock(session)
        assert await draft_matches_published(session) is True  # no draft yet
        await session.rollback()

    await retitle_room(editor_client)
    review = await submit(editor_client)
    async with TestSessionLocal() as session:
        assert await draft_matches_published(session) is False  # scripts/import_content.py refuses

        await take_publish_lock(session)
        await reset_draft(session, real_content(), 1)  # what --discard-draft does after publishing
        await session.commit()

    overview = (await editor_client.get(f"{API}/admin/draft")).json()
    assert overview["hasChanges"] is False
    assert overview["revision"] == 2  # up, never back to 0: no old review can match again
    async with TestSessionLocal() as session:
        status = await session.scalar(select(ContentReview.status).where(ContentReview.id == review["id"]))
        assert status == ReviewStatus.SUPERSEDED


# ----------------------------------------------------------- catalog deltas


async def test_catalog_changes_for_an_up_to_date_app(client, published):
    response = await client.get(f"{API}/catalog/changes", params={"since": 1})
    body = response.json()
    assert (body["fromRelease"], body["release"]) == (1, 1)
    assert body["upserts"]["topics"] == []
    etag = response.headers["etag"]
    assert etag == '"catalog-changes-1-r1-f1"'
    again = await client.get(f"{API}/catalog/changes", params={"since": 1}, headers={"If-None-Match": etag})
    assert again.status_code == 304


async def test_since_zero_is_everything_and_the_future_is_refused(client, published):
    everything = (await client.get(f"{API}/catalog/changes", params={"since": 0})).json()
    assert len(everything["upserts"]["topics"]) == 67
    assert everything["upserts"]["topics"][0]["sectionId"]
    future = await client.get(f"{API}/catalog/changes", params={"since": 9})
    assert future.status_code == 409
    assert future.json()["code"] == "CATALOG_RESYNC"
    assert (await client.get(f"{API}/catalog/changes", params={"since": -1})).status_code == 422


async def test_a_one_topic_edit_is_a_tiny_delta(editor_client, admin_client, client, published, db):
    """
    THE MEASUREMENT: after a one-topic edit, how big is the delta compared
    with downloading the whole catalog again?
    """
    full_before = await client.get(f"{API}/catalog")
    await retitle_room(editor_client)
    await approve_and_publish(admin_client, (await submit(editor_client))["id"])

    full = await client.get(f"{API}/catalog")
    delta = await client.get(f"{API}/catalog/changes", params={"since": 1})
    body = delta.json()
    assert len(body["upserts"]["topics"]) == 1
    assert body["upserts"]["topics"][0]["title"] == "Room, step by step"
    for kind in ("roadmaps", "sections", "resources", "challenges"):
        assert body["upserts"][kind] == []
    full_bytes = len(full.content)
    delta_bytes = len(delta.content)
    print(f"\nfull catalog: {full_bytes} bytes (before: {len(full_before.content)}), delta: {delta_bytes} bytes "
          f"= {100 * delta_bytes / full_bytes:.1f}%")
    assert delta_bytes * 20 < full_bytes  # under 5%
    stamped = list(await db.scalars(select(Topic.id).where(Topic.changed_in_release == 2)))
    assert stamped == ["android-room"]
