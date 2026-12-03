"""
The learning graph (Phase 5): prerequisites in the catalog and the CMS,
the path, locked / ready / done, GET /me/next and spaced reviews.

The real content's AI roadmap is the example throughout:

    Prompting:  ai-prompt-basics -> ai-prompt-fewshot -> ai-prompt-evals
    RAG:        ai-rag-chunking (needs basics), ai-rag-pipeline (needs chunking AND ai-vector-search)
    Vectors:    ai-vector-search (needs be-python-syntax, BACKEND roadmap), ai-vector-indexing
    ...         ai-langchain (needs the pipeline), ai-agents-tools (needs fewshot), ...

RAG Pipelines comes before Vector Search in the file, but needs it: the
path moves it after. (The clock is frozen at Thursday 2026-12-03 12:00:30 UTC.)
"""

import pytest
from sqlalchemy import text

from app.domain.content import Content, ContentError
from app.services.catalog_import import sql_cycle
from app.services.draft_service import draft_matches_published
from tests.conftest import API, publish, real_content
from tests.test_cms import approve_and_publish, load, save, submit

AI_PATH = [
    "ai-prompt-basics",
    "ai-prompt-fewshot",
    "ai-prompt-evals",
    "ai-rag-chunking",
    "ai-vector-search",  # moved up: RAG Pipelines needs it
    "ai-rag-pipeline",
    "ai-vector-indexing",
    "ai-langchain",
    "ai-agents-tools",
    "ai-mcp",
    "ai-agents-memory",
]


async def complete(client, topic_id: str, at: str = "2026-12-03T09:00:00Z", completed: bool = True):
    response = await client.put(f"{API}/me/progress/topics/{topic_id}", json={"completed": completed, "occurredAt": at})
    assert response.status_code == 200, response.text


async def review(client, topic_id: str, at: str, result: str = "REMEMBERED"):
    return await client.post(f"{API}/me/reviews/{topic_id}", json={"result": result, "occurredAt": at})


async def path_states(client, roadmap_id: str = "ai") -> dict[str, dict]:
    response = await client.get(f"{API}/me/roadmaps/{roadmap_id}/path")
    assert response.status_code == 200, response.text
    states = {}
    for topic in response.json()["topics"]:
        states[topic["id"]] = topic
    return states


def edited_content(change) -> Content:
    """A copy of the real content with `change(topics_by_id)` applied (the files stay untouched)."""
    data = real_content().model_dump()
    topics = {}
    for roadmap in data["roadmaps"]:
        for section in roadmap["sections"]:
            for topic in section["topics"]:
                topics[topic["id"]] = topic
    change(topics)
    return Content.model_validate(data)


# ------------------------------------------------------------------ catalog


async def test_topic_detail_shows_prerequisites_unlocks_and_path_neighbours(client, published):
    topic = (await client.get(f"{API}/topics/ai-rag-pipeline")).json()
    assert topic["prerequisites"] == [
        {"id": "ai-rag-chunking", "title": "Chunking & Embeddings", "roadmapId": "ai"},
        {"id": "ai-vector-search", "title": "Similarity Search", "roadmapId": "ai"},
    ]
    assert [ref["id"] for ref in topic["unlocks"]] == ["ai-langchain"]
    # previous / next follow the PATH, not the file:
    assert (topic["previousTopicId"], topic["nextTopicId"]) == ("ai-vector-search", "ai-vector-indexing")

    search = (await client.get(f"{API}/topics/ai-vector-search")).json()
    assert search["prerequisites"] == [{"id": "be-python-syntax", "title": search["prerequisites"][0]["title"], "roadmapId": "backend"}]

    catalog = (await client.get(f"{API}/catalog")).json()
    ai = next(roadmap for roadmap in catalog["roadmaps"] if roadmap["id"] == "ai")
    pipeline = ai["sections"][1]["topics"][1]
    assert pipeline["id"] == "ai-rag-pipeline"
    assert pipeline["prerequisiteIds"] == ["ai-rag-chunking", "ai-vector-search"]


async def test_the_database_finds_a_cycle_the_app_never_wrote(published, db):
    """The recursive CTE is the safety net under the Python check (Kahn)."""
    assert await sql_cycle(db) is None
    # collections needs classes, which needs null-safety; now null-safety needs collections:
    await db.execute(
        text(
            "INSERT INTO topic_prerequisites (topic_id, prerequisite_id, position) "
            "VALUES ('android-kotlin-null-safety', 'android-kotlin-collections', 0)"
        )
    )
    found = await sql_cycle(db)
    assert found is not None and "android-kotlin-null-safety" in found
    await db.rollback()


