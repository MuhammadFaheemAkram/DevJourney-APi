"""Phase 8: GET /admin/stats/activity (editors): learning across all learners, per day."""

from tests.conftest import API, bearer, create_user, login, make_client


async def complete(client, topic_id: str, at: str) -> None:
    response = await client.put(f"{API}/me/progress/topics/{topic_id}", json={"completed": True, "occurredAt": at})
    assert response.status_code == 200, response.text


async def test_learners_cannot_read_it(user_client):
    response = await user_client.get(f"{API}/admin/stats/activity")
    assert response.status_code == 403


async def test_activity_per_day_and_for_the_range(client, editor_client, published):
    await create_user("sara@example.com")
    sara = make_client(bearer(await login(client, "sara@example.com")))
    await create_user("omar@example.com")
    omar = make_client(bearer(await login(client, "omar@example.com")))

    await complete(sara, "android-room", "2026-12-01T09:00:00Z")
    await complete(sara, "android-datastore", "2026-12-02T09:00:00Z")
    await complete(sara, "android-flow", "2026-12-02T10:00:00Z")
    await complete(omar, "android-room", "2026-12-02T11:00:00Z")
    # Uncompleting is an event too, but not learning: counted in events only.
    await omar.put(f"{API}/me/progress/topics/android-room", json={"completed": False, "occurredAt": "2026-12-02T11:05:00Z"})

    response = await editor_client.get(f"{API}/admin/stats/activity", params={"days": 3})
    assert response.status_code == 200
    body = response.json()
    assert (body["start"], body["end"]) == ("2026-12-01", "2026-12-03")
    # 2 learners in the range, although the days add up to 1 + 2 = 3.
    assert body["activeLearners"] == 2
    assert body["events"] == 5
    assert body["days"] == [
        {"date": "2026-12-01", "events": 1, "activeLearners": 1, "topicsCompleted": 1, "challengesCompleted": 0, "reviews": 0},
        {"date": "2026-12-02", "events": 4, "activeLearners": 2, "topicsCompleted": 3, "challengesCompleted": 0, "reviews": 0},
        {"date": "2026-12-03", "events": 0, "activeLearners": 0, "topicsCompleted": 0, "challengesCompleted": 0, "reviews": 0},
    ]
    assert response.headers["cache-control"] == "private, no-store"

    assert (await editor_client.get(f"{API}/admin/stats/activity", params={"days": 91})).status_code == 422
    await sara.aclose()
    await omar.aclose()
