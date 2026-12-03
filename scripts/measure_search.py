"""
MEASURE SEARCH ON A BIG CATALOG (Phase 6). Numbers for docs/PHASE_6_SUMMARY.md.

    .venv/bin/python -m scripts.measure_search            # ~10,000 topics, 200,000 notes
    .venv/bin/python -m scripts.measure_search --small    # a quick run

USES THE TEST DATABASE (TEST_DATABASE_URL) and EMPTIES IT: it drops and
re-creates every table, exactly like the test suite does. Never your dev data.

What it builds:
  - the real catalog + generated roadmaps (20 x 25 sections x 20 topics, 2
    resources each, 2,000 challenges). Generated text uses the real
    content's words with a Zipf distribution (a few words very common, most
    rare), like real text, so "common" and "rare" queries mean something;
  - 2,000 learners with 100 notes each.

What it measures:
  - publish of release 1 (everything indexed) and of a one-topic edit (incremental);
  - the snapshot build;
  - each query kind, median and p95 of 20 runs, through SearchService;
  - the notes query with our GIN (search_vector) index vs no search index
    vs a btree_gin (user_id, search_vector) index, with EXPLAIN (ANALYZE, BUFFERS);
  - the apps' old way, ILIKE '%word%', on the same topics.
"""

import argparse
import asyncio
import random
import re
import statistics
import time
import uuid
from datetime import UTC, datetime, timedelta

import asyncpg
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import PROJECT_ROOT, settings
from app.core.database import create_db_engine
from app.domain.content import Content, load_content
from app.models import Base, SearchKind
from app.services.catalog_import import import_content
from app.services.catalog_service import CatalogService, forget_snapshots
from app.services.search_index import rebuild_search_index, refresh_search_index
from app.services.search_service import SearchService

RUNS = 20


class FakeUser:
    def __init__(self, user_id: uuid.UUID):
        self.id = user_id


def word_pool(content: Content) -> tuple[list[str], list[float]]:
    """The real content's words, most frequent first, with Zipf weights (1, 1/2, 1/3 ...)."""
    counts: dict[str, int] = {}
    data = content.model_dump(mode="json")
    found = re.findall(r"[a-z]{3,}", str(data).lower())
    for word in found:
        counts[word] = counts.get(word, 0) + 1
    words = sorted(counts, key=lambda w: (-counts[w], w))
    words = [w for w in words if w not in ("http", "https", "www", "com", "org", "true", "false", "none")]
    weights = []
    for rank in range(len(words)):
        weights.append(1 / (rank + 1))
    return words, weights


def sentence(rng: random.Random, pool, count: int) -> str:
    words, weights = pool
    return " ".join(rng.choices(words, weights=weights, k=count))


def big_content(real: Content, roadmaps: int, sections: int, topics: int, rng: random.Random) -> Content:
    pool = word_pool(real)
    data = real.model_dump(mode="json", by_alias=True)
    categories = ["MOBILE", "BACKEND", "AI", "SYSTEM_DESIGN"]
    for r in range(roadmaps):
        roadmap = {
            "id": f"gen-r{r}",
            "title": sentence(rng, pool, 3).title(),
            "category": categories[r % len(categories)],
            "description": sentence(rng, pool, 25),
            "sections": [],
        }
        for s in range(sections):
            section = {"id": f"gen-r{r}-s{s}", "title": sentence(rng, pool, 3).title(), "topics": []}
            for t in range(topics):
                topic_id = f"gen-r{r}-s{s}-t{t}"
                section["topics"].append(
                    {
                        "id": topic_id,
                        "title": sentence(rng, pool, 4).title(),
                        "difficulty": "BEGINNER",
                        "estimatedMinutes": 30,
                        "description": sentence(rng, pool, 30),
                        "objectives": [sentence(rng, pool, 5), sentence(rng, pool, 5), sentence(rng, pool, 5)],
                        "prerequisites": [],
                        "resources": [
                            {
                                "id": f"{topic_id}-res{k}",
                                "title": sentence(rng, pool, 4).title(),
                                "type": "ARTICLE",
                                "url": f"https://example.com/{topic_id}/{k}",
                                "source": "Example Docs",
                                "description": sentence(rng, pool, 15),
                            }
                            for k in range(2)
                        ],
                    }
                )
            roadmap["sections"].append(section)
        data["roadmaps"].append(roadmap)
    for c in range(roadmaps * 100):
        data["challenges"].append(
            {
                "id": f"gen-ch{c}",
                "title": sentence(rng, pool, 3).title(),
                "difficulty": "INTERMEDIATE",
                "description": sentence(rng, pool, 25),
                "topic": None,
            }
        )
    return Content.model_validate(data)


