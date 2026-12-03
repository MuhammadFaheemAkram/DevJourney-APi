"""
The public catalog endpoints: shapes, order, computed numbers, filters,
and the HTTP caching contract (ETag / If-None-Match / 304 / Cache-Control).
"""

from app.domain.content import Content
from tests.conftest import API, publish, real_content
from tests.test_catalog_import import roadmap_dict

ETAG_1 = '"catalog-r1-f2"'


def topic_ids(roadmap: dict) -> list[str]:
    ids = []
    for section in roadmap["sections"]:
        for topic in section["topics"]:
            ids.append(topic["id"])
    return ids


# ------------------------------------------------------------------ /catalog


async def test_no_catalog_before_the_first_release(client):
    response = await client.get(f"{API}/catalog")
    assert response.status_code == 404
    assert response.json()["code"] == "CATALOG_NOT_PUBLISHED"


async def test_the_whole_catalog(client, published):
    response = await client.get(f"{API}/catalog")
    assert response.status_code == 200
    body = response.json()
    assert body["release"] == 1
    assert body["publishedAt"].endswith("Z")

    roadmap_ids = []
    topic_total = 0
    for roadmap in body["roadmaps"]:
        roadmap_ids.append(roadmap["id"])
        topic_total = topic_total + len(topic_ids(roadmap))
    assert roadmap_ids == ["android", "ios", "backend", "ai", "system-design"]
    assert topic_total == 67
    assert len(body["resources"]) == 24
    assert len(body["challenges"]) == 12

    # camelCase, objectives included (Topic Detail works offline), no personal fields.
    first_topic = body["roadmaps"][0]["sections"][0]["topics"][0]
    assert set(first_topic) == {
        "id",
        "title",
        "description",
        "difficulty",
        "estimatedMinutes",
        "objectives",
        "prerequisiteIds",  # Phase 5
    }
    assert first_topic["id"] == "android-kotlin-null-safety"
    assert "isCompleted" not in response.text
    assert "isBookmarked" not in response.text


async def test_the_catalog_is_public_and_the_same_for_everyone(client, user_client, published):
    anonymous = await client.get(f"{API}/catalog")
    logged_in = await user_client.get(f"{API}/catalog")
    assert anonymous.content == logged_in.content


async def test_cache_headers(client, published):
    response = await client.get(f"{API}/catalog")
    assert response.headers["etag"] == ETAG_1
    assert response.headers["cache-control"] == "public, max-age=300"
    assert response.headers["x-catalog-release"] == "1"


async def test_if_none_match_gives_304_without_a_body(client, published):
    for header in (ETAG_1, f"W/{ETAG_1}", f'"something-else", {ETAG_1}', "*"):
        response = await client.get(f"{API}/catalog", headers={"If-None-Match": header})
        assert response.status_code == 304, header
        assert response.content == b""
        # A 304 repeats the validators, so the client can refresh its cache entry.
        assert response.headers["etag"] == ETAG_1
        assert response.headers["cache-control"] == "public, max-age=300"


async def test_an_old_etag_gets_the_new_release(client, published):
    def rename(data):
        roadmap_dict(data, "backend")["title"] = "Backend Engineer"

    data = real_content().model_dump(mode="json", by_alias=True)
    rename(data)
    await publish(Content.model_validate(data))

    response = await client.get(f"{API}/catalog", headers={"If-None-Match": ETAG_1})
    assert response.status_code == 200
    assert response.headers["etag"] == '"catalog-r2-f2"'
    assert response.json()["release"] == 2
    titles = []
    for roadmap in response.json()["roadmaps"]:
        titles.append(roadmap["title"])
    assert "Backend Engineer" in titles


async def test_same_release_same_bytes(client, published):
    """A STRONG ETag promises byte-identical bodies for the same tag."""
    first = await client.get(f"{API}/catalog")
    second = await client.get(f"{API}/catalog")
    assert first.content == second.content


async def test_one_query_once_the_snapshot_is_built(client, published, query_counter):
    """
    The first request builds the release's snapshot (release + 5 tables +
    the prerequisite edges, Phase 5); after that, every catalog request
    costs ONE query: "what is the newest release?".
    """
    query_counter.count = 0
    await client.get(f"{API}/catalog")
    assert query_counter.count == 7

    for path in ("/catalog", "/roadmaps", "/roadmaps/ios", "/topics/ios-swiftui-state", "/resources", "/challenges"):
        query_counter.count = 0
        response = await client.get(f"{API}{path}")
        assert response.status_code == 200, path
        assert query_counter.count == 1, path


