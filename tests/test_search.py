"""
GET /search (Phase 6): full-text search over the published catalog and MY
notes, grouped like the apps' Search screen.
"""

import uuid

from hypothesis import HealthCheck, given, settings as hypothesis_settings
from hypothesis import strategies as st
from sqlalchemy import text

from app.core.config import settings
from app.domain.content import Content
from tests.conftest import API, TestSessionLocal, publish, real_content

GROUPS = ("roadmaps", "topics", "resources", "challenges", "notes")


async def search(client, q: str, **params) -> dict:
    response = await client.get(f"{API}/search", params={"q": q, **params})
    assert response.status_code == 200, response.text
    return response.json()


def ids(body: dict, group: str) -> list[str]:
    result = []
    for item in body[group]["items"]:
        result.append(str(item["id"]))
    return result


def marked(parts: list[dict]) -> str:
    """[{"text": "Room", "highlighted": true}, {"text": " guide", ...}] -> "[Room] guide" (easy to assert)."""
    pieces = []
    for part in parts:
        if part["highlighted"]:
            pieces.append(f"[{part['text']}]")
        else:
            pieces.append(part["text"])
    return "".join(pieces)


async def put_note(client, title: str, content: str = "", at: str = "2026-12-03T09:00:00Z", note_id=None) -> str:
    note_id = note_id or uuid.uuid4()
    response = await client.put(f"{API}/me/notes/{note_id}", json={"title": title, "content": content, "updatedAt": at})
    assert response.status_code == 200, response.text
    return str(note_id)


# ------------------------------------------------------------------ the basics


async def test_search_needs_a_login_and_a_real_query(client, user_client, published):
    assert (await client.get(f"{API}/search", params={"q": "room"})).status_code == 401
    for bad in ({}, {"q": ""}, {"q": "   "}, {"q": "x" * 201}, {"q": "room", "kind": "PLANET"}, {"q": "room", "limit": 51}):
        assert (await user_client.get(f"{API}/search", params=bad)).status_code == 422, bad


async def test_every_group_is_answered_with_totals_and_the_release(user_client, published):
    body = await search(user_client, "coroutine")
    assert body["query"] == "coroutine"
    assert body["correctedQuery"] is None
    assert body["matchedAllWords"] is True
    assert body["catalogRelease"] == 1
    for group in GROUPS:
        assert body[group] is not None
    # STEMMING: "coroutine" finds "Coroutines" (both become the lexeme 'corout').
    assert ids(body, "topics")[0] == "android-coroutines"
    assert body["topics"]["total"] == len(body["topics"]["items"])
    assert ids(body, "resources") == ["res-coroutines-guide"]
    assert ids(body, "roadmaps") == ["android"]  # its description mentions coroutines

    topic = body["topics"]["items"][0]
    assert topic["title"] == "Coroutines & Structured Concurrency"
    assert marked(topic["titleParts"]) == "[Coroutines] & Structured Concurrency"
    assert (topic["roadmapId"], topic["roadmapTitle"], topic["sectionTitle"]) == ("android", "Android Developer", "Coroutines & Flow")
    resource = body["resources"]["items"][0]
    assert resource["url"].startswith("https://") and resource["type"]


async def test_the_last_word_is_a_prefix_while_typing(user_client, published):
    body = await search(user_client, "corou")
    assert ids(body, "topics")[0] == "android-coroutines"
    assert marked(body["topics"]["items"][0]["titleParts"]).startswith("[Coroutines]")
    # A space means the word is finished: "corou" is not a word, nothing matches
    # (and it is too far from any word to be "corrected").
    finished = await search(user_client, "corou ")
    assert finished["topics"]["total"] == 0
    assert finished["correctedQuery"] is None
    # The words before the last one must match whole: "structured corou".
    assert ids(await search(user_client, "structured corou"), "topics") == ["android-coroutines"]


async def test_a_title_match_ranks_above_an_objective_match(user_client, published):
    """android-room has Room in its TITLE (weight A); android-datastore only in an objective (B)."""
    topics = ids(await search(user_client, "room"), "topics")
    assert topics.index("android-room") < topics.index("android-datastore")