async def timed(make_call) -> tuple[float, float]:
    """(median ms, p95 ms) over RUNS calls."""
    durations = []
    for _ in range(RUNS):
        start = time.perf_counter()
        await make_call()
        durations.append((time.perf_counter() - start) * 1000)
    durations.sort()
    return statistics.median(durations), durations[int(len(durations) * 0.95) - 1]


async def main(small: bool) -> None:
    if settings.test_database_url is None or settings.test_database_url == settings.database_url:
        raise SystemExit("Set TEST_DATABASE_URL (a separate database): this script empties it.")
    settings.rate_limit_enabled = False
    engine = create_db_engine(settings.test_database_url)
    Session = async_sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    raw_dsn = settings.test_database_url.replace("postgresql+asyncpg", "postgresql")
    rng = random.Random(42)

    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    shape = (2, 5, 10) if small else (20, 25, 20)
    users, notes_each = (50, 20) if small else (2000, 100)
    real = load_content(PROJECT_ROOT / "content")
    content = big_content(real, *shape, rng)
    counts = content.counts()
    print(f"Catalog: {counts}")

    # ------------------------------------------------------------ publishing
    async with Session() as db:
        start = time.perf_counter()
        await import_content(db, content, note="big")
        first_publish = (time.perf_counter() - start) * 1000
    async with Session() as db:
        start = time.perf_counter()
        written = await rebuild_search_index(db)  # the index part alone, then thrown away
        rebuild = (time.perf_counter() - start) * 1000
        await db.rollback()

    data = content.model_dump(mode="json", by_alias=True)
    data["roadmaps"][0]["sections"][0]["topics"][0]["title"] = "Kotlin Null Safety, Revisited"
    async with Session() as db:
        start = time.perf_counter()
        result = await import_content(db, Content.model_validate(data), note="one edit")
        edit_publish = (time.perf_counter() - start) * 1000
    async with Session() as db:
        start = time.perf_counter()
        refreshed = await refresh_search_index(db, result.release)  # again, then thrown away
        incremental = (time.perf_counter() - start) * 1000
        await db.rollback()
    print(f"Publish release 1 (everything indexed): {first_publish:,.0f} ms")
    print(f"  of which the search index ({written:,} documents + vocabulary): {rebuild:,.0f} ms")
    print(f"Publish a one-topic edit (release {result.release}): {edit_publish:,.0f} ms")
    print(f"  of which the search index ({refreshed} document + vocabulary): {incremental:,.0f} ms")

    # ------------------------------------------------------------------ notes
    connection = await asyncpg.connect(raw_dsn)
    user_ids = []
    for _ in range(users):
        user_ids.append(uuid.uuid4())
    await connection.copy_records_to_table(
        "users",
        records=[(u, f"learner{i}@example.com", "Learner", "x") for i, u in enumerate(user_ids)],
        columns=["id", "email", "name", "hashed_password"],
    )
    pool = word_pool(real)
    base = datetime(2026, 1, 1, tzinfo=UTC)
    records = []
    for user_id in user_ids:
        for n in range(notes_each):
            at = base + timedelta(minutes=n)
            records.append((uuid.uuid4(), user_id, sentence(rng, pool, 4), sentence(rng, pool, 60), at, at))
    # A POWER LEARNER: 20,000 notes, only 5 of them mention "zanzibar".
    power_user = user_ids[1]
    for n in range(20_000 if not small else 2_000):
        at = base + timedelta(seconds=n)
        extra = " zanzibar" if n % 4_000 == 0 else ""
        records.append((uuid.uuid4(), power_user, sentence(rng, pool, 4), sentence(rng, pool, 60) + extra, at, at))
    start = time.perf_counter()
    await connection.copy_records_to_table(
        "notes", records=records, columns=["id", "user_id", "title", "content", "created_at", "updated_at"]
    )
    load_ms = (time.perf_counter() - start) * 1000
    # VACUUM merges GIN's "pending list": rows inserted one by one go to an
    # unsorted side list first (fastupdate), merged later by VACUUM. Without
    # this, the index that existed during the load looks worse than a freshly
    # built one, and the comparison below would measure that, not the design.
    await connection.execute("VACUUM ANALYZE")
    print(f"Notes: {len(records):,} for {users:,} learners (loaded in {load_ms:,.0f} ms, vectors generated on write)")

    sizes = await connection.fetch(
        """SELECT relname, pg_size_pretty(pg_relation_size(oid)) AS size FROM pg_class
           WHERE relname IN ('search_documents', 'ix_search_documents_document', 'search_terms',
                             'ix_search_terms_term_trgm', 'notes', 'ix_notes_search') ORDER BY relname"""
    )
    terms = await connection.fetchval("SELECT count(*) FROM search_terms")
    # The most common title word that is NOT a stopword ("and" is dropped by to_tsvector).
    common = await connection.fetchval(
        "SELECT term FROM search_terms WHERE to_tsvector('devjourney_search', term) <> ''::tsvector "
        "ORDER BY document_count DESC, term LIMIT 1"
    )
    common_count = await connection.fetchval("SELECT document_count FROM search_terms WHERE term = $1", common)
    print(f"Vocabulary: {terms:,} words; the most common title word (not a stopword) is {common!r} ({common_count:,} documents)")
    for row in sizes:
        print(f"  size {row['relname']}: {row['size']}")

    # ------------------------------------------------------------- snapshot
    forget_snapshots()
    async with Session() as db:
        start = time.perf_counter()
        await CatalogService(db).snapshot()
        print(f"Snapshot build (once per release): {(time.perf_counter() - start) * 1000:,.0f} ms")

    # --------------------------------------------------------------- queries
    me = FakeUser(user_ids[0])
    cases = [
        ("rare title word", "coroutines", None),
        (f"most common title word ({common})", common, None),
        ("two words", f"{common} state", None),
        ("prefix, 2 letters", "st", None),
        ("prefix, 4 letters", "kotl", None),
        ("phrase", '"structured concurrency"', None),
        ("typo -> corrected", "corutines", None),
        ("no match, no correction", "xylophone", None),
        ("one group, page 3", common, SearchKind.TOPIC),
    ]
    print(f"\nQueries ({RUNS} runs each; median / p95):")
    print("| query | totals (topics / notes) | median | p95 |")
    print("| --- | --- | --- | --- |")
    for label, query, kind in cases:
        async with Session() as db:
            service = SearchService(db, me)
            offset = 40 if kind else 0
            answer = await service.search(query, kind, None, offset)
            median, p95 = await timed(lambda: service.search(query, kind, None, offset))
        topics = answer.topics.total if answer.topics else "-"
        notes = answer.notes.total if answer.notes else "-"
        shown = query if answer.corrected_query is None else f"{query} -> {answer.corrected_query}"
        print(f"| {label}: `{shown}` | {topics} / {notes} | {median:.1f} ms | {p95:.1f} ms |")

    # ------------------------------------------------- notes: which index?
    note_sql = (
        "SELECT id FROM notes WHERE user_id = $1 AND deleted_at IS NULL "
        "AND search_vector @@ websearch_to_tsquery('devjourney_search', $2)"
    )
    print("\nNotes query for ONE learner (EXPLAIN ANALYZE):")
    setups = (
        ("ours: GIN (search_vector)", []),
        ("no search index (user_id btree, then check each note)", ["DROP INDEX ix_notes_search"]),
        (
            "btree_gin: GIN (user_id, search_vector)",
            [
                "CREATE EXTENSION IF NOT EXISTS btree_gin",
                "DROP INDEX ix_notes_search",
                "CREATE INDEX tmp_notes_user_vector ON notes USING gin (user_id, search_vector) WHERE deleted_at IS NULL",
            ],
        ),
    )
    learners = (
        (f"typical learner ({notes_each} notes), common word {common!r}", user_ids[0], common),
        ("power learner (20,000 notes), rare word 'zanzibar'", power_user, "zanzibar"),
        (f"power learner (20,000 notes), common word {common!r}", power_user, common),
    )
    for learner_label, learner_id, word in learners:
        print(f"  {learner_label}:")
        for label, setup in setups:
            transaction = connection.transaction()
            await transaction.start()
            for statement in setup:
                await connection.execute(statement)
            await connection.execute("ANALYZE notes")
            await connection.fetch(note_sql, learner_id, word)  # warm the cache: compare plans, not disk reads
            plan = await connection.fetch(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT TEXT) {note_sql}", learner_id, word)
            lines = [row[0] for row in plan]
            execution = [line for line in lines if "Execution Time" in line][0].split(":")[1].strip()
            buffers = [line.strip() for line in lines if "Buffers" in line][0].replace("Buffers: ", "")
            indexes = sorted({re.search(r"on (\w+)", line).group(1) for line in lines if "Index Scan on" in line})
            top = lines[0].strip().split("  (")[0]
            print(f"    {label}: {execution}, {buffers}, {top}, index: {', '.join(indexes) or 'none'}")
            await transaction.rollback()

    # ---------------------------------------------- the apps' old way: ILIKE
    word = "coroutines"
    start = time.perf_counter()
    for _ in range(RUNS):
        await connection.fetch(
            "SELECT id FROM topics WHERE title ILIKE $1 OR description ILIKE $1 OR array_to_string(objectives, ' ') ILIKE $1",
            f"%{word}%",
        )
    ilike = (time.perf_counter() - start) * 1000 / RUNS
    print(f"\nThe apps' way, ILIKE '%{word}%' on topics only (no ranking, no stemming): {ilike:.1f} ms per query")

    await connection.close()
    await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--small", action="store_true")
    asyncio.run(main(parser.parse_args().small))
