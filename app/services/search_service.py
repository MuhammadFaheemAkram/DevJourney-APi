"""
SearchService: GET /search (Phase 6).

    1. rate limit (search runs on every pause in typing)
    2. the catalog snapshot (in memory: titles, sections, links for the hits)
    3. catalog query: the matches of each kind, ranked, ONE page per kind  (1 SQL)
    4. notes query: MY matching notes, ranked                             (1 SQL)
    5. nothing found? "did you mean": correct the misspelled words with the
       vocabulary (1 SQL) and search again (steps 3-4)
    6. still nothing, with 2+ words? Match ANY of the words ("rag or
       pipeline"), more words ranked first, and say so (matchedAllWords false)

RANKING, THEN A PAGE, THEN SNIPPETS: THE ORDER MATTERS
------------------------------------------------------
    matches   every document that matches (GIN index), with
              row_number() OVER (PARTITION BY kind ORDER BY ts_rank DESC)  its place in its group
              count(*)     OVER (PARTITION BY kind)                        the group's total
    page      only the rows whose place is in the requested page
    snippets  ts_headline() ONLY for those rows

ts_headline re-reads and re-parses the original text: the most expensive
step by far. Computing it for 5 rows per group instead of every match is
what keeps a common word ("state": hundreds of matches on a big catalog)
fast. One query returns every group's page AND total: window functions
compute a per-group number without a GROUP BY that would collapse the rows.

OFFSET PAGINATION, ON PURPOSE (notes used a cursor, Phase 2)
"See all topics" pages with ?kind=TOPIC&offset=20. A cursor was right for
notes: a list ordered by time, where rows arrive between page loads.
Search results are ordered by a SCORE computed for this query, the user
rarely goes past page 2, and ranking already scores every match, so
OFFSET skips nothing expensive. Google paginates search with offsets too.
"""

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import Limit, RateLimiter
from app.domain.search_text import (
    HIGHLIGHT_START,
    HIGHLIGHT_STOP,
    ParsedQuery,
    any_word_query,
    apply_corrections,
    choose_correction,
    highlight_parts,
    parse_query,
    query_words,
)
from app.models import SearchKind, User
from app.models.search import SEARCH_CONFIG
from app.schemas.search import (
    ChallengeHit,
    HighlightPart,
    NoteHit,
    ResourceHit,
    RoadmapHit,
    SearchGroup,
    SearchResponse,
    TopicHit,
)
from app.services.catalog_service import CatalogService, CatalogSnapshot

logger = logging.getLogger(__name__)

GROUPED_LIMIT = 5  # per group, when every group is searched (the Search screen)
SINGLE_KIND_LIMIT = 20  # one group ("See all")
MAX_LIMIT = 50
MAX_OFFSET = 500
CANDIDATES_PER_WORD = 10

CATALOG_KINDS = (SearchKind.ROADMAP, SearchKind.TOPIC, SearchKind.RESOURCE, SearchKind.CHALLENGE)

TITLE_OPTIONS = f"HighlightAll=true, StartSel={HIGHLIGHT_START}, StopSel={HIGHLIGHT_STOP}"
SNIPPET_OPTIONS = (
    f'MaxFragments=2, MaxWords=18, MinWords=8, ShortWord=2, FragmentDelimiter=" … ", '
    f"StartSel={HIGHLIGHT_START}, StopSel={HIGHLIGHT_STOP}"
)


def search_limit() -> Limit:
    return Limit("search:user", settings.search_limit_per_user_per_minute)


def tsquery_sql(parsed: ParsedQuery) -> str:
    """The query as SQL, with bind parameters only (the user's text never becomes SQL)."""
    words = f"websearch_to_tsquery('{SEARCH_CONFIG}', :words)"
    if parsed.prefix is None:
        return words
    return f"{words} && to_tsquery('{SEARCH_CONFIG}', :prefix)"


def query_params(parsed: ParsedQuery) -> dict:
    params = {"words": parsed.words}
    if parsed.prefix is not None:
        params["prefix"] = parsed.prefix
    return params


def catalog_sql(parsed: ParsedQuery) -> str:
    # The row at position 1 of each group always comes back (in_page false
    # when it's not on the page): it carries the group's total even when the
    # page is past the end.
    return f"""
WITH q AS (SELECT {tsquery_sql(parsed)} AS query),
matches AS (
    SELECT d.kind, d.item_id,
           row_number() OVER (PARTITION BY d.kind
                              ORDER BY ts_rank(d.document, q.query) DESC, d.sort_order, d.item_id) AS position,
           count(*) OVER (PARTITION BY d.kind) AS total
    FROM search_documents d, q
    WHERE d.document @@ q.query AND CAST(d.kind AS text) = ANY(CAST(:kinds AS text[]))
),
page AS (
    SELECT m.*, m.position > :offset AND m.position <= :offset + :limit AS in_page
    FROM matches m
    WHERE (m.position > :offset AND m.position <= :offset + :limit) OR m.position = 1
)
SELECT p.kind, p.item_id, p.total, p.in_page,
       CASE WHEN p.in_page THEN ts_headline('{SEARCH_CONFIG}', d.title, q.query, :title_options) END AS title,
       CASE WHEN p.in_page THEN ts_headline('{SEARCH_CONFIG}', d.body, q.query, :snippet_options) END AS snippet
FROM page p
JOIN search_documents d ON d.kind = p.kind AND d.item_id = p.item_id
CROSS JOIN q
ORDER BY p.kind, p.position
"""