async def test_a_topic_is_found_by_its_sections_title(user_client, published):
    """The Null Safety topic never says "Kotlin"; its section, "Kotlin Fundamentals", does (weight D)."""
    topics = ids(await search(user_client, "kotlin", kind="TOPIC", limit=50), "topics")
    assert {"android-kotlin-null-safety", "android-kotlin-classes", "android-kotlin-collections"} <= set(topics)


async def test_websearch_syntax_phrases_exclusions_and_or(user_client, published):
    flow = ids(await search(user_client, "flow", kind="TOPIC", limit=50), "topics")
    without_testing = ids(await search(user_client, "flow -testing", kind="TOPIC", limit=50), "topics")
    assert "android-testing-flow" in flow
    assert "android-testing-flow" not in without_testing
    assert len(without_testing) == len(flow) - 1

    phrase = await search(user_client, '"structured concurrency"')
    assert ids(phrase, "topics") == ["android-coroutines"]
    assert "[Structured] [Concurrency]" in marked(phrase["topics"]["items"][0]["titleParts"])

    either = ids(await search(user_client, "room or datastore", kind="TOPIC"), "topics")
    assert {"android-room", "android-datastore"} <= set(either)


async def test_snippets_show_the_matches_in_context(user_client, published):
    body = await search(user_client, "dispatchers", kind="TOPIC")
    snippet = marked(body["topics"]["items"][0]["snippet"])
    assert "[dispatchers]" in snippet
    assert len(snippet) < 300  # fragments, not the whole description


async def test_slashes_and_accents_are_ignored(user_client, published):
    """'async/await' is two words; 'cafe' finds 'Café' (unaccent)."""
    note_id = await put_note(user_client, "Café notes", "Swift's async/await, and Kotlin's suspend.")
    async_hits = await search(user_client, "await")
    assert ids(async_hits, "notes") == [note_id]
    cafe = await search(user_client, "cafe")
    assert ids(cafe, "notes") == [note_id]
    assert marked(cafe["notes"]["items"][0]["titleParts"]) == "[Café] notes"


async def test_punctuation_only_finds_nothing_without_an_error(user_client, published):
    for query in ("!!!", "&|:*()", "'", '"', "-", "the"):
        body = await search(user_client, query)
        for group in GROUPS:
            assert body[group]["total"] == 0, (query, group)


# ------------------------------------------------------------ did you mean


async def test_a_misspelled_query_is_corrected(user_client, published):
    body = await search(user_client, "corutines")
    assert body["correctedQuery"] == "coroutines"
    assert "android-coroutines" in ids(body, "topics")

    swapped = await search(user_client, "kotiln")  # two letters swapped: ONE edit
    assert swapped["correctedQuery"] == "kotlin"
    assert swapped["roadmaps"]["total"] >= 1


async def test_only_the_unknown_words_are_corrected(user_client, published):
    body = await search(user_client, "Structured Concurrrency")
    assert body["correctedQuery"] == "Structured concurrency"  # the known word stays as typed
    assert ids(body, "topics")[0] == "android-coroutines"


async def test_a_query_with_results_is_never_corrected(user_client, published):
    assert (await search(user_client, "coroutines"))["correctedQuery"] is None
    nothing_close = await search(user_client, "xylophone")
    assert nothing_close["correctedQuery"] is None
    assert nothing_close["topics"]["total"] == 0


async def test_suggestions_never_come_from_other_learners_notes(user_client, other_client, published):
    """The vocabulary is published titles only: Omar's private word can't leak to Sara."""
    await put_note(other_client, "Zanzibarian launch plan")
    assert ids(await search(other_client, "zanzibarian"), "notes")  # Omar finds his own note
    sara = await search(user_client, "zanzibarien")
    assert sara["correctedQuery"] is None
    assert sara["notes"]["total"] == 0


async def test_a_word_in_descriptions_only_can_be_suggested(user_client, published):
    """'vector' is in no title, only in descriptions: the vocabulary has it."""
    body = await search(user_client, "vectr")
    assert body["correctedQuery"] == "vector"
    assert "ai-vector-search" in ids(body, "topics")


async def test_a_stemmed_word_is_not_a_typo(user_client, published):
    """'pipeline' isn't in the vocabulary ('pipelines' is), but it finds documents: no correction."""
    body = await search(user_client, "pipeline")
    assert body["correctedQuery"] is None
    assert "ai-rag-pipeline" in ids(body, "topics")


