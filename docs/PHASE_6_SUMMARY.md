# Phase 6 Summary: Search

## Phase Goal

Replace both apps' in-memory `contains` search with **real search on the server**:
- **words, not letters:** "coroutine" finds "Coroutines" (stemming), and "cafe" finds "Café";
- **search as you type:** "corou" already finds Coroutines;
- **better matches first:** a title match ranks above a description match;
- **typo tolerance:** "corutines" is corrected to "coroutines", and the response says so;
- **one answer grouped like the Search screen:** roadmaps, topics, resources, challenges and *my* notes, each with a total, highlighted titles and snippets;
- **only published content** is searchable, and the index follows each release;
- **measured** on a large generated catalog, not guessed.

## What Was Implemented

**Database** (migration `d45f5381a42c`):
- **Extensions:** `unaccent` and `pg_trgm`. Both are "trusted", so the database owner can install them without a superuser.
- **The `devjourney_search` text search configuration:** a copy of `english` (stemming, stopwords) with `unaccent` on words that have non-ASCII letters.
- **`search_documents (kind, item_id)`:** one row per **live** catalog item. It holds the plain `title` and `body` (needed for snippets), the catalog `sort_order` (to break ties), and a weighted `tsvector` with a **GIN** index. The weights:

  | Kind | A | B | C | D |
  | --- | --- | --- | --- | --- |
  | Topic | title | objectives | description | its section's title |
  | Resource | title | source | description | – |
  | Roadmap, challenge | title | – | description | – |

  The migration fills it from the release already published (`BACKFILL_SQL`, a frozen copy of the recipe).
- **`search_terms (term, document_count)`:** the catalog's vocabulary, for "did you mean". It holds every word of 3+ letters, without digits, from live titles and descriptions. A **GiST trigram** index serves nearest-neighbour lookups (`ORDER BY term <-> 'corutines'`).
- **`notes.search_vector`:** a **stored generated column** (title A, content C), recomputed by PostgreSQL on every write, with a partial **GIN** index (`WHERE deleted_at IS NULL`).
- **One recipe for every vector:** `weighted_vector_sql()` builds the expression used by the catalog index, the notes column and the migration. It also turns `/` into a space, so that "async/await" is two words.

