"""
The catalog WITH my state on it (/me/roadmaps), its fixed query count (no
N+1), private caching headers, and the importer's history guard.
"""

from app.domain.content import Content, ContentError
from tests.conftest import API, publish
from tests.test_catalog_import import edited, roadmap_dict


async def complete(client, *topic_ids):
    items = []
    for topic_id in topic_ids:
        items.append({"topicId": topic_id, "completed": True, "occurredAt": "2026-12-03T09:00:00Z"})
    response = await client.post(f"{API}/me/progress/batch", json={"items": items})
    assert response.status_code == 200, response.text


async def test_my_roadmap_cards_show_my_percent(user_client, published):
    await complete(user_client, "android-room", "android-datastore", "be-pg-indexing")
    cards = (await user_client.get(f"{API}/me/roadmaps")).json()
    by_id = {}
    for card in cards:
        by_id[card["id"]] = card
    assert by_id["android"]["completedTopicCount"] == 2
    assert by_id["android"]["completionPercent"] == 10  # 2 of 19 = 10.5%, rounded down
    assert by_id["backend"]["completionPercent"] == 10  # 1 of 10
    assert by_id["ios"]["completionPercent"] == 0
    assert by_id["android"]["estimatedHours"] == 14  # the catalog fields are all there


async def test_percent_is_100_only_when_everything_is_done(user_client, published):
    backend = (await user_client.get(f"{API}/roadmaps/backend")).json()
    topic_ids = []
    for section in backend["sections"]:
        for topic in section["topics"]:
            topic_ids.append(topic["id"])
    await complete(user_client, *topic_ids[:-1])
    assert (await user_client.get(f"{API}/me/roadmaps/backend")).json()["completionPercent"] == 90
    await complete(user_client, topic_ids[-1])
    assert (await user_client.get(f"{API}/me/roadmaps/backend")).json()["completionPercent"] == 100


async def test_my_roadmap_detail_has_my_flags(user_client, other_client, published):
    await complete(user_client, "android-room")
    await user_client.put(f"{API}/me/bookmarks/topics/android-datastore")

    detail = (await user_client.get(f"{API}/me/roadmaps/android")).json()
    persistence = None
    for section in detail["sections"]:
        if section["id"] == "android-persistence":
            persistence = section
    assert persistence["completedTopicCount"] == 1
    room, datastore = persistence["topics"]
    assert room["isCompleted"] is True
    assert room["completedAt"] == "2026-12-03T09:00:00.000Z"
    assert room["isBookmarked"] is False
    assert datastore["isCompleted"] is False
    assert datastore["isBookmarked"] is True
    assert room["objectives"]  # the catalog's topic fields are kept

    omars = (await other_client.get(f"{API}/me/roadmaps/android")).json()
    assert omars["completedTopicCount"] == 0


async def test_unknown_roadmap_is_404(user_client, published):
    assert (await user_client.get(f"{API}/me/roadmaps/cobol")).status_code == 404


async def test_a_fixed_number_of_queries_however_much_progress(user_client, published, query_counter):
    """
    Login check + "newest release?" + ONE query for all my topic state = 3,
    with 1 completed topic or 19. A per-topic lookup would grow with the roadmap.
    """
    await user_client.get(f"{API}/me/roadmaps")  # builds the snapshot once

    await complete(user_client, "android-room")
    query_counter.count = 0
    await user_client.get(f"{API}/me/roadmaps/android")
    with_one = query_counter.count

    android = (await user_client.get(f"{API}/roadmaps/android")).json()
    all_topics = []
    for section in android["sections"]:
        for topic in section["topics"]:
            all_topics.append(topic["id"])
    await complete(user_client, *all_topics)
    for topic_id in all_topics:
        await user_client.put(f"{API}/me/bookmarks/topics/{topic_id}")

    query_counter.count = 0
    response = await user_client.get(f"{API}/me/roadmaps/android")
    assert response.json()["completionPercent"] == 100
    assert query_counter.count == with_one == 3

    query_counter.count = 0
    await user_client.get(f"{API}/me/roadmaps")
    assert query_counter.count == 3


async def test_personal_answers_are_never_cached_by_others(user_client, published):
    for path in ("/me", "/me/progress", "/me/roadmaps", "/me/bookmarks", "/me/notes", "/settings"):
        response = await user_client.get(f"{API}{path}")
        assert response.status_code == 200, path
        assert response.headers["cache-control"] == "private, no-store", path
    catalog = await user_client.get(f"{API}/catalog")
    assert catalog.headers["cache-control"] == "public, max-age=300"


# ------------------------------------------------------ the importer's guard


def without_room() -> Content:
    def remove_room(data):
        roadmap_dict(data, "android")["sections"][3]["topics"].pop(0)

    return edited(remove_room)


async def test_removing_a_topic_with_learner_history_is_refused(user_client, published):
    await complete(user_client, "android-room")
    try:
        await publish(without_room())
        raise AssertionError("the import should have been refused")
    except ContentError as error:
        assert len(error.problems) == 1
        assert "android-room" in error.problems[0]
    # Nothing was published: still release 1, Room still there.
    response = await user_client.get(f"{API}/topics/android-room")
    assert response.status_code == 200
    assert response.headers["x-catalog-release"] == "1"


async def test_removing_a_topic_that_is_only_bookmarked_works(user_client, published):
    await user_client.put(f"{API}/me/bookmarks/topics/android-room")
    result = await publish(without_room())
    assert result.release == 2
    assert (await user_client.get(f"{API}/me/bookmarks")).json()["topics"] == []  # CASCADE


async def test_a_challenge_with_attempts_cannot_be_removed(user_client, published):
    await user_client.put(
        f"{API}/me/challenges/ch-two-sum", json={"status": "IN_PROGRESS", "occurredAt": "2026-12-03T09:00:00Z"}
    )

    def remove_two_sum(data):
        kept = []
        for challenge in data["challenges"]:
            if challenge["id"] != "ch-two-sum":
                kept.append(challenge)
        data["challenges"] = kept

    try:
        await publish(edited(remove_two_sum))
        raise AssertionError("the import should have been refused")
    except ContentError as error:
        assert "ch-two-sum" in error.problems[0]
    still_there = (await user_client.get(f"{API}/challenges", params={"difficulty": "BEGINNER"})).json()
    assert still_there[0]["id"] == "ch-two-sum"