async def test_a_new_prerequisite_is_a_one_topic_delta(client, published):
    def add_evals(topics):
        topics["ai-mcp"]["prerequisites"].append("ai-prompt-evals")

    result = await publish(edited_content(add_evals))
    assert result.release == 2
    delta = (await client.get(f"{API}/catalog/changes", params={"since": 1})).json()
    assert [topic["id"] for topic in delta["upserts"]["topics"]] == ["ai-mcp"]  # only the topic whose list changed
    assert delta["upserts"]["topics"][0]["prerequisiteIds"] == ["ai-agents-tools", "ai-prompt-evals"]
    evals = (await client.get(f"{API}/topics/ai-prompt-evals")).json()
    assert "ai-mcp" in [ref["id"] for ref in evals["unlocks"]]  # the app derives this from the delta


async def test_publishing_a_cycle_is_refused_and_nothing_changes(client, published):
    def close_a_loop(topics):
        topics["ai-prompt-basics"]["prerequisites"] = ["ai-prompt-evals"]

    with pytest.raises(ContentError) as caught:
        await publish(edited_content(close_a_loop))
    assert "cycle" in "\n".join(caught.value.problems)
    response = await client.get(f"{API}/topics/ai-prompt-basics")
    assert response.headers["x-catalog-release"] == "1"
    assert response.json()["prerequisites"] == []


# ---------------------------------------------------------------------- CMS


async def test_a_release_hashed_in_an_older_format_is_not_a_dirty_draft(editor_client, published, db):
    """
    The live-check bug: release 3 was hashed before topics HAD prerequisites,
    so its stored hash never matched again and the CLI refused to publish.
    The check now hashes the live catalog, both sides in today's format.
    """
    assert (await editor_client.get(f"{API}/admin/draft")).json()["hasChanges"] is False
    await db.execute(text("UPDATE catalog_releases SET content_hash = 'hashed-by-phase-4'"))
    await db.commit()
    assert await draft_matches_published(db) is True


async def test_the_cms_refuses_a_cycle_and_an_unknown_prerequisite(editor_client, published):
    url = f"{API}/admin/draft/topic/ai-prompt-basics"
    basics, etag = await load(editor_client, url)
    basics["data"]["prerequisites"] = ["ai-prompt-evals"]
    response = await save(editor_client, url, {"parentId": basics["parentId"], "data": basics["data"]}, etag)
    assert response.status_code == 422
    assert response.json()["code"] == "PREREQUISITE_CYCLE"
    assert "ai-prompt-basics -> ai-prompt-evals -> ai-prompt-fewshot -> ai-prompt-basics" in response.json()["detail"]

    basics["data"]["prerequisites"] = ["ai-no-such-topic"]
    response = await save(editor_client, url, {"parentId": basics["parentId"], "data": basics["data"]}, etag)
    assert response.status_code == 422
    assert response.json()["code"] == "BUSINESS_RULE"

    basics["data"]["prerequisites"] = ["ai-prompt-basics"]
    response = await save(editor_client, url, {"parentId": basics["parentId"], "data": basics["data"]}, etag)
    assert response.json()["code"] == "CONTENT_INVALID"  # its own prerequisite: the content rules catch it first
    assert (await editor_client.get(f"{API}/admin/draft")).json()["hasChanges"] is False  # nothing was saved


async def test_a_topic_others_need_cannot_be_deleted(editor_client, published):
    url = f"{API}/admin/draft/topic/ai-agents-tools"
    _tools, etag = await load(editor_client, url)
    response = await editor_client.delete(url, headers={"If-Match": etag})
    assert response.status_code == 409
    assert response.json()["code"] == "HAS_DEPENDENTS"
    assert "ai-agents-memory" in response.json()["detail"] and "ai-mcp" in response.json()["detail"]


