"""
Streaks (gaps and islands, today's grace, the learner's calendar), the
dashboard's rules, and analytics ranges.
(The clock is frozen at Thursday 2026-12-03 12:00:30 UTC.)
"""

import uuid

from tests.conftest import API


async def complete(client, topic_id, at, completed=True):
    response = await client.put(f"{API}/me/progress/topics/{topic_id}", json={"completed": completed, "occurredAt": at})
    assert response.status_code == 200, response.text


async def streak(client) -> dict:
    return (await client.get(f"{API}/me/dashboard")).json()["streak"]


# ------------------------------------------------------------------- streaks


async def test_no_history_no_streak(user_client, published):
    assert await streak(user_client) == {
        "currentDays": 0,
        "longestDays": 0,
        "learnedToday": False,
        "atRisk": False,
        "lastLearningDate": None,
    }


async def test_todays_grace_keeps_yesterdays_streak_alive(user_client, published):
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    await complete(user_client, "android-datastore", "2026-12-02T09:00:00Z")
    result = await streak(user_client)
    assert result["currentDays"] == 2
    assert result["learnedToday"] is False
    assert result["atRisk"] is True  # learn something today or lose it

    await complete(user_client, "android-flow", "2026-12-03T09:00:00Z")
    result = await streak(user_client)
    assert result["currentDays"] == 3
    assert result["atRisk"] is False


async def test_a_gap_breaks_the_streak_but_the_longest_is_kept(user_client, published):
    for day, topic_id in ((20, "android-kotlin-null-safety"), (21, "android-kotlin-classes"), (22, "android-kotlin-collections"), (23, "android-compose-basics")):
        await complete(user_client, topic_id, f"2026-11-{day}T09:00:00Z")
    await complete(user_client, "android-room", "2026-12-02T09:00:00Z")  # gap: Nov 24 .. Dec 1
    await complete(user_client, "android-datastore", "2026-12-03T09:00:00Z")
    result = await streak(user_client)
    assert result["currentDays"] == 2
    assert result["longestDays"] == 4


async def test_a_streak_two_days_old_is_over(user_client, published):
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    result = await streak(user_client)
    assert result["currentDays"] == 0
    assert result["longestDays"] == 1
    assert result["lastLearningDate"] == "2026-12-01"


async def test_uncompleting_does_not_erase_the_day(user_client, published):
    """The apps' bug: un-complete + re-complete moved Room's only date and broke the streak."""
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    await complete(user_client, "android-room", "2026-12-02T09:00:00Z", completed=False)
    await complete(user_client, "android-room", "2026-12-02T10:00:00Z")
    await complete(user_client, "android-datastore", "2026-12-03T09:00:00Z")
    assert (await streak(user_client))["currentDays"] == 3


async def test_challenges_count_as_learning_days(user_client, published):
    await user_client.put(
        f"{API}/me/challenges/ch-two-sum", json={"status": "COMPLETED", "occurredAt": "2026-12-03T09:00:00Z"}
    )
    assert (await streak(user_client))["learnedToday"] is True


async def test_streak_days_are_the_learners_days(user_client, published, frozen_clock):
    """22:30 UTC on Dec 2 and 21:00 UTC on Dec 3 are Dec 3 and Dec 4 in Karachi (UTC+5)."""
    await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    frozen_clock.set("2026-12-03T21:30:00Z")  # 02:30 on Dec 4 in Karachi
    await complete(user_client, "android-room", "2026-12-02T22:30:00Z")
    await complete(user_client, "android-datastore", "2026-12-03T21:00:00Z")
    result = await streak(user_client)
    assert result["currentDays"] == 2
    assert result["lastLearningDate"] == "2026-12-04"
    assert (await user_client.get(f"{API}/me/dashboard")).json()["today"] == "2026-12-04"


# ----------------------------------------------------------------- dashboard


async def test_a_new_learners_dashboard(user_client, published):
    body = (await user_client.get(f"{API}/me/dashboard")).json()
    assert body["completedTopicCount"] == 0
    assert body["totalTopicCount"] == 67
    assert body["activeRoadmap"]["id"] == "android"  # rule 3: the first unfinished roadmap
    assert body["recommendedTopic"]["id"] == "android-kotlin-null-safety"
    challenge_ids = []
    for challenge in body["openChallenges"]:
        challenge_ids.append(challenge["id"])
    assert challenge_ids == ["ch-two-sum", "ch-reverse-string", "ch-fizzbuzz"]
    assert body["recentNotes"] == []
    assert body["goals"] == {"completedCount": 0, "totalCount": 0}


async def test_the_selected_roadmap_is_active(user_client, published):
    await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "ios"})
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")
    body = (await user_client.get(f"{API}/me/dashboard")).json()
    assert body["activeRoadmap"]["id"] == "ios"
    assert body["recommendedTopic"]["id"] == "ios-swift-optionals"


async def test_without_a_selection_the_furthest_along_roadmap_is_active(user_client, published):
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")  # 1 of 19
    await complete(user_client, "be-python-syntax", "2026-12-03T09:00:00Z")  # 2 of 10
    await complete(user_client, "be-python-venv", "2026-12-03T09:01:00Z")
    body = (await user_client.get(f"{API}/me/dashboard")).json()
    assert body["activeRoadmap"]["id"] == "backend"
    assert body["activeRoadmap"]["completionPercent"] == 20
    assert body["recommendedTopic"]["id"] == "be-fastapi-routing"  # the first one not done, across sections
    assert body["topicsCompletedToday"] == 3