**The index follows releases:**
- `publish_content()` calls `refresh_search_index(db, N)` inside the publish transaction.
- It deletes and re-inserts the documents of rows stamped `changed_in_release = N` (Phase 4's stamp), **plus the topics of a section renamed in N** (the one piece of text a document borrows from another row).
- It then recomputes the vocabulary in one statement: delete the words nothing uses any more, then upsert the rest.
- Readers see the old index until COMMIT and the new one together with the new catalog. Drafts are never searchable.
- `rebuild_search_index()` rebuilds everything, for a changed recipe.

**Endpoint** (under `/api/v1`, login required):

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/search?q=&kind=&limit=&offset=` | Five typed groups (`roadmaps`, `topics`, `resources`, `challenges`, `notes`), each `{total, items}`. `kind` searches one group (the others are `null`); offset paging for "See all". Also returns `correctedQuery`, `matchedAllWords` and `catalogRelease` |

- **Each hit** has `title`, `titleParts` and `snippet`: lists of `{text, highlighted}` parts (not character offsets; see Interview Notes).
- **Each kind adds its own fields:**
  - topic: roadmap and section titles, difficulty, minutes;
  - resource: type, url, source, topicId;
  - challenge: difficulty, topicId;
  - roadmap: category;
  - note: topicId, updatedAt.
- **Errors:** 422 for an empty, blank or over-long `q` and for an unknown `kind`; 401 without a token; 429 after 120 searches a minute (`SEARCH_LIMIT_PER_USER_PER_MINUTE`).

**What happens to a query** (`app/domain/search_text.py`, pure, Hypothesis-tested):
1. **Cleaning:** NUL and other control characters, our highlight markers and `/` become spaces.
2. **Prefix:** the **last word** becomes a prefix query (`'corou':*`). Exceptions: a word that ends with a space, `-word`, a word inside an open quote, `or`, a word right after `or`, or a single letter.
3. **Main query:** everything else goes to `websearch_to_tsquery`, which understands `"phrases"`, `-exclusions` and `or`.
4. **Correction:** if nothing is found, each word that is **unknown** gets a correction. A word is known if it is in the vocabulary as typed or finds a document on its own; this stops stemmed forms like "pipeline" being "corrected" to "pipelines".
   - The trigram index gives 10 candidates per unknown word.
   - The **optimal string alignment** distance picks the winner: a swap of two neighbouring letters is ONE edit, so "kotiln" becomes "kotlin".
   - The allowance is 1 typo for 3–5 letters and 2 above (Elasticsearch's `AUTO`). Ties go to the more common word.
5. **Any-word fallback:** if a 2+ word query still finds nothing, the server retries with "any of the words" (`swiftui or pipelines`), more words ranked first, and returns `matchedAllWords: false`. This is skipped for quoted phrases and `-exclusions`, which are deliberate.

**Fixed along the way (a Phase 4 bug found by measuring):**
- **The failure:** publishing a 10,000-topic catalog failed with *"the number of query arguments cannot exceed 32767"*. PostgreSQL numbers bind parameters with 16 bits.
- **Two causes:** the publish upsert sent every row in one multi-row `INSERT` (rows × columns parameters), and `NOT IN (…)` / `IN (…)` lists sent one parameter per id.
- **The fix:** `app/core/sql_lists.py`. `id_in()` / `id_not_in()` send ONE array parameter (`= ANY($1)`, `<> ALL($1)`), and `batches()` splits inserts under the limit.
- **Where it applies:** `_upsert`, the prerequisite sync, the retire step and the `/catalog/changes` edge query.
- **The tests:** a regression test publishes 3,100 topics (34,100 values). It **fails without the fix**.

### Measured

`scripts/measure_search.py` runs against the test database:
- **Catalog:** the real catalog plus generated content, 10,067 topics, 20,024 resources and 2,012 challenges, which makes **32,128 documents**. The text uses the real content's words with a Zipf distribution.
- **Notes:** **220,000 notes**: 2,000 learners with 100 each, plus one power learner with 20,000.
- **Method:** each query runs 20 times through `SearchService`, measured after `VACUUM ANALYZE`.

| What | Median | p95 |
| --- | --- | --- |
| Rare word `coroutines` (1,588 topics, 12 notes) | 9.2 ms | 10.4 ms |
| The most common title word, 9,755 topic matches | 42.8 ms | 43.6 ms |
| Two words | 15.8 ms | 16.4 ms |
| Prefix, 2 letters `st` (6,770 topics) | 28.2 ms | 29.0 ms |
| Prefix, 4 letters `kotl` | 12.7 ms | 13.9 ms |
| Phrase `"structured concurrency"` | 2.4 ms | 3.2 ms |
| Typo `corutines` → corrected and searched again | 9.1 ms | 9.7 ms |
| Nothing found, no correction | 2.2 ms | 3.1 ms |
| One group, page 3 | 19.9 ms | 20.8 ms |
| *The apps' way: `ILIKE '%coroutines%'` on topics only, no ranking* | *25.7 ms* | |

- **Publish, release 1:** 6.0 s, of which **2.2 s builds the index** (32,128 documents + vocabulary).
- **Publish, a one-topic edit:** 4.4 s.
  - The index part is **1 document re-indexed** plus the vocabulary recompute (0.96 s).
  - The rest is Phase 4's upsert comparing every row.
  - On the real catalog, the whole publish takes milliseconds.
- **Sizes:**
  - documents 37 MB, their GIN index 8.3 MB;
  - vocabulary 40 KB, its trigram index 56 KB;
  - notes 258 MB, their GIN index 31 MB.
- **Snapshot build:** 550 ms, once per release.
- **Query counts** (tests): a normal search is **5 queries** (user, rate limit, newest release, catalog, notes). A corrected one is 8: the vocabulary lookup, then the catalog and notes queries again.

**Which index for notes?** EXPLAIN ANALYZE, warm cache, after VACUUM:

| Learner, word | GIN (search_vector) (ours) | No search index | btree_gin GIN (user_id, search_vector) |
| --- | --- | --- | --- |
| 100 notes, common word | 0.024 ms | 0.023 ms | 0.027 ms |
| 20,000 notes, rare word | **0.008 ms** (8 buffers) | 4.99 ms (3,315 buffers) | 0.053 ms (16) |
| 20,000 notes, common word | 6.6 ms | 6.9 ms | **3.3 ms** |

- **The planner chooses by the word:**
  - for a rare word it uses our GIN index;
  - for a common word it uses the per-user index from Phase 2 (`ix_notes_user_live_updated`) and checks each note.
- **btree_gin is not a clear winner,** so we keep the simpler index and one extension fewer.
- **The trap we fell into first:** before VACUUM, the index that took the bulk load looked 19× slower than a freshly built one. That was GIN's **pending list** (`fastupdate`), not the design.

## Backend Concepts Demonstrated

- **Full-text search in PostgreSQL:**
  - `tsvector`, `tsquery`, lexemes, stemming and stopwords;
  - a custom text search configuration with `unaccent`;
  - `setweight` and `ts_rank`;
  - `websearch_to_tsquery` (user syntax), `to_tsquery` with `:*` (prefix) and `plainto_tsquery`;
  - `ts_headline` (snippets).
- **Inverted indexes (GIN)**, how a multi-column GIN differs from a btree, and the GIN pending list and VACUUM.
- **Trigram similarity (pg_trgm)** with a **GiST nearest-neighbour** index (`<->` + `LIMIT`).
- **Edit distance by dynamic programming** (optimal string alignment: Levenshtein plus transpositions).
- **A derived search index** (like Elasticsearch's), kept in step **incrementally** by release stamps, inside the publish transaction; borrowed text and its staleness.
- **Stored generated columns:** an index that code can't forget to update.
- **Window functions** for grouped top-N plus totals in one query (`row_number() OVER (PARTITION BY kind)`, `count(*) OVER (PARTITION BY kind)`).
- **Expensive work only for the page** (rank everything, `ts_headline` 5 rows).
- **Offset vs cursor pagination**, and when offset is the right choice.
- **Privacy in shared features:** suggestions are built from public content only.
- **API design for two native clients:** typed groups instead of a polymorphic list, and highlight parts instead of string offsets.
- **Fuzzing with Hypothesis:** any typed text gets a 200 or a 422, never a 500.
- **PostgreSQL's 32,767 bind-parameter limit:** arrays (`= ANY($1)`) and batching.
- **Measuring honestly:** warm caches, VACUUM, the same data for every variant.

## Data Flow

**`GET /search?q=corutines`** (5 queries, or 8 with a correction):

```
route (q: 1-200 chars, not blank) -> SearchService.search
  1. rate limit: INSERT ... ON CONFLICT count+1, COMMIT            (1 query)
  2. CatalogService.snapshot(): newest release; snapshot in memory   (1 query)
  3. parse_query("corutines")      -> words "", prefix 'corutines':*
  4. catalog query                                                (1 query)
       WITH q AS (websearch_to_tsquery(...) && to_tsquery(...)),
       matches AS (row_number() OVER (PARTITION BY kind ORDER BY ts_rank DESC, sort_order),
                   count(*) OVER (PARTITION BY kind))           <- GIN index finds the rows
       page: rows in [offset, offset+limit] + row 1 of each group (for its total)
       ts_headline(title), ts_headline(body) only for the page
  5. notes query: my notes, same shape                            (1 query)
  6. all totals 0 -> _correct():
       query_words -> ["corutines"]; unknown? (not a term, finds no document)
       10 nearest terms by trigram (GiST)                         (1 query)
       choose_correction: edit distance <= 2 -> "coroutines"
     search again with "coroutines"                               (2 queries)
  7. still 0 and 2+ words -> any_word_query ("a or b") -> search again
  8. hits enriched from the snapshot (section title, url, ...), ids unknown to it skipped
  -> {query, correctedQuery: "coroutines", matchedAllWords: true, catalogRelease, 5 groups}
```

**Publishing release N** (CMS or `import_content`), all in ONE transaction:

```
upsert catalog rows (only real changes stamped N, in batches under 32,767 values)
-> retire missing rows (stamped N)
-> refresh_search_index(N):
     for each kind: DELETE documents of rows stamped N (+ topics of sections stamped N)
                    INSERT documents for those rows still live
     vocabulary: one statement (DELETE unused words; UPSERT the rest, only if the count changed)
-> release row -> COMMIT: catalog and index switch together
```

**A note saved by the app:** `PUT /me/notes/{id}` → `UPDATE notes SET title=…` → PostgreSQL recomputes `search_vector` and updates the GIN index. The next search finds it; no app code is involved.

## Important Files

| File | What it holds |
| --- | --- |
| `app/models/search.py` | `SearchDocument`, `SearchTerm`, the configuration, `weighted_vector_sql()`, extension setup for `create_all` |
| `app/models/learning.py` | `Note.search_vector` (generated column) + `ix_notes_search`, with the measured reasoning |
| `app/services/search_index.py` | `SOURCES` (what each kind indexes), `refresh_search_index`, `rebuild_search_index`, the vocabulary statement |
| `app/services/search_service.py` | The search: SQL with window functions, page-only snippets, correction, any-word fallback, enrichment from the snapshot |
| `app/domain/search_text.py` | Pure query handling: clean, prefix, words, edit distance, correction choice, any-word query, highlight parts |
| `app/schemas/search.py` | `SearchResponse`, `SearchGroup[T]`, the five hit types, `HighlightPart` |
| `app/api/routes/search.py` | `GET /search` and its validation |
| `app/core/sql_lists.py` | `id_in`, `id_not_in`, `batches`: the bind-parameter limit |
| `alembic/versions/…_add_search.py` | Extensions, configuration, tables, generated column, backfill |
| `scripts/measure_search.py` | The big-catalog measurement |
| `tests/test_search.py`, `tests/test_search_text.py` | 29 API tests (incl. a fuzz test) and 15 pure tests (Hypothesis) |

## Important Classes

- **`SearchService`:** one search: rate limit, snapshot, catalog query, notes query, the two fallbacks, response.
- **`Groups`:** totals and items by kind while a search is assembled; `found_anything()` decides the fallbacks.
- **`ParsedQuery`:** `words` (for websearch) and `prefix` (a quoted `'word':*`, or None).
- **`QueryWord`:** a word's position in the original text and its normalized form (so a correction replaces only that word).
- **`Source`** (`search_index.py`): for each kind, where its documents come from, what the snippet shows, how it's weighted, and when it's stale.
- **`SearchDocument` / `SearchTerm`:** the index and the vocabulary.
- **`SearchGroup[T]`:** a generic Pydantic model (`total`, `items: list[T]`) used five times.

## Interview Notes

- **Why not Elasticsearch?** For a catalog of this size, PostgreSQL search costs 2–45 ms on 32,000 documents with 220,000 notes, all in one database. That gives transactional consistency (the index changes in the publish transaction) and nothing new to run or sync. You would move when you need things PostgreSQL does poorly: BM25-quality relevance at scale, facets over millions of rows, language-aware analyzers per field, or search load you want off the primary database. The `search_documents` table is already shaped like an Elasticsearch index, so the move is an export job.
- **`ts_rank` vs BM25:** `ts_rank` counts matches and weights. It has no inverse document frequency, so a common word counts as much as a rare one. That's acceptable when weights do most of the work (title A, description C). Elasticsearch and Lucene use BM25, which has it.
- **Why is the most common word the slowest query?** Ranking must score every match before it can take the top 5. The GIN index finds 9,755 rows quickly, but `ts_rank` reads each one's vector. Fixes, if needed: cap the matches ranked, a RUM index (it stores positions and can return rows already in rank order), or precomputed popularity.
- **Prefix search vs trigram for "as you type":** the prefix `corou:*` uses the same GIN index and ranking. Trigram `ILIKE '%rou%'` matches inside words but can't rank or stem. We use trigrams only where they shine: finding typo candidates in a small vocabulary.
- **Why our own edit distance?** Trigram similarity is great at shortlisting but punishes swapped letters: "kotiln" vs "kotlin" scores 0.27, below `pg_trgm`'s usual 0.3 cut-off. Optimal string alignment counts a swap as one edit. And the ranking key `(distance, -frequency, term)` is deterministic, which a property test checks by shuffling candidates.
- **The privacy bug we avoided:** a vocabulary built from all notes would let anyone discover other people's words through "did you mean". Suggestions come from published content only; notes are only ever searched for their owner.
- **Highlight parts, not offsets:**
  - Kotlin counts string positions in UTF-16 units, Swift in grapheme clusters, Python in code points.
  - An emoji before a match would put offsets in a different place on each platform.
  - A list of `{text, highlighted}` parts renders identically with `AnnotatedString` and `AttributedString`.
- **Incremental indexes go stale through borrowed text:** a topic's document includes its section title, so renaming a section must re-index its topics. A test checks this with `xmin`, the transaction id that last wrote each row: a rename rewrites the section's topics and leaves every other document alone.
- **One GIN index on (user_id, vector)?**
  - A multi-column GIN index is not a composite key: it keeps a separate entry list per column and intersects them.
  - We measured it against a plain GIN index: neither won clearly, so we chose the simpler one.
  - Measure after VACUUM: GIN's pending list makes a freshly loaded index look slow.
- **The 32,767 limit:** an "IN list of ids" works in every test and breaks in production at scale. Send one array (`= ANY($1)`) and batch multi-row inserts.

## Learning Checklist

- [ ] Explain the difference between `to_tsvector('Kotlin Coroutines')` and the original text, and why "coroutine" matches it.
- [ ] Say what `setweight` and `ts_rank` do, and why a title match outranks a description match.
- [ ] Explain why "corou" needs a prefix query and when the last word is *not* treated as one.
- [ ] Describe what a GIN index stores, and why a multi-column GIN isn't a btree composite.
- [ ] Explain how `row_number() OVER (PARTITION BY kind)` returns top-5 per group plus totals in one query.
- [ ] Explain why `ts_headline` runs only for the page, and what that saves.
- [ ] Walk through "did you mean": candidates (GiST `<->`), the edit distance, the typo allowance, ties.
- [ ] Explain why the vocabulary never includes notes.
- [ ] Explain how the index stays in step with releases, and the one case of borrowed text.
- [ ] Explain the 32,767-parameter limit and the two fixes.
- [ ] Read `EXPLAIN (ANALYZE, BUFFERS)` for the notes query and say which index was chosen and why.

## Future Improvements

- **Incremental vocabulary:** recomputing it costs ~1 s per publish at 32,000 documents. Keeping per-term counts with +/− for the changed documents would make it proportional to the change.
- **Popular-word ranking cost:** cap the matches ranked for very common words, or a RUM index, if the 43 ms case matters.
- **Relevance signals beyond text:** boost topics in the learner's active roadmap or not yet done (the Phase 5 graph already knows), or popular resources.
- **Search analytics:** log queries with zero results (anonymized) to find missing content and synonyms.
- **Synonyms:** a thesaurus dictionary ("k8s" → "kubernetes", "db" → "database").
- **Highlighting split words:** "async/await" is found, but `ts_headline` sees the raw slash token and doesn't highlight it.
- **Rate limiting in Redis** instead of a row per minute, if search traffic grows (one INSERT per search today).
- **A roadmap filter** (`roadmapId=`) for "search in this roadmap", if the apps add it.