# ----------------------------------------------------------------- roadmaps


async def test_roadmap_summaries_are_computed(client, published):
    response = await client.get(f"{API}/roadmaps")
    assert response.status_code == 200
    android = response.json()[0]
    assert android == {
        "id": "android",
        "title": "Android Developer",
        "description": android["description"],
        "category": "MOBILE",
        "sectionCount": 7,
        "topicCount": 19,
        "estimatedMinutes": 785,
        "estimatedHours": 14,  # 785 min = 13.08 h, rounded UP
    }
    categories = []
    for roadmap in response.json():
        categories.append(roadmap["category"])
    assert categories == ["MOBILE", "MOBILE", "BACKEND", "AI", "SYSTEM_DESIGN"]


async def test_one_roadmap_with_sections_in_order(client, published):
    response = await client.get(f"{API}/roadmaps/backend")
    assert response.status_code == 200
    body = response.json()
    section_titles = []
    for section in body["sections"]:
        section_titles.append(section["title"])
    assert section_titles == ["Python", "FastAPI", "PostgreSQL", "Docker"]
    assert topic_ids(body)[:3] == ["be-python-syntax", "be-python-venv", "be-fastapi-routing"]
    # A section's minutes are the sum of its topics.
    python = body["sections"][0]
    assert python["estimatedMinutes"] == 40 + 25
    assert response.headers["etag"] == ETAG_1


async def test_unknown_roadmap_is_404_even_with_an_etag(client, published):
    response = await client.get(f"{API}/roadmaps/cobol", headers={"If-None-Match": ETAG_1})
    assert response.status_code == 404


# ------------------------------------------------------------------- topics


async def test_topic_detail(client, published):
    response = await client.get(f"{API}/topics/be-pg-indexing")
    assert response.status_code == 200
    body = response.json()
    assert body["roadmapId"] == "backend"
    assert body["sectionTitle"] == "PostgreSQL"
    assert body["objectives"] == ["Use indexes", "Read EXPLAIN ANALYZE", "Spot sequential scans"]
    resource_ids = []
    for resource in body["resources"]:
        resource_ids.append(resource["id"])
    assert resource_ids == ["res-postgres-index", "res-explain-depesz"]
    assert body["challenges"][0]["id"] == "ch-sql-index"


async def test_previous_and_next_cross_sections_but_not_roadmaps(client, published):
    # The last Python topic's "next" is the first FastAPI topic.
    venv = (await client.get(f"{API}/topics/be-python-venv")).json()
    assert venv["previousTopicId"] == "be-python-syntax"
    assert venv["nextTopicId"] == "be-fastapi-routing"
    # The ends of a roadmap have no neighbour (no jump into another roadmap).
    first = (await client.get(f"{API}/topics/be-python-syntax")).json()
    last = (await client.get(f"{API}/topics/be-docker-compose")).json()
    assert first["previousTopicId"] is None
    assert last["nextTopicId"] is None


async def test_unknown_topic_is_404(client, published):
    response = await client.get(f"{API}/topics/nope")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


# ------------------------------------------------- resources and challenges


async def test_resource_filters(client, published):
    tools = (await client.get(f"{API}/resources", params={"type": "TOOL"})).json()
    tool_ids = []
    for resource in tools:
        tool_ids.append(resource["id"])
    assert tool_ids == ["res-explain-depesz", "res-pgvector"]

    room = (await client.get(f"{API}/resources", params={"topicId": "android-room"})).json()
    assert len(room) == 1
    assert (await client.get(f"{API}/resources", params={"topicId": "nope"})).json() == []
    assert (await client.get(f"{API}/resources", params={"type": "PODCAST"})).status_code == 422


async def test_challenge_filters(client, published):
    advanced = (await client.get(f"{API}/challenges", params={"difficulty": "ADVANCED"})).json()
    advanced_ids = []
    for challenge in advanced:
        advanced_ids.append(challenge["id"])
    assert advanced_ids == ["ch-lru-cache", "ch-level-order", "ch-cache-design"]

    linked = (await client.get(f"{API}/challenges", params={"topicId": "sd-cache-eviction"})).json()
    assert len(linked) == 1
    assert linked[0]["id"] == "ch-lru-cache"

    two_sum = (await client.get(f"{API}/challenges", params={"difficulty": "BEGINNER"})).json()[0]
    assert two_sum["id"] == "ch-two-sum"
    assert two_sum["topicId"] is None  # belongs to no single topic
