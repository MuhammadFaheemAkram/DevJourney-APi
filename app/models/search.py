"""
THE SEARCH INDEX (Phase 6): PostgreSQL full-text search, no extra server.

    search_documents   one row per LIVE catalog item (roadmap, topic,
                       resource, challenge): its text, pre-processed into a
                       weighted `tsvector`. Rebuilt for the rows a release
                       changed, inside the publish transaction
                       (app/services/search_index.py).
    search_terms       the catalog's vocabulary (every word of the live catalog),
                       for "did you mean ...?" (trigram similarity).
    notes.search_vector  a GENERATED column on the learner's notes
                       (app/models/learning.py): always up to date.

FULL-TEXT SEARCH IN 30 SECONDS
------------------------------
`LIKE '%coroutine%'` (what both apps did in memory) reads every row, finds
"coroutine" but not "Coroutines", and knows no "better" match. Full-text
search works on LEXEMES, normalized words:

    to_tsvector('Kotlin Coroutines and Flows')  ->  'corout':2 'flow':4 'kotlin':1
          (lower-cased, "and" dropped as a stopword, words STEMMED, positions kept)
    websearch_to_tsquery('coroutine flow')      ->  'corout' & 'flow'
    document @@ query                           ->  true

A GIN index (an "inverted index": lexeme -> the rows that contain it, the
same idea as a book's index) finds the matching rows without reading the
others, and ts_rank() orders them.

WEIGHTS: A TITLE MATCH BEATS A DESCRIPTION MATCH
setweight() labels each part of the document A, B, C or D, and ts_rank
counts an A match 1.0, B 0.4, C 0.2 (PostgreSQL's defaults):
    topics      title A, objectives B, description C, its section's title D
    resources   title A, source B ("Android Developers"), description C
    roadmaps, challenges, notes   title A, description/content C

OUR TEXT SEARCH CONFIGURATION: devjourney_search
A "configuration" says how text becomes lexemes. Ours is English (stemming,
stopwords) plus `unaccent` on words with non-ASCII letters, so "café"
matches "cafe". Created by the migration (and by create_all in the tests,
see the event at the bottom).

WHY A SEPARATE TABLE FOR THE CATALOG, BUT A COLUMN ON NOTES?
    catalog: changes ONLY at publish, and must show ONLY published content.
             One table for all four kinds = one GIN index and one ranked
             query, refreshed in the publish transaction (learners never
             see a half-built index, and drafts are never searchable).
             It is a DERIVED copy, like an Elasticsearch index: it can be
             thrown away and rebuilt from the catalog at any time.
    notes:   written all day by each learner, searchable at once. A STORED
             GENERATED column is recomputed by PostgreSQL on every write:
             no code can forget to update it.
(docs/PHASE_6_SUMMARY.md compares the two.)

`item_id` has no foreign key: it points at a different table depending on
`kind` (polymorphic, like Android's bookmarks). Phase 2 refused that design
for bookmarks, which are SOURCE data. Here it's fine: an index row that
points at nothing is simply rebuilt, nobody's data is lost.
"""

from sqlalchemy import DDL, Enum, Index, Integer, String, Text, event
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import SearchKind

SEARCH_CONFIG = "devjourney_search"


def weighted_vector_sql(column_sql: str, weight: str) -> str:
    """
    SQL that turns one text column into a weighted tsvector, the ONE recipe
    used by the catalog index, the notes column and the migration:

        setweight(to_tsvector('devjourney_search', translate(coalesce(title, ''), '/', ' ')), 'A')

    translate('/', ' '): PostgreSQL's parser reads "async/await" as ONE
    file-path token, so "async" alone would never find it. The query side
    does the same (app/domain/search_text.py).
    """
    return f"setweight(to_tsvector('{SEARCH_CONFIG}', translate(coalesce({column_sql}, ''), '/', ' ')), '{weight}')"


# Extensions (both "trusted": the database owner may install them, no superuser):
#   unaccent   "café" -> "cafe"
#   pg_trgm    trigram similarity, for "did you mean"
SEARCH_SETUP_SQL = [
    "CREATE EXTENSION IF NOT EXISTS unaccent",
    "CREATE EXTENSION IF NOT EXISTS pg_trgm",
    f"""
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_ts_config WHERE cfgname = '{SEARCH_CONFIG}') THEN
            CREATE TEXT SEARCH CONFIGURATION {SEARCH_CONFIG} (COPY = english);
            ALTER TEXT SEARCH CONFIGURATION {SEARCH_CONFIG}
                ALTER MAPPING FOR hword, hword_part, word WITH unaccent, english_stem;
        END IF;
    END
    $$
    """,
]


class SearchDocument(Base):
    """
    One searchable catalog item.

        kind, item_id   what it is ("TOPIC", "android-room")
        title, body     the plain text, kept for ts_headline() (highlighted
                        snippets need the original words, not lexemes)
        sort_order      the catalog order: breaks ties between equal ranks
        document        the weighted tsvector (GIN-indexed)
    """

    __tablename__ = "search_documents"
    __table_args__ = (Index("ix_search_documents_document", "document", postgresql_using="gin"),)

    # One enum for the API and this table; NOTE is never stored here (notes have their own column).
    kind: Mapped[SearchKind] = mapped_column(Enum(SearchKind, name="search_kind"), primary_key=True)
    item_id: Mapped[str] = mapped_column(String(60), primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer)
    document: Mapped[str] = mapped_column(TSVECTOR)


class SearchTerm(Base):
    """
    THE VOCABULARY for "did you mean": every word (3+ letters, no digits) of
    every published title and description, with how many documents use it.
    Stopwords ("the") stay in it on purpose: a known word is never "corrected".

    ONLY PUBLISHED CATALOG WORDS, NEVER NOTES. A suggestion built from all
    learners' notes would leak them: type "omars-secret-proj" and be asked
    "did you mean omars-secret-project?". Notes are still SEARCHED with the
    corrected query; they just never feed the suggestions.

    A GiST trigram index answers "the words closest to 'corutines'" with
    ORDER BY term <-> 'corutines' LIMIT 10 (a nearest-neighbour scan, no
    full read). GIN trigram indexes can filter (%) but can't ORDER BY distance.
    """

    __tablename__ = "search_terms"
    __table_args__ = (
        Index("ix_search_terms_term_trgm", "term", postgresql_using="gist", postgresql_ops={"term": "gist_trgm_ops"}),
    )

    term: Mapped[str] = mapped_column(String(60), primary_key=True)
    document_count: Mapped[int] = mapped_column(Integer)


# The tests build their tables with Base.metadata.create_all() (no Alembic).
# The notes' generated column needs the configuration to exist first, so
# create_all runs the setup SQL before the first table. Idempotent. One DDL
# per statement: asyncpg sends each as a prepared statement (one command).
for _statement in SEARCH_SETUP_SQL:
    event.listen(Base.metadata, "before_create", DDL(_statement))