async def test_a_prerequisite_edit_is_reviewed_and_published(editor_client, admin_client, user_client, published):
    url = f"{API}/admin/draft/topic/ai-mcp"
    mcp, etag = await load(editor_client, url)
    mcp["data"]["prerequisites"] = ["ai-agents-tools", "ai-prompt-evals"]
    assert (await save(editor_client, url, {"parentId": mcp["parentId"], "data": mcp["data"]}, etag)).status_code == 200

    review_ = await submit(editor_client, "MCP needs evals")
    detail = (await admin_client.get(f"{API}/admin/reviews/{review_['id']}")).json()
    change = detail["diff"]["kinds"]["topic"]["changed"][0]
    assert change == {
        "id": "ai-mcp",
        "changes": {"prerequisites": {"before": ["ai-agents-tools"], "after": ["ai-agents-tools", "ai-prompt-evals"]}},
    }
    await approve_and_publish(admin_client, review_["id"])
    topic = (await user_client.get(f"{API}/topics/ai-mcp")).json()
    assert [ref["id"] for ref in topic["prerequisites"]] == ["ai-agents-tools", "ai-prompt-evals"]


# -------------------------------------------------------- path and states


async def test_the_path_puts_every_topic_after_its_prerequisites(user_client, published):
    response = await user_client.get(f"{API}/me/roadmaps/ai/path")
    body = response.json()
    assert [topic["id"] for topic in body["topics"]] == AI_PATH
    assert [topic["position"] for topic in body["topics"]] == list(range(1, len(AI_PATH) + 1))
    assert (body["doneCount"], body["readyCount"], body["lockedCount"]) == (0, 1, 10)

    states = await path_states(user_client)
    assert states["ai-prompt-basics"]["state"] == "READY"
    assert states["ai-vector-search"]["state"] == "LOCKED"
    assert states["ai-vector-search"]["lockedBy"] == [
        {"id": "be-python-syntax", "title": states["ai-vector-search"]["lockedBy"][0]["title"], "roadmapId": "backend"}
    ]
    assert (await user_client.get(f"{API}/me/roadmaps/nope/path")).status_code == 404


async def test_completing_prerequisites_unlocks_topics_in_any_roadmap(user_client, published):
    await complete(user_client, "be-python-syntax")  # a BACKEND topic ...
    states = await path_states(user_client)
    assert states["ai-vector-search"]["state"] == "READY"  # ... unlocks an AI one
    # READY is not DONE: the pipeline still waits for both of its prerequisites.
    assert [ref["id"] for ref in states["ai-rag-pipeline"]["lockedBy"]] == ["ai-rag-chunking", "ai-vector-search"]

    roadmap = (await user_client.get(f"{API}/me/roadmaps/ai")).json()
    topics = {}
    for section in roadmap["sections"]:
        for topic in section["topics"]:
            topics[topic["id"]] = topic
    assert (topics["ai-vector-search"]["state"], topics["ai-vector-search"]["lockedBy"]) == ("READY", [])
    await complete(user_client, "ai-vector-search")
    roadmap = (await user_client.get(f"{API}/me/roadmaps/ai")).json()
    for section in roadmap["sections"]:
        for topic in section["topics"]:
            topics[topic["id"]] = topic
    assert (topics["ai-rag-pipeline"]["state"], topics["ai-rag-pipeline"]["lockedBy"]) == ("LOCKED", ["ai-rag-chunking"])
    assert topics["ai-rag-pipeline"]["prerequisiteIds"] == ["ai-rag-chunking", "ai-vector-search"]


async def test_locks_are_advice_a_locked_topic_can_still_be_completed(user_client, published):
    await complete(user_client, "ai-langchain")  # LOCKED (needs the pipeline): accepted anyway
    states = await path_states(user_client)
    assert states["ai-langchain"]["state"] == "DONE"
    assert states["ai-langchain"]["lockedBy"] == []


# ---------------------------------------------------------------- /me/next


async def test_next_for_a_new_learner(user_client, published):
    body = (await user_client.get(f"{API}/me/next", params={"limit": 20})).json()
    first = body["items"][0]
    assert first["topic"]["id"] == "android-kotlin-null-safety"  # no roadmap chosen yet: the first one
    assert first["reasons"] == ["ACTIVE_ROADMAP", "NEXT_IN_PATH", "UNLOCKS_TOPICS"]
    assert (first["score"], first["unlocksCount"]) == (70, 1)
    assert body["items"][1]["topic"]["id"] == "android-dist-signing"  # also READY in Android, not first in path
    assert body["reviewsDue"] == 0

    scores = [item["score"] for item in body["items"]]
    assert scores == sorted(scores, reverse=True)
    states = await path_states(user_client, "backend")
    for item in body["items"]:
        if item["topic"]["roadmapId"] == "backend":
            assert states[item["topic"]["id"]]["state"] == "READY"  # never a locked topic
    assert len((await user_client.get(f"{API}/me/next")).json()["items"]) == 5  # the default limit
    assert (await user_client.get(f"{API}/me/next", params={"limit": 0})).status_code == 422


