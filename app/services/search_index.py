"""
KEEPING THE CATALOG'S SEARCH INDEX IN STEP WITH RELEASES (Phase 6).

    publish_content()  ->  refresh_search_index(db, release=N)   same transaction
    a new recipe       ->  rebuild_search_index(db)               everything (scripts/rebuild_search_index.py)

ONLY WHAT THE RELEASE CHANGED
-----------------------------
Phase 4 stamps every catalog row a release creates, edits, moves or
retires with `changed_in_release = N`. That stamp is exactly the list of
search documents to refresh:

    DELETE the documents of rows stamped N   (edited, moved, retired, new)
    INSERT documents for those rows that are still LIVE

A typo fix re-indexes ONE document, not the whole catalog (the same
"delta" idea as GET /catalog/changes). A document holds its own row's
text, plus ONE borrowed piece: a topic carries its section's title. So a
release that renames a section also re-indexes that section's topics
(Source.changed below): borrowed text is exactly where incremental
indexes go stale.

INSIDE THE PUBLISH TRANSACTION
------------------------------
Readers keep searching the OLD index until COMMIT, then see the new one at
once, together with the new catalog (MVCC, as for the catalog tables
themselves). Learners never find a topic that the catalog doesn't have
yet, and drafts are never searchable: only publish writes here.

THE VOCABULARY ("did you mean")
-------------------------------
Recomputed from every live title AND description on every publish, in ONE
statement that deletes words nothing uses any more and upserts the rest (a
word whose count didn't change isn't rewritten). Descriptions matter: many
key words ("vector", "embedding") never appear in a title. Cost measured
on a 32,000-document catalog in docs/PHASE_6_SUMMARY.md. Never
TRUNCATE inside a publish: TRUNCATE takes an exclusive lock, and every
search would wait for the publish to finish.
"""

import logging

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import SearchKind
from app.models.search import weighted_vector_sql as w

logger = logging.getLogger(__name__)

class Source:
    """Where one kind's documents come from. `x` is the row's alias in the SQL."""

    def __init__(self, from_sql: str, body: str, document: str, changed: str = "x.changed_in_release = :release"):
        self.from_sql = from_sql  # FROM ... (x = the row being indexed)
        self.body = body  # the text shown in snippets
        self.document = document  # the weighted tsvector
        self.changed = changed  # "this row's document is stale after release :release"


SOURCES: dict[SearchKind, Source] = {
    SearchKind.ROADMAP: Source(
        "roadmaps x",
        "x.description",
        f"{w('x.title', 'A')} || {w('x.description', 'C')}",
    ),
    # A topic also carries its SECTION's title, at the lowest weight (D):
    # "kotlin" must find the topics of the "Kotlin Fundamentals" section,
    # whose own text never says Kotlin. That is another row's text, so a
    # renamed section makes its topics stale too (`changed`).
    SearchKind.TOPIC: Source(
        "topics x JOIN sections s ON s.id = x.section_id",
        "concat_ws(' · ', x.description, array_to_string(x.objectives, ' · '))",
        f"{w('x.title', 'A')} || {w("array_to_string(x.objectives, ' ')", 'B')} || "
        f"{w('x.description', 'C')} || {w('s.title', 'D')}",
        changed="(x.changed_in_release = :release OR s.changed_in_release = :release)",
    ),
    SearchKind.RESOURCE: Source(
        "resources x",
        "x.description",
        f"{w('x.title', 'A')} || {w('x.source', 'B')} || {w('x.description', 'C')}",
    ),
    SearchKind.CHALLENGE: Source(
        "challenges x",
        "x.description",
        f"{w('x.title', 'A')} || {w('x.description', 'C')}",
    ),
}

# Words of 3+ letters, no digits, from every live title and body, with how many
# documents use each. lower(unaccent()) matches what the query side does
# (app/domain/search_text.py normalize_word).
REFRESH_TERMS_SQL = """
WITH fresh AS (
    SELECT word AS term, count(*) AS document_count
    FROM search_documents d,
         LATERAL (SELECT DISTINCT word
                  FROM regexp_split_to_table(lower(unaccent(d.title || ' ' || d.body)), '[^[:alnum:]]+') AS word) words
    WHERE length(word) BETWEEN 3 AND 60 AND word !~ '[0-9]'
    GROUP BY word
),
gone AS (
    DELETE FROM search_terms t
    WHERE NOT EXISTS (SELECT 1 FROM fresh f WHERE f.term = t.term)
)
INSERT INTO search_terms (term, document_count)
SELECT term, document_count FROM fresh
ON CONFLICT (term) DO UPDATE SET document_count = EXCLUDED.document_count
WHERE search_terms.document_count <> EXCLUDED.document_count
"""


def _insert_sql(kind: SearchKind, only_release: bool) -> str:
    source = SOURCES[kind]
    where = "x.retired_in_release IS NULL"
    if only_release:
        where = where + " AND " + source.changed
    return (
        "INSERT INTO search_documents (kind, item_id, title, body, sort_order, document) "
        f"SELECT '{kind.value}', x.id, x.title, {source.body}, x.sort_order, {source.document} "
        f"FROM {source.from_sql} WHERE {where}"
    )


async def refresh_search_index(db: AsyncSession, release: int) -> int:
    """Re-index the rows release `release` changed (no commit). Returns how many documents were written."""
    written = 0
    for kind, source in SOURCES.items():
        await db.execute(
            text(
                f"DELETE FROM search_documents WHERE kind = '{kind.value}' "
                f"AND item_id IN (SELECT x.id FROM {source.from_sql} WHERE {source.changed})"
            ),
            {"release": release},
        )
        result = await db.execute(text(_insert_sql(kind, only_release=True)), {"release": release})
        written = written + result.rowcount
    await db.execute(text(REFRESH_TERMS_SQL))
    logger.info("Search index: %s documents refreshed for release %s", written, release)
    return written


async def rebuild_search_index(db: AsyncSession) -> int:
    """Every live catalog row, from scratch (no commit). For a changed recipe or configuration."""
    await db.execute(text("DELETE FROM search_documents"))
    written = 0
    for kind in SOURCES:
        result = await db.execute(text(_insert_sql(kind, only_release=False)))
        written = written + result.rowcount
    await db.execute(text(REFRESH_TERMS_SQL))
    return written