async def test_later_pages_keep_the_correction(user_client, published):
    first = await search(user_client, "corutines", kind="TOPIC", limit=1)
    second = await search(user_client, "corutines", kind="TOPIC", limit=1, offset=1)
    assert second["correctedQuery"] == "coroutines"
    assert second["topics"]["total"] == first["topics"]["total"] >= 2
    assert ids(second, "topics") != ids(first, "topics")


# ---------------------------------------------------- partial matches


async def test_no_document_with_every_word_shows_partial_matches(user_client, published):
    """No document has both "swiftui" and "pipelines": show what matches SOME of the words, and say so."""
    body = await search(user_client, "swiftui pipelines", kind="TOPIC", limit=50)
    assert body["matchedAllWords"] is False
    assert body["correctedQuery"] is None
    found = ids(body, "topics")
    assert "ai-rag-pipeline" in found and "ios-swiftui-state" in found
    # whereas "rag pipeline" has a document with BOTH words (its section is about RAG)
    assert (await search(user_client, "rag pipeline"))["matchedAllWords"] is True


async def test_partial_matches_rank_documents_with_more_words_first(user_client, published):
    await put_note(user_client, "Kotlin flows")
    both = await put_note(user_client, "Kotlin flows with zebras")
    body = await search(user_client, "zebras flows kotlin xylophone")
    assert body["matchedAllWords"] is False
    assert ids(body, "notes")[0] == both


async def test_phrases_and_exclusions_get_no_partial_matches(user_client, published):
    """A quoted phrase or a -word is a precise request: don't loosen it."""
    for query in ('"swiftui pipelines"', "swiftui pipelines -xylophone"):
        body = await search(user_client, query)
        assert body["matchedAllWords"] is True
        assert body["topics"]["total"] == 0, query


# ------------------------------------------------------------------- notes


async def test_notes_are_mine_only_and_searchable_at_once(user_client, other_client, published):
    mine = await put_note(user_client, "Room migrations", "Always export the schema.")
    await put_note(other_client, "Room cheatsheet")
    assert ids(await search(user_client, "room"), "notes") == [mine]

    # The generated column is recomputed on every write: a new title is found at once.
    await put_note(user_client, "Schema exports", "Always export the schema.", at="2026-12-03T10:00:00Z", note_id=mine)
    assert (await search(user_client, "migrations"))["notes"]["total"] == 0
    assert ids(await search(user_client, "exports"), "notes") == [mine]


async def test_deleted_notes_are_not_found(user_client, published):
    note_id = await put_note(user_client, "Gradle tricks")
    await user_client.delete(f"{API}/me/notes/{note_id}", params={"occurredAt": "2026-12-03T10:00:00Z"})
    assert (await search(user_client, "gradle"))["notes"]["total"] == 0


# ------------------------------------------------------- one group, pages


async def test_one_group_with_offset_pages(user_client, published):
    everything = await search(user_client, "state", kind="TOPIC", limit=50)
    assert everything["roadmaps"] is None and everything["notes"] is None  # not searched
    all_ids = ids(everything, "topics")
    total = everything["topics"]["total"]
    assert total == len(all_ids) >= 3

    second = await search(user_client, "state", kind="TOPIC", limit=1, offset=1)
    assert ids(second, "topics") == all_ids[1:2]
    assert second["topics"]["total"] == total

    past_the_end = await search(user_client, "state", kind="TOPIC", offset=total + 5)
    assert past_the_end["topics"]["items"] == []
    assert past_the_end["topics"]["total"] == total  # still known


async def test_grouped_search_shows_five_per_group(user_client, published):
    body = await search(user_client, "a*")  # not a prefix ("a" is too short): websearch ignores it
    assert body["topics"]["total"] == 0
    body = await search(user_client, "swift")
    assert len(body["topics"]["items"]) <= 5
    assert body["topics"]["total"] >= len(body["topics"]["items"])


# --------------------------------------------------- the index follows releases


def edited(change) -> Content:
    data = real_content().model_dump(mode="json", by_alias=True)
    change(data)
    return Content.model_validate(data)


def topics_of(data: dict):
    for roadmap in data["roadmaps"]:
        for section in roadmap["sections"]:
            for topic in section["topics"]:
                yield section, topic