async def test_next_follows_progress_and_the_roadmap_you_chose(user_client, published):
    await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "android"})
    await complete(user_client, "ai-prompt-basics")
    body = (await user_client.get(f"{API}/me/next", params={"limit": 20})).json()
    by_id = {}
    for item in body["items"]:
        by_id[item["topic"]["id"]] = item
    assert body["items"][0]["topic"]["id"] == "android-kotlin-null-safety"  # you chose Android
    assert "ai-prompt-basics" not in by_id  # done
    assert by_id["ai-prompt-fewshot"]["reasons"] == ["STARTED_ROADMAP", "NEXT_IN_PATH", "UNLOCKS_TOPICS"]
    assert "NEXT_IN_PATH" not in by_id["ai-rag-chunking"]["reasons"]  # READY too, but later in the path


async def test_next_knows_your_open_goal(user_client, published):
    response = await user_client.put(
        f"{API}/me/goals/11111111-1111-4111-8111-111111111111",
        json={"title": "One a day", "period": "DAILY", "mode": "TOPICS", "targetCount": 1, "updatedAt": "2026-12-03T08:00:00Z"},
    )
    assert response.status_code in (200, 201), response.text
    items = (await user_client.get(f"{API}/me/next", params={"limit": 20})).json()["items"]
    for item in items:
        quick = item["topic"]["estimatedMinutes"] <= 30
        assert ("FITS_GOAL" in item["reasons"]) == quick, item

    await complete(user_client, "android-kotlin-null-safety")  # today's goal: done
    items = (await user_client.get(f"{API}/me/next", params={"limit": 20})).json()["items"]
    for item in items:
        assert "FITS_GOAL" not in item["reasons"]


async def test_next_has_no_per_topic_queries(user_client, published, query_counter):
    await user_client.get(f"{API}/me/next")  # builds the snapshot
    query_counter.count = 0
    await user_client.get(f"{API}/me/next")
    empty = query_counter.count
    for topic_id in ("android-kotlin-null-safety", "android-kotlin-classes", "ai-prompt-basics", "be-python-syntax"):
        await complete(user_client, topic_id)
    query_counter.count = 0
    await user_client.get(f"{API}/me/next")
    assert query_counter.count == empty
    assert empty <= 7


async def test_the_dashboard_never_recommends_a_locked_topic(user_client, published):
    await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "ai"})
    for topic_id in ("ai-prompt-basics", "ai-prompt-fewshot", "ai-prompt-evals", "ai-rag-chunking"):
        await complete(user_client, topic_id)
    # Next in the path: Vector Search, then the pipeline, indexing, LangChain: all LOCKED
    # (they need be-python-syntax, directly or not). The first READY one is Agents & Tools.
    dashboard = (await user_client.get(f"{API}/me/dashboard")).json()
    assert dashboard["recommendedTopic"]["id"] == "ai-agents-tools"
    assert dashboard["reviewsDue"] == 0

    await complete(user_client, "be-python-syntax")
    dashboard = (await user_client.get(f"{API}/me/dashboard")).json()
    assert dashboard["recommendedTopic"]["id"] == "ai-vector-search"


# --------------------------------------------------------------- spaced review


async def test_the_review_ladder_1_3_7_21_then_graduation(user_client, published, frozen_clock):
    await complete(user_client, "android-room", "2026-11-05T09:00:00Z")
    due = (await user_client.get(f"{API}/me/reviews/due")).json()
    assert due["today"] == "2026-12-03"
    assert due["dueCount"] == 1
    item = due["items"][0]
    assert (item["topicId"], item["dueOn"], item["step"], item["overdueDays"], item["nextIntervalDays"]) == (
        "android-room", "2026-11-06", 0, 27, 3,
    )

    steps = []
    for at in ("2026-11-06T10:00:00Z", "2026-11-09T10:00:00Z", "2026-11-16T10:00:00Z"):
        response = await review(user_client, "android-room", at)
        assert response.status_code == 200, response.text
        steps.append((response.json()["step"], response.json()["dueOn"]))
    assert steps == [(1, "2026-11-09"), (2, "2026-11-16"), (3, "2026-12-07")]  # +3, +7, +21 days

    early = await review(user_client, "android-room", "2026-12-03T10:00:00Z")
    assert early.status_code == 422
    assert early.json()["code"] == "REVIEW_NOT_DUE"
    assert (await user_client.get(f"{API}/me/reviews/due")).json()["dueCount"] == 0

    frozen_clock.set("2026-12-07T12:00:00Z")
    done = (await review(user_client, "android-room", "2026-12-07T11:00:00Z")).json()
    assert (done["isGraduated"], done["dueOn"], done["reviewedCount"], done["lastResult"]) == (True, None, 4, "REMEMBERED")
    again = await review(user_client, "android-room", "2026-12-07T11:30:00Z")
    assert again.json()["code"] == "REVIEW_NOT_DUE"