async def test_a_finished_selected_roadmap_steps_aside(user_client, published):
    await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "backend"})
    backend = (await user_client.get(f"{API}/roadmaps/backend")).json()
    items = []
    for section in backend["sections"]:
        for topic in section["topics"]:
            items.append({"topicId": topic["id"], "completed": True, "occurredAt": "2026-12-03T09:00:00Z"})
    await user_client.post(f"{API}/me/progress/batch", json={"items": items})
    await complete(user_client, "ai-prompt-basics", "2026-12-03T09:00:00Z")
    body = (await user_client.get(f"{API}/me/dashboard")).json()
    assert body["activeRoadmap"]["id"] == "ai"


async def test_dashboard_lists_recent_notes_and_started_challenges_first(user_client, published):
    for minute in range(4):
        await user_client.put(
            f"{API}/me/notes/{uuid.uuid4()}",
            json={"title": f"Note {minute}", "content": "", "updatedAt": f"2026-12-03T09:0{minute}:00Z"},
        )
    await user_client.put(
        f"{API}/me/challenges/ch-lru-cache", json={"status": "IN_PROGRESS", "occurredAt": "2026-12-03T09:00:00Z"}
    )
    await user_client.put(
        f"{API}/me/challenges/ch-two-sum", json={"status": "COMPLETED", "occurredAt": "2026-12-03T09:00:00Z"}
    )
    body = (await user_client.get(f"{API}/me/dashboard")).json()
    titles = []
    for note in body["recentNotes"]:
        titles.append(note["title"])
    assert titles == ["Note 3", "Note 2", "Note 1"]
    challenge_ids = []
    for challenge in body["openChallenges"]:
        challenge_ids.append(challenge["id"])
    assert challenge_ids == ["ch-lru-cache", "ch-reverse-string", "ch-fizzbuzz"]  # Two Sum is done


async def test_the_dashboard_has_no_per_item_queries(user_client, published, query_counter):
    await user_client.get(f"{API}/me/dashboard")  # builds the snapshot
    query_counter.count = 0
    await user_client.get(f"{API}/me/dashboard")
    empty = query_counter.count

    items = []
    for topic_id in ("android-room", "android-datastore", "android-flow", "be-pg-indexing"):
        items.append({"topicId": topic_id, "completed": True, "occurredAt": "2026-12-02T09:00:00Z"})
    await user_client.post(f"{API}/me/progress/batch", json={"items": items})
    for mode in ("TOPICS", "MANUAL", "MINUTES"):
        await user_client.put(
            f"{API}/me/goals/{uuid.uuid4()}",
            json={"title": "G", "period": "WEEKLY", "mode": mode, "targetCount": 3, "updatedAt": "2026-12-01T09:00:00Z"},
        )
    query_counter.count = 0
    await user_client.get(f"{API}/me/dashboard")
    # Goals add their own queries (manual counts, completions) once there ARE goals: +2 at most.
    assert query_counter.count <= empty + 2
    assert query_counter.count <= 12


# ----------------------------------------------------------------- analytics


async def test_last_7_days_has_every_day(user_client, published):
    await complete(user_client, "android-room", "2026-11-28T09:00:00Z")
    await complete(user_client, "android-datastore", "2026-12-03T09:00:00Z")
    await complete(user_client, "android-flow", "2026-12-03T10:00:00Z")
    body = (await user_client.get(f"{API}/me/analytics", params={"range": "LAST_7_DAYS"})).json()
    assert body["startDate"] == "2026-11-27"
    assert body["lastDate"] == "2026-12-03"
    counts = []
    for day in body["days"]:
        counts.append(day["topicsCompleted"])
    assert counts == [0, 1, 0, 0, 0, 0, 2]  # zeros included, oldest first
    assert body["days"][-1]["minutes"] == 25 + 45  # DataStore + Flow
    assert body["totals"]["learningDays"] == 2


async def test_calendar_week_and_month(user_client, published):
    week = (await user_client.get(f"{API}/me/analytics", params={"range": "WEEK"})).json()
    assert (week["startDate"], week["lastDate"], len(week["days"])) == ("2026-11-30", "2026-12-06", 7)
    month = (await user_client.get(f"{API}/me/analytics", params={"range": "MONTH"})).json()
    assert (month["startDate"], month["lastDate"], len(month["days"])) == ("2026-12-01", "2026-12-31", 31)
    rolling = (await user_client.get(f"{API}/me/analytics", params={"range": "LAST_30_DAYS"})).json()
    assert len(rolling["days"]) == 30
    assert (await user_client.get(f"{API}/me/analytics", params={"range": "YEAR"})).status_code == 422


async def test_totals_count_each_topic_once(user_client, published):
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    await complete(user_client, "android-room", "2026-12-02T09:00:00Z", completed=False)
    await complete(user_client, "android-room", "2026-12-02T10:00:00Z")
    body = (await user_client.get(f"{API}/me/analytics", params={"range": "WEEK"})).json()
    assert body["totals"] == {
        "topicsCompleted": 1,
        "challengesCompleted": 0,
        "minutes": 50,
        "learningDays": 2,
        "topicsReviewed": 0,
    }
    assert body["completedTopicCount"] == 1
    assert body["completionPercent"] == 1  # 1 of 67, rounded down