def notes_sql(parsed: ParsedQuery) -> str:
    # PostgreSQL picks the index by how rare the word is: the GIN index on
    # search_vector, or my notes by user_id (app/models/learning.py, measured).
    return f"""
WITH q AS (SELECT {tsquery_sql(parsed)} AS query),
matches AS (
    SELECT n.id,
           row_number() OVER (ORDER BY ts_rank(n.search_vector, q.query) DESC, n.updated_at DESC, n.id) AS position,
           count(*) OVER () AS total
    FROM notes n, q
    WHERE n.user_id = :user_id AND n.deleted_at IS NULL AND n.search_vector @@ q.query
),
page AS (
    SELECT m.*, m.position > :offset AND m.position <= :offset + :limit AS in_page
    FROM matches m
    WHERE (m.position > :offset AND m.position <= :offset + :limit) OR m.position = 1
)
SELECT n.id, n.title, n.topic_id, n.updated_at, p.total, p.in_page,
       CASE WHEN p.in_page THEN ts_headline('{SEARCH_CONFIG}', n.title, q.query, :title_options) END AS title_marked,
       CASE WHEN p.in_page THEN ts_headline('{SEARCH_CONFIG}', n.content, q.query, :snippet_options) END AS snippet
FROM page p
JOIN notes n ON n.id = p.id
CROSS JOIN q
ORDER BY p.position
"""


# For each UNKNOWN word, its 10 nearest terms (GiST KNN on trigrams).
# Known = in the vocabulary as typed, OR finds a document on its own:
# "pipeline" isn't in the vocabulary ("pipelines" is), but stemming makes
# them the same word, so it must not be "corrected" to "pipelines".
CANDIDATES_SQL = f"""
SELECT w.word, c.term, c.document_count
FROM unnest(CAST(:words AS text[])) AS w(word)
CROSS JOIN LATERAL (
    SELECT t.term, t.document_count
    FROM search_terms t
    ORDER BY t.term <-> w.word
    LIMIT :per_word
) c
WHERE NOT EXISTS (SELECT 1 FROM search_terms known WHERE known.term = w.word)
  AND NOT EXISTS (SELECT 1 FROM search_documents d
                  WHERE d.document @@ plainto_tsquery('{SEARCH_CONFIG}', w.word))
"""


def parts(marked: str | None) -> list[HighlightPart]:
    result = []
    for part_text, highlighted in highlight_parts(marked):
        result.append(HighlightPart(text=part_text, highlighted=highlighted))
    return result


@dataclass
class Groups:
    """Search results by kind, before they become the response."""

    totals: dict[SearchKind, int] = field(default_factory=dict)
    items: dict[SearchKind, list] = field(default_factory=dict)

    def found_anything(self) -> bool:
        for total in self.totals.values():
            if total > 0:
                return True
        return False