async def document_versions() -> dict[str, str]:
    """xmin: the id of the transaction that last wrote each row. Unchanged rows keep theirs."""
    async with TestSessionLocal() as session:
        rows = await session.execute(text("SELECT item_id, CAST(xmin AS text) AS version FROM search_documents"))
        return {row.item_id: row.version for row in rows}


async def test_a_release_reindexes_only_what_it_changed(user_client, published):
    before = await document_versions()

    def change(data):
        for section, topic in list(topics_of(data)):
            if topic["id"] == "android-room":
                topic["title"] = "SQLite Persistence"
            if topic["id"] == "android-datastore":
                section["topics"].remove(topic)  # retired in release 2
        for _section, topic in topics_of(data):
            if "android-datastore" in topic.get("prerequisites", []):
                topic["prerequisites"].remove("android-datastore")
        for challenge in data["challenges"]:
            if challenge.get("topic") == "android-datastore":
                challenge["topic"] = None

    result = await publish(edited(change))
    assert result.release == 2

    body = await search(user_client, "sqlite persistence")
    assert body["catalogRelease"] == 2
    assert ids(body, "topics")[0] == "android-room"
    database = await search(user_client, "database", kind="TOPIC", limit=50)  # still in an objective
    room = database["topics"]["items"][ids(database, "topics").index("android-room")]
    assert marked(room["titleParts"]) == "SQLite Persistence"  # the old title "Room Database" is gone
    assert "android-datastore" not in ids(await search(user_client, "datastore", kind="TOPIC"), "topics")

    after = await document_versions()
    assert "android-datastore" not in after
    assert after["android-room"] != before["android-room"]  # rewritten
    assert after["android-coroutines"] == before["android-coroutines"]  # untouched: same row version
    assert after["res-coroutines-guide"] == before["res-coroutines-guide"]


async def test_renaming_a_section_reindexes_its_topics(user_client, published):
    """Borrowed text (the section title on a topic) must not go stale."""
    before = await document_versions()

    def change(data):
        for roadmap in data["roadmaps"]:
            for section in roadmap["sections"]:
                if section["id"] == "android-kotlin":
                    section["title"] = "Kotlin Language Basics"

    await publish(edited(change))
    after = await document_versions()
    assert after["android-kotlin-null-safety"] != before["android-kotlin-null-safety"]  # in the renamed section
    assert after["android-room"] == before["android-room"]  # elsewhere: untouched
    assert "android-kotlin-classes" in ids(await search(user_client, "language basics", kind="TOPIC"), "topics")


async def test_the_vocabulary_follows_releases(user_client, published):
    def change(data):
        for _section, topic in topics_of(data):
            if topic["id"] == "android-room":
                topic["title"] = "Room and Zeppelin Patterns"

    await publish(edited(change))
    assert (await search(user_client, "zepelin"))["correctedQuery"] == "zeppelin"


# ----------------------------------------------------------- cost and limits


async def test_a_search_costs_a_fixed_number_of_queries(user_client, published, query_counter):
    await search(user_client, "room")  # builds the snapshot
    query_counter.count = 0
    await search(user_client, "room")
    # the user + rate limit + newest release (snapshot) + catalog + notes
    assert query_counter.count == 5, query_counter.statements

    query_counter.count = 0
    await search(user_client, "corutines")
    # + the vocabulary lookup + the catalog and notes queries again
    assert query_counter.count == 8, query_counter.statements


async def test_searching_too_fast_is_limited(user_client, published, monkeypatch):
    monkeypatch.setattr(settings, "search_limit_per_user_per_minute", 3)
    for _ in range(3):
        await search(user_client, "room")
    response = await user_client.get(f"{API}/search", params={"q": "room"})
    assert response.status_code == 429
    assert response.headers["Retry-After"]


@hypothesis_settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(query=st.text(min_size=1, max_size=60))
async def test_no_query_text_breaks_search(user_client, published, monkeypatch, query):
    """
    FUZZING: any text a user can type (emoji, NUL, quotes, tsquery operators,
    other alphabets) gets a 200 or a 422, never a 500.
    """
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    response = await user_client.get(f"{API}/search", params={"q": query})
    assert response.status_code in (200, 422), (query, response.text)