async def test_forgetting_starts_the_ladder_again(user_client, published):
    await complete(user_client, "android-room", "2026-11-20T09:00:00Z")
    await review(user_client, "android-room", "2026-11-21T09:00:00Z")  # step 1, due Nov 24
    forgot = (await review(user_client, "android-room", "2026-11-24T09:00:00Z", "FORGOT")).json()
    assert (forgot["step"], forgot["dueOn"], forgot["lastResult"], forgot["reviewedCount"]) == (0, "2026-11-25", "FORGOT", 2)


async def test_a_retried_review_changes_nothing(user_client, published):
    await complete(user_client, "android-room", "2026-11-20T09:00:00Z")
    first = (await review(user_client, "android-room", "2026-11-21T09:00:00Z")).json()
    again = await review(user_client, "android-room", "2026-11-21T09:00:00Z")  # the outbox sent it twice
    assert again.status_code == 200
    assert again.json() == first
    history = (await user_client.get(f"{API}/me/analytics", params={"range": "LAST_30_DAYS"})).json()
    assert history["totals"]["topicsReviewed"] == 1


async def test_only_completed_topics_are_reviewed_and_uncompleting_cancels(user_client, published):
    assert (await review(user_client, "android-room", "2026-12-03T09:00:00Z")).status_code == 404  # not completed
    assert (await review(user_client, "no-such-topic", "2026-12-03T09:00:00Z")).status_code == 404

    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    assert (await user_client.get(f"{API}/me/reviews/due")).json()["dueCount"] == 1
    await complete(user_client, "android-room", "2026-12-02T09:00:00Z", completed=False)
    assert (await user_client.get(f"{API}/me/reviews/due")).json()["dueCount"] == 0
    assert (await review(user_client, "android-room", "2026-12-03T09:00:00Z")).status_code == 404

    await complete(user_client, "android-room", "2026-12-03T08:00:00Z")  # again: tomorrow's review
    response = await review(user_client, "android-room", "2026-12-03T09:00:00Z")
    assert response.json()["code"] == "REVIEW_NOT_DUE"
    assert "2026-12-04" in response.json()["detail"]


async def test_review_days_are_the_learners_days(user_client, published):
    await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})  # UTC+5
    await complete(user_client, "android-room", "2026-12-01T20:00:00Z")  # Dec 2, 01:00 in Karachi
    due = (await user_client.get(f"{API}/me/reviews/due")).json()
    assert due["items"][0]["dueOn"] == "2026-12-03"  # the day after Dec 2, not after Dec 1
    assert due["items"][0]["overdueDays"] == 0


async def test_a_review_keeps_the_streak_but_is_not_a_completion(user_client, published):
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")
    assert (await review(user_client, "android-room", "2026-12-02T09:00:00Z")).status_code == 200
    dashboard = (await user_client.get(f"{API}/me/dashboard")).json()
    assert dashboard["streak"]["currentDays"] == 2  # Dec 1 (completed) + Dec 2 (reviewed only)

    week = (await user_client.get(f"{API}/me/analytics", params={"range": "WEEK"})).json()
    days = {}
    for day in week["days"]:
        days[day["date"]] = day
    assert days["2026-12-02"] == {
        "date": "2026-12-02",
        "topicsCompleted": 0,
        "challengesCompleted": 0,
        "topicsReviewed": 1,
        "minutes": 0,  # a review isn't the 50-minute topic again
    }
    assert week["totals"] == {
        "topicsCompleted": 1,
        "challengesCompleted": 0,
        "minutes": 50,
        "learningDays": 2,
        "topicsReviewed": 1,
    }
    assert (await user_client.get(f"{API}/me/next")).json()["reviewsDue"] == 0  # next one: Dec 5