class SearchService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def search(self, query: str, kind: SearchKind | None, limit: int | None, offset: int) -> SearchResponse:
        await RateLimiter(self.db).hit(search_limit(), str(self.user_id))
        snapshot = await CatalogService(self.db).snapshot()

        kinds = list(SearchKind) if kind is None else [kind]
        if limit is None:
            limit = GROUPED_LIMIT if kind is None else SINGLE_KIND_LIMIT

        # The fallbacks decide on the TOTALS, which every page knows (even
        # past the end), so "See all" page 2 of a corrected search stays corrected.
        groups = await self._run(query, kinds, limit, offset, snapshot)
        corrected = None
        corrected_query = None
        matched_all_words = True
        if not groups.found_anything():
            corrected = await self._correct(query)
            if corrected is not None:
                retry = await self._run(corrected, kinds, limit, offset, snapshot)
                if retry.found_anything():
                    groups = retry
                    corrected_query = corrected
        if not groups.found_anything():
            any_word = any_word_query(corrected or query)
            if any_word is not None:
                retry = await self._run(any_word, kinds, limit, offset, snapshot)
                if retry.found_anything():
                    groups = retry
                    matched_all_words = False
                    corrected_query = corrected  # may be None: then only the "any word" part applies

        def group(group_kind: SearchKind):
            if group_kind not in kinds:
                return None
            return SearchGroup(total=groups.totals.get(group_kind, 0), items=groups.items.get(group_kind, []))

        return SearchResponse(
            query=query,
            corrected_query=corrected_query,
            matched_all_words=matched_all_words,
            catalog_release=snapshot.release,
            roadmaps=group(SearchKind.ROADMAP),
            topics=group(SearchKind.TOPIC),
            resources=group(SearchKind.RESOURCE),
            challenges=group(SearchKind.CHALLENGE),
            notes=group(SearchKind.NOTE),
        )

    # ------------------------------------------------------------------ the queries

    async def _run(
        self, query: str, kinds: list[SearchKind], limit: int, offset: int, snapshot: CatalogSnapshot
    ) -> Groups:
        groups = Groups()
        parsed = parse_query(query)
        if parsed.is_blank():
            return groups  # only punctuation: nothing to look for (and no SQL)
        params = query_params(parsed)
        params.update(
            {"limit": limit, "offset": offset, "title_options": TITLE_OPTIONS, "snippet_options": SNIPPET_OPTIONS}
        )

        catalog_kinds = []
        for kind in kinds:
            if kind in CATALOG_KINDS:
                catalog_kinds.append(kind.value)
        if catalog_kinds:
            rows = await self.db.execute(text(catalog_sql(parsed)), {**params, "kinds": catalog_kinds})
            for row in rows:
                kind = SearchKind(row.kind)
                groups.totals[kind] = row.total
                if row.in_page:
                    hit = self._catalog_hit(kind, row, snapshot)
                    if hit is not None:
                        groups.items.setdefault(kind, []).append(hit)

        if SearchKind.NOTE in kinds:
            rows = await self.db.execute(text(notes_sql(parsed)), {**params, "user_id": self.user_id})
            for row in rows:
                groups.totals[SearchKind.NOTE] = row.total
                if row.in_page:
                    groups.items.setdefault(SearchKind.NOTE, []).append(
                        NoteHit(
                            id=row.id,
                            title=row.title,
                            title_parts=parts(row.title_marked),
                            snippet=parts(row.snippet),
                            topic_id=row.topic_id,
                            updated_at=row.updated_at,
                        )
                    )
        await self.db.rollback()  # read-only: end the transaction, free the connection
        return groups

    def _catalog_hit(self, kind: SearchKind, row, snapshot: CatalogSnapshot):
        """
        The index gives ids, ranks and highlights; the in-memory snapshot gives
        everything else. A publish can land between the snapshot and the
        query, so an id the snapshot doesn't know is skipped (it shows up on
        the next search, once the snapshot is rebuilt).
        """
        common = {"title_parts": parts(row.title), "snippet": parts(row.snippet)}
        if kind == SearchKind.ROADMAP:
            roadmap = snapshot.roadmaps_by_id.get(row.item_id)
            if roadmap is None:
                return None
            return RoadmapHit(id=roadmap.id, title=roadmap.title, category=roadmap.category, **common)
        if kind == SearchKind.TOPIC:
            topic = snapshot.topics_by_id.get(row.item_id)
            if topic is None:
                return None
            return TopicHit(
                id=topic.id,
                title=topic.title,
                roadmap_id=topic.roadmap_id,
                roadmap_title=topic.roadmap_title,
                section_title=topic.section_title,
                difficulty=topic.difficulty,
                estimated_minutes=topic.estimated_minutes,
                **common,
            )
        if kind == SearchKind.RESOURCE:
            resource = snapshot.resources_by_id.get(row.item_id)
            if resource is None:
                return None
            return ResourceHit(
                id=resource.id,
                title=resource.title,
                topic_id=resource.topic_id,
                type=resource.type,
                url=resource.url,
                source=resource.source,
                **common,
            )
        challenge = snapshot.challenges_by_id.get(row.item_id)
        if challenge is None:
            return None
        return ChallengeHit(
            id=challenge.id,
            title=challenge.title,
            topic_id=challenge.topic_id,
            difficulty=challenge.difficulty,
            **common,
        )

    async def _correct(self, query: str) -> str | None:
        """
        "kotiln corutines" -> "kotlin coroutines", or None when no word needs
        (or has) a correction. Only words the vocabulary doesn't know are
        changed, each to its closest term (app/domain/search_text.py).
        """
        words = []
        for word in query_words(query):
            if word.correctable():
                words.append(word)
        if not words:
            return None
        unique = sorted({word.normalized for word in words})
        rows = await self.db.execute(text(CANDIDATES_SQL), {"words": unique, "per_word": CANDIDATES_PER_WORD})
        candidates: dict[str, list[tuple[str, int]]] = {}
        for row in rows:
            candidates.setdefault(row.word, []).append((row.term, row.document_count))
        await self.db.rollback()

        corrections = {}
        for word in words:
            replacement = choose_correction(word.normalized, candidates.get(word.normalized, []))
            if replacement is not None:
                corrections[word.start] = (word.end, replacement)
        if not corrections:
            return None
        return apply_corrections(query, corrections)
