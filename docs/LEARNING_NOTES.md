# DevJourney API: Learning Notes

One page per idea, added phase by phase. The phase summaries tell the story; this file is for revision.

---

## Phase 1: Foundation, Accounts and the Published Catalog

### Catalog vs personal state
- **Catalog:** content written by editors, the same for every learner (roadmaps, sections, topics, resources, challenges).
- **Personal state:** rows owned by one learner (progress, bookmarks, notes), pointing at catalog ids.
- Never put personal fields on catalog rows. Both apps did (`isCompleted` on topics), which is why Android's Refresh wiped progress.
- Android analogy: catalog = a Play Store listing; personal state = your purchases.

### Content as code
- The catalog's source is YAML in git: diffs, review and history for free.
- Pydantic with `extra="forbid"` turns a typo'd key into an error instead of a silently ignored field.
- Collect problems in a list and raise once at the end, so an editor fixes everything in one pass.

### Idempotent publish
- Fingerprint = SHA-256 of the normalized content (parsed and re-dumped as sorted JSON, so formatting doesn't matter).
- Same fingerprint as the newest release → do nothing. Running the import twice is safe.

### Upsert
```sql
INSERT INTO topics (id, title, ...) VALUES (...)
ON CONFLICT (id) DO UPDATE SET title = excluded.title, ...
```
`excluded` = the row we tried to insert. One statement per table, whatever the mix of new and existing rows.

### One transaction = an atomic release
- PostgreSQL MVCC: a reader sees the last committed version of each row.
- So readers see the whole old catalog or the whole new one, never half.
- Delete children before parents (resources → topics → sections → roadmaps) to respect foreign keys.

### Advisory locks
- `SELECT pg_advisory_xact_lock(4242)`: a named lock that only means something to our code. Released at COMMIT/ROLLBACK.
- Use it to serialize a job (the import) without locking tables readers need.
- Android analogy: a `Mutex` shared by every process that talks to the database.

### Composite and deferred foreign keys
- `FOREIGN KEY (section_id, roadmap_id) REFERENCES sections (id, roadmap_id)` needs `UNIQUE (id, roadmap_id)` on sections.
- It makes a duplicated column (`topics.roadmap_id`) safe: it can't disagree with the section's roadmap.
- `DEFERRABLE INITIALLY DEFERRED`: checked at COMMIT, not per statement. Needed when a valid change takes several statements (moving a section, then its topics).

### PostgreSQL arrays
- `objectives TEXT[]` + `CHECK (cardinality(objectives) BETWEEN 1 AND 6)`.
- Good for a short, ordered list always read with its parent. Use a table when you need to query, join or reference the items.

### HTTP caching
- `ETag: "catalog-r1-f1"`: an opaque version label. Strong (no `W/`) = byte-identical body.
- Client sends `If-None-Match: "catalog-r1-f1"` → `304 Not Modified`, no body, same `ETag` and `Cache-Control` repeated.
- `If-None-Match` uses **weak comparison**: `W/"x"` matches `"x"`; `*` matches anything; a list matches if any tag does.
- `Cache-Control: public, max-age=300`: any cache (CDN, proxy) may store it for 5 minutes.
- Answer 404 **before** 304: an unknown id must not be "not modified".

### Caches keyed by version
- Key = release number → when content changes, the key changes. No invalidation code, no stale reads.
- Build under an `asyncio.Lock`, and check again after acquiring it (double-checked), so 100 requests at once build it once.
- Build inside `REPEATABLE READ` so all table reads see one moment.
- Pre-serialize the hottest response to bytes once.

### Measuring instead of guessing
- A SQLAlchemy event listener counts statements per request in tests: 6 to build a snapshot, then 1.

### PATCH with "absent" vs "null"
- `model.model_fields_set` = the fields the client actually sent.
- Absent → keep. `null` → clear (only where clearing makes sense, like `selectedRoadmapId`); otherwise 422.

### Time: wall clock + zone
- Store "remind me at 20:30" as a `TIME` plus the user's IANA zone (`Asia/Karachi`), not a UTC instant.
- The UTC instant is derived when needed, so DST changes don't move the reminder.
- Which settings go on the server: what the server uses or what should follow you to other devices. Theme stays on the device.

### Race on sign-up
- "Is the email free?" then INSERT is a check-then-act race. The UNIQUE index is the real guard; catch its `IntegrityError` and return `409 EMAIL_TAKEN`.

---

## Phase 2: Personal Learning State

### Last write wins (LWW)
- Each row stores WHEN its value was decided on the client (`changed_at`, notes' `updated_at`).
- A write applies only if `occurredAt > changed_at`. Equal = the same request again = no-op.
- A stale write gets 200 with the CURRENT state; the app stores what it gets back.

### Tombstones
- Uncompleting keeps the row (`completed_at NULL`, `changed_at = when`). Deleting a note sets `deleted_at` (and `updated_at`).
- Without the row, a late, older "completed" or edit would recreate the value.

### Idempotent writes for an offline outbox
- PUT the whole new state, never "toggle" or "+1".
- Client-generated UUIDs for creates (a retried POST would duplicate).
- Sets: `INSERT … ON CONFLICT DO NOTHING` to add, `DELETE` to remove.

### Insert, else lock
```sql
INSERT INTO topic_progress (...) VALUES (...) ON CONFLICT DO NOTHING RETURNING *;
-- nothing returned? the row exists:
SELECT * FROM topic_progress WHERE user_id = $1 AND topic_id = $2 FOR UPDATE;
```
- The conflicting INSERT waits for the first transaction's commit instead of failing.
- `FOR UPDATE` makes read-compare-write one-at-a-time per row.
- SQLAlchemy: `.execution_options(populate_existing=True)` refreshes an object already in the session with the locked values.

### Deadlocks
- Two transactions each hold a lock the other wants → PostgreSQL kills one (`deadlock detected`).
- Fix: everyone locks rows in the same order (we sort by topic id). Proven by removing the sort: the test deadlocks.

### All-or-nothing batch
- Check every item first (ids, times), then write, then ONE commit. Any error → nothing saved.

### State table + event log
- State = what's true now (fast reads). Events = what happened (streaks, analytics, audits). Write both in the same transaction.
- Only real changes become events.
- `local_date` = the calendar day in the learner's zone at that moment, stored once.

### Trusting client clocks
- Future → clamp to now (the action happened; refusing would block the outbox).
- More than 30 days old → refuse, but only where it changes history (progress, challenges).
- `AwareDatetime` refuses times without a zone.

### Foreign keys: polymorphic vs per-type tables
- `(target_id, target_type)` can't have a foreign key. One table per target type can.
- ON DELETE: CASCADE leftovers nobody needs (bookmarks); RESTRICT the user's history and writing.

### Keyset pagination
- `ORDER BY updated_at DESC, id DESC` + `WHERE (updated_at, id) < (:u, :id)`; `id` breaks ties.
- Fetch `limit + 1` to know if there is a next page.
- Partial index: `(user_id, updated_at DESC, id DESC) WHERE deleted_at IS NULL`.
- The cursor is opaque to the client (base64); a bad one is a 422.

### N+1
- Per-item queries inside a loop grow with the list. Load everything once (catalog from memory + one `UNION ALL` for my state), then merge with dictionaries.
- Prove it with a query counter: the count must not change with the data size.

### Private responses
- `Cache-Control: private, no-store` on everything personal; `public` only for the catalog.

### ROLLBACK expires objects
- After `rollback()`, every loaded ORM object is expired; touching an attribute triggers a hidden query → `MissingGreenlet` in async code.
- Copy what you need (ids) before anything that may roll back.

---

## Phase 3: Goals, Streaks, Dashboard and Analytics

### Lazy rollover (no midnight job)
- Compute the current period from now + the user's zone on every read.
- Store manual counts PER PERIOD; a new period has no row = 0. Automatic goals store nothing: they're computed from the history.
- No cron, no missed runs, no "midnight" in 24 zones, and old periods stay as history.

### Half-open ranges
- `[start, end)`: `start <= day < end`. The end is the next period's start.
- Show people the inclusive last day (`end - 1 day`) only in the response.

### Weeks and months
- ISO weeks start on Monday: `monday = day - timedelta(days=day.weekday())`.
- Next month: watch December → January of the next year.

### Gaps and islands
```sql
SELECT MIN(d), MAX(d), COUNT(*)
FROM (SELECT d, d - CAST(ROW_NUMBER() OVER (ORDER BY d) AS integer) AS island FROM days) t
GROUP BY island;
```
- Consecutive dates share the same `d - row_number`; a gap changes it.
- Current streak: the newest run, if it ends today or yesterday (today's grace).

### History rules for numbers
- A completion counts on its day even if undone later (you did learn it).
- Each topic counts once per window (distinct), but each day you learned is a learning day.

### Idempotent counters
- PUT the absolute count for a period, never "+1". Retries can't double count.
- The client's `occurredAt` picks the period (a late sync still lands on the right day).
- Put every dimension that changes meaning in the key: `(goal, period, period_start)`.

### Filling empty days
```sql
SELECT d.day, COUNT(e.*) FROM generate_series(:start, :last, interval '1 day') AS d(day)
LEFT JOIN events e ON e.local_date = d.day GROUP BY d.day ORDER BY d.day;
```
- `COUNT(CASE WHEN kind = 'X' THEN 1 END)` counts one kind of row; `COALESCE(SUM(...), 0)` for empty days.

### Fixed query counts for lists
- Load every goal, every count they need, every completion since the earliest start: 3 queries. Then assign in Python.
- Measure: dashboard 11, analytics 10, goals 5, whatever the data size.

### Calendar vs rolling windows
- Calendar (this week, this month) start on a boundary and fill up. Rolling (last 7 days) always cover N days.

## Phase 4: Content Management and Releases (the CMS)

### If-Match: no lost updates
- Every editable row has a `version`; the ETag is `"v{version}"`.
- Update: `If-Match: "v3"`. The version is still 3 → save as 4. It is 4 already → **412** (reload, re-apply, retry).
- Create: `If-None-Match: *` → 412 if it already exists.
- No header → **428 Precondition Required**: never let a client skip the check by accident.
- Optimistic: no lock is held while a person edits; conflicts are found at save time.
- Last write wins (Momentum, Phase 2 here) suits ONE person's data on several phones. If-Match suits SHARED data edited by several people.

### One lock order
- Every CMS write takes the same advisory lock first (`pg_advisory_xact_lock(4242)`), then the workspace row.
- Same order everywhere = no deadlocks. One lock = the revision counter has no races.
- `pg_advisory_xact_lock` is re-entrant within a transaction and released at COMMIT/ROLLBACK.

### Reviews pinned to a revision
- The draft has a `revision` (+1 on any change). A review stores the revision it was submitted at.
- Approve and publish check "still the same revision?" → else 409 `REVIEW_STALE`.
- What's published == what was reviewed. Four eyes: approver != submitter (403).

### Retire, don't delete
- Shared rows that users' data points at: set `retired_in_release = N`, keep the row.
- Reads filter `retired_in_release IS NULL`. Foreign keys from history stay valid.
- Clean up only what makes no sense any more (bookmarks), in the same transaction.
- A retired id that comes back is un-retired by the upsert.

### Conditional upsert
```sql
INSERT INTO topics (...) VALUES (...)
ON CONFLICT (id) DO UPDATE SET title = excluded.title, ..., changed_in_release = 7
WHERE topics.title IS DISTINCT FROM excluded.title OR ...;
```
- Unchanged rows are skipped: `rowcount` = rows really changed.
- `IS DISTINCT FROM` treats NULL vs value as different (`!=` gives NULL, which is "not true").

### Deltas
- Stamp each row with the release that last changed it (`changed_in_release`, indexed).
- `?since=N` → `WHERE changed_in_release > N`: live rows = upserts, retired rows = removals (tombstones in the same table).
- `since` newer than the server → 409 `CATALOG_RESYNC` (download everything).
- Read the release number and the rows in ONE REPEATABLE READ transaction.
- Cache the answer per `(newest, since)`: it can never change.

### Audit log
- Add the audit row to the SAME session as the change: both commit or neither.
- Append-only; before/after as JSONB; the request id links it to the logs.
- Production: `REVOKE UPDATE, DELETE ON audit_log FROM app_user`.

### Roles as dependencies
```python
def require_role(minimum):
    async def check(user: CurrentUser) -> User:
        if RANK[user.role] < RANK[minimum]: raise ForbiddenError(...)
        return user
    return check
EditorUser = Annotated[User, Depends(require_role(UserRole.EDITOR))]
```
- The first admin comes from a script with database access (`scripts/set_role.py`), never from the API.
- An admin can't change their own role (no locking out the last admin).

### JSONB vs typed tables
- Draft: read whole, validated by Pydantic, never queried by field → one generic JSONB table.
- Published catalog: queried, joined, indexed → real columns.

### Migrations: NOT NULL on existing rows
- Add nullable → `UPDATE` a safe value → `ALTER … SET NOT NULL`.
- Pick the safe side: "changed in the newest release" over-reports and never misses a change.
- `op.add_column` doesn't create an ENUM type: create it first, then use `create_type=False`. Downgrade: `DROP TYPE`.
- `alembic downgrade -1` goes back ONE revision from the CURRENT one: after a failed upgrade, that's the PREVIOUS phase's migration. Check `alembic current` first.

### Positional order ripples
- `sort_order` = position in the whole roadmap → inserting one topic re-numbers every later one, and each is a real change in the delta.
- Fixes: gaps (10, 20, 30) or fractional keys ("a", "am", "b"): an insert touches one row.

## Phase 5: The Learning Graph and Spaced Review

### A graph in tables
- Edges in their own table: `topic_prerequisites(topic_id, prerequisite_id)`, composite PK (no duplicate edge), `CHECK (topic_id <> prerequisite_id)`.
- One index per direction: the PK starts with `topic_id` ("what does X need?"); a second index on `prerequisite_id` ("what does X unlock?").
- Load all edges once per release into two dicts (`prerequisites`, `dependents`): every graph question after that is Python, no SQL.

### Kahn's algorithm
- In-degree = prerequisites still waiting. Queue the zeros; take one, append it, decrement its dependents; repeat.
- Everything came out → valid order. Something left → a cycle (or stuck behind one).
- To SHOW the cycle: from a stuck node, keep following a stuck prerequisite until a node repeats.
- Heap instead of queue (keyed by file position) → a **stable** topological sort: the valid order closest to the editors' order.
- Android: Gradle builds modules exactly like this; a dependency cycle is a build error.

### The same rule in three places
- Content check (CI / `--check`), CMS save (instant 422 with the loop), recursive CTE at publish (catches anything that bypassed both).
```sql
WITH RECURSIVE walk(start_id, topic_id) AS (...)
CYCLE topic_id SET is_cycle USING path
SELECT ... WHERE is_cycle LIMIT 1
```
- `CYCLE … SET … USING path` (PostgreSQL 14+): stops the recursion on a repeat and hands you the path.

### Derived state
- DONE / READY / LOCKED = f(graph, my completions). Compute it per request; never store it (nothing to update on publish or completion).
- `lockedBy` = DIRECT prerequisites not done. The chain explains itself one level at a time.
- Soft locks: advice, not refusal (offline writes must never bounce; people learn elsewhere too).

### Explainable ranking
- Integer points per rule + a `reasons` list. Ties → path order, via a STABLE `sorted()`.
- Easy to test ("Null Safety scores 70"), easy to change, easy for the app to explain.

### Spaced repetition
- Ladder by `step`: 1 → 3 → 7 → 21 days → graduated (`due_on NULL`); FORGOT → step 0.
- Days on the learner's calendar (`occurredAt` in their zone), like streaks and goals.
- Idempotent: `occurredAt <= last_reviewed_at` → replay, return the current state. Build the response BEFORE `rollback()` (it expires ORM objects; reading them after → MissingGreenlet).
- A review is learning (streak, learning days) but not a completion (no minutes, no goals).
- Partial index for "what's due?": `(user_id, due_on) WHERE due_on IS NOT NULL` skips graduated rows.

### Property-based tests (Hypothesis)
- State a rule, let Hypothesis generate inputs: `@given(random_dag())`. Failures shrink to the smallest example.
- Build valid inputs by construction (edges only from later to earlier topics = always a DAG).
- Brute force as the oracle on small inputs (all 720 orders of 6 topics).
- Check the test can fail: break the code on purpose (heap → list) and watch it go red.

### Migrations
- `ALTER TYPE … ADD VALUE` inside `op.get_context().autocommit_block()`, FIRST in `upgrade()`: the block commits whatever ran before it, so a later failure leaves half a migration behind.
- Backfill with the learner's calendar: `(completed_at AT TIME ZONE zone)::date + 1`.
- Renaming a constraint with a naming convention: pass `op.f("ck_…")` or the convention is applied twice.

### Format versions
- A response SHAPE change needs a new cache key even if the data release didn't change: `CATALOG_FORMAT` in the ETag (`-f2`).
- The same trap with stored hashes: a hash computed in an old format never matches again. Compare by recomputing both sides now (the bug the live check found).

---

## Phase 6: Search

### Full-text search in PostgreSQL
- `to_tsvector(cfg, text)` → lexemes: lower-cased, stopwords dropped, words STEMMED ("Coroutines" → `corout`), positions kept.
- `websearch_to_tsquery` reads what users type: `"phrase"`, `-exclude`, `or`. Never errors on odd input.
- `to_tsquery(cfg, '''corou'':*')`: a PREFIX query, for search as you type. Quote the term so its letters can't be read as syntax.
- `document @@ query` = match. A GIN (inverted) index answers it: lexeme → the rows that contain it.
- `setweight(…, 'A'..'D')` + `ts_rank`: title A (1.0) beats objectives B (0.4) beats description C (0.2). No IDF: a common word counts as much as a rare one (Elasticsearch's BM25 has it).
- A custom configuration: `CREATE TEXT SEARCH CONFIGURATION x (COPY = english)` + `ALTER MAPPING … WITH unaccent, english_stem` ("café" = "cafe").
- `to_tsvector(regconfig, text)` is IMMUTABLE, so it can feed a generated column or an index expression.
- The parser reads "async/await" as one file-path token: translate `/` to a space on BOTH sides.

### Snippets and highlights
- `ts_headline` re-parses the original text: the expensive step. Rank everything, page, THEN headline only the page.
- Markers from Unicode's private-use area (``, ``) can't collide with real text; parse them into `[{text, highlighted}]` parts.
- Parts, not offsets: Kotlin counts UTF-16 units, Swift graphemes, Python code points.

### Grouped results in one query
- `row_number() OVER (PARTITION BY kind ORDER BY rank DESC)` = place in its group; `count(*) OVER (PARTITION BY kind)` = the group's total. No GROUP BY, the rows stay.
- Keep row 1 of each group even when the page is past the end: the total travels on it.
- Offset paging is right for ranked search (scored per query, shallow, nothing inserted between pages); cursors were right for time-ordered notes.

### A derived index kept in step
- Catalog: a separate `search_documents` table (like an Elasticsearch index), refreshed inside the publish transaction for rows stamped `changed_in_release = N`. Readers switch at COMMIT with the catalog. Drafts never searchable.
- Borrowed text goes stale: a topic carries its section's title, so a renamed section re-indexes its topics.
- Notes: a STORED GENERATED column. PostgreSQL recomputes it on every write; no code can forget.
- A polymorphic `item_id` (no FK) is fine for derived, rebuildable data; not for source data (Phase 2 bookmarks).
- Never TRUNCATE in a publish: it takes an exclusive lock and every search waits. One CTE statement: DELETE unused, UPSERT the rest.

### Typo tolerance
- pg_trgm finds candidates: GiST `ORDER BY term <-> 'corutines' LIMIT 10` (nearest neighbours). GIN trigram can filter (`%`), not order by distance.
- Trigrams punish swapped letters ("kotiln" ~ "kotlin" = 0.27). Pick with OPTIMAL STRING ALIGNMENT distance (Levenshtein + adjacent swap = 1 edit), DP table.
- Allowance like Elasticsearch AUTO: 1 typo for 3–5 letters, 2 above. Ties: closer, then more common, then A–Z (deterministic).
- A word is "known" if it's in the vocabulary OR finds a document alone (stemming: "pipeline" = "pipelines").
- The vocabulary comes from PUBLISHED content only. From notes it would leak other learners' words.
- Correct only when nothing was found; then partial matches ("a or b") if still nothing, and say so (`matchedAllWords`). Leave quoted phrases and -exclusions alone.

### Indexes: measure, fairly
- A multi-column GIN is NOT a btree composite: one entry list per column, intersected.
- GIN's pending list (`fastupdate`): rows inserted one by one wait in an unsorted list until VACUUM. Right after a bulk load the index looks slow. VACUUM before comparing.
- Warm the cache before EXPLAIN ANALYZE (compare plans, not disk reads). Same data for every variant.
- The planner picks by selectivity: rare word → the text index; common word → my notes by user_id, then check each.

### PostgreSQL's 32,767 bind parameters
- Every separately sent value is `$n`, numbered with 16 bits. `IN ($1…$20000)` and multi-row `VALUES` hit it at scale, never in tests.
- One array instead: `id = ANY($1)`, `id <> ALL($1)`. Batch big inserts (same transaction = still atomic).
- Found only because we measured a big catalog. Write the regression test, and check it fails without the fix.

### Fuzzing
- `@given(st.text())` against the endpoint: 200 or 422, never 500 (NUL bytes, quotes, tsquery operators, emoji).
- Hypothesis works with async tests under pytest-asyncio; check `--hypothesis-show-statistics` that examples really ran.


## Phase 7: Reminders, Push, Export, Deletion

### A first worker
- Some work has no request to ride on: a reminder at 09:00, a ZIP that takes seconds, a deletion in batches. A separate process (arq on Redis) runs it.
- The API must not need the worker: every job's work is also a ROW (schedule, export, deletion request), and sweepers re-queue what was lost.
- Commit the row, THEN enqueue. Job ids make enqueueing idempotent (arq ignores an id it already has).

### Scheduling by index
- Store the next moment as a UTC instant, index it, and each minute read `next_fire_at <= now`. Cost follows what's DUE, not how many users exist (1.5 ms idle at 250k rows).
- Claim with `SELECT ... FOR UPDATE SKIP LOCKED`, advance, commit, then fan out one job per user (the expensive part, spread over worker slots).
- Recompute the next moment from the WALL CLOCK in the user's zone every time. "+24 h" drifts an hour at each DST change.
- zoneinfo: a non-existent time (spring gap) fires after the jump; an ambiguous one (fall fold) fires at the first occurrence (fold=0) and only once.

### Delivery semantics
- At most once: commit the outcome BEFORE pushing. A crash loses one reminder, never sends two. (Exactly-once doesn't exist across two systems without the receiver's help.)
- Rescue jobs that got lost (pending for minutes), but drop anything later than a cutoff: a late nudge is noise.
- Decide at SEND time on fresh facts ("learned today?"), not at schedule time.
- Fatigue rules: once per kind per day, a quiet gap between nudges, collapse keys (replace, don't stack), channels users can mute, dead tokens removed.

### A lock you didn't know you released
- `rollback()` ends the transaction: it releases every row lock and expires every loaded object. A helper that "ends its read-only transaction" inside your locked section silently breaks your locking.
- Fix: do the locked part, commit, then call helpers that manage their own transaction.

### Tests that really race
- Two coroutines with `asyncio.gather` often don't overlap: the first commits before the second starts. A test that passes with the protection REMOVED proves nothing.
- Force the overlap: hold the lock in a second session while the code runs; or make the "check" miss on purpose so only the constraint can stop the duplicate.
- Sabotage check: break the guarantee, run the test, it must fail. Then restore.

### Signed links
- A URL can carry its own permission: HMAC(key, "id.expires"). Change any byte and it no longer verifies. Compare with `hmac.compare_digest` (constant time).
- Short expiry limits the damage of a leaked link; asking for a fresh one is free.
- Derive purpose-specific keys from one secret with a label (domain separation).

### Files
- Write to `name.part`, then `os.replace` (atomic in one directory): readers see nothing or everything.
- Stream big exports page by page (keyset), and do CPU work (zip compression) in a thread so the event loop stays free.
- Files aren't rows: CASCADE never reaches them. Deleting an account means deleting its files explicitly.

### Account deletion
- Immediate for the user (tokens, devices, schedules: 401 on the next request), asynchronous for the data, with a sweeper.
- Ask for the password again; answer a wrong one with 422, not 401 (a 401 makes the app think the session ended).
- Shared history keeps its rows with `ON DELETE SET NULL`; staff accounts aren't self-deleted.
- Measure before batching: 23,000 rows took 32 ms. Batches are insurance for millions, not a necessity here.

## Phase 8: Production (Partitions, Tracing, Fuzzing, Compose)

### Partitioning
- `PARTITION BY RANGE (local_date)`: one real table per month behind one name. Reads and writes use the parent; PostgreSQL routes rows and skips months a query can't touch (partition pruning).
- Unique keys must include the partition key: the primary key becomes `(id, local_date)`.
- A query WITHOUT the partition key visits every month's index. Per-learner queries stayed in the same range at 50M rows (under 1 ms for most learners; the most active one's full-history streak 6 ms plain vs 6-9 ms partitioned, 26 index scans): the (user_id, local_date) B-tree does the work, partitions don't speed it up.
- What partitions buy: date-range scans over everyone read only those months; VACUUM and index work per month; old months freeze; a month can be detached. They're about MAINTENANCE and RANGE SCANS, not single-user speed.
- Someone must create next month's table: a nightly job, 3 months ahead, plus a DEFAULT partition as a safety net that should stay empty.
- Create partitions with `CREATE TABLE (LIKE parent)` + `ATTACH PARTITION` (SHARE UPDATE EXCLUSIVE on the parent), not `CREATE TABLE ... PARTITION OF` (ACCESS EXCLUSIVE: every read waits).
- A month can't be created while DEFAULT holds its rows: move them (DELETE ... RETURNING into the new table) in the same transaction, then attach.
- An existing table can't become partitioned in place: rename, create, copy (OVERRIDING SYSTEM VALUE keeps ids), setval the sequence, drop. Names that are global in a schema (index names, sequences) must be renamed first.
- PLANS CHANGE: `DELETE ... WHERE (id, local_date) IN (subquery)` became a hash join over a sequential scan of every month (2M rows: 267 ms per batch). Repeating `user_id = :user_id` on the outer query narrows each month by its index first (50M rows, 5,000-row batch: ~1 s -> 42-50 ms; it beats the old plain-table query too). Always re-measure the write paths after partitioning.

### BRIN
- Block Range INdex: stores "blocks N..M hold values X..Y". Kilobytes instead of a B-tree's hundreds of MB.
- Works only when the column follows the physical order (time-ordered inserts: dates). Useless for user_id.
- Partition pruning already does BRIN's job at month granularity: BRIN pays off for ranges SMALLER than a partition (50M rows: 7 days 304 -> 188 ms with BRIN; 30 days, no gain). Per-row lookups still need a B-tree, and a B-tree on the date (142 ms, 331 MB) is still faster than both: BRIN trades a little speed for 500x less index.

### Tracing (OpenTelemetry)
- A trace = a tree of spans (timed steps). SERVER span per request, CLIENT spans for SQL/Redis, CONSUMER span for a job.
- Across processes, the context travels as a W3C `traceparent` string: injected into the job's arguments, extracted in the worker.
- Don't link fan-out jobs (27,000 reminders) to one cron span; let them start their own traces.
- Sample at the root; children follow (ParentBased). Drop root CLIENT spans: polling and pool pings aren't work anyone asked for.
- Batch span export in a background thread: requests never wait for the tracing backend.
- Instrumentation libraries declare supported versions; outside them they instrument NOTHING with one log line. Test that spans really appear.
- Logs carry the trace id; responses carry X-Trace-Id: from a bug report to the exact trace.

### Fuzzing (Schemathesis)
- Generates requests from the OpenAPI schema (valid, edge-case and invalid) and checks every answer: no 500s, documented status codes, bodies matching the schema, invalid input rejected, auth enforced.
- Run it against a real server and a disposable database, rate limits off.
- Its findings are mostly about the CONTRACT: undocumented status codes, schemas that say less than the code checks, inputs the database rejects (NUL bytes).
- Python ints never overflow; PostgreSQL's BIGINT does (2^63 - 1). An unbounded int query parameter that reaches SQL is a 500 waiting to happen: give it `le=`.
- Pydantic's lax mode is generous: numbers become datetimes (Unix time, even `"7.5e-238"`), `false` becomes 0. Fine for internal code, wrong for a public API: refuse them at the edge (a BeforeValidator, `StrictInt`).
- RFC 9110: check preconditions (If-Match) only for a request that would otherwise succeed. Validate first, then 412.
- A BASELINE records failures you read and accepted (business rules the schema can't express: unknown time zone, "too old"). Anything new still fails the run. Never update it without reading each new entry (one bad entry slipped in this way and hid a real bug).

### Containers
- One image, many roles: migrate (once), catalog import (once), API replicas, worker.
- nginx as a shared cache for public responses: it follows the API's Cache-Control; `proxy_cache_lock` (one request fills a miss), `proxy_cache_background_update` + `use_stale updating` (stale-while-revalidate), `proxy_cache_revalidate` (If-None-Match upstream).
- nginx inherits `proxy_set_header` only if a block defines none of its own: set them all at one level.
- Budget database connections across replicas: replicas x (pool + overflow) + worker < max_connections.
- A shared cache stores the HEADERS too: every HIT repeated the X-Request-ID / X-Trace-Id of the request that filled it. Hide per-request headers in cached locations and let the proxy add its own.
- A single-file bind mount follows the file's inode: an editor that writes a new file (rename over the old one) leaves the container reading the old version. Recreate the container (or mount the directory).
- A rolling restart had no failed requests (nginx retried idempotent requests on the other replica) but ~20 s of higher latency: the surviving replica takes all the load, then the restarted one warms up. Read latency as a TIMELINE, not one p95 for the whole run.
- Tracing every request cost under 1 ms of p50 here: batch export in a background thread keeps it off the request path.
- X-Forwarded-For is written by the CLIENT first. If the app trusts the header and takes the first entry (Uvicorn with `--forwarded-allow-ips '*'`), the proxy must OVERWRITE it (`$remote_addr`), not append (`$proxy_add_x_forwarded_for`); otherwise every request can claim a new IP and per-IP rate limits mean nothing. With a CDN in front, use `set_real_ip_from` + `real_ip_header` for the CDN's ranges instead.
- `fail_timeout` (default 10 s) is how long nginx skips a replica after a failed connection, even if it's healthy again. Restart replicas one at a time AND keep it shorter than the gap between restarts (3 s here), or nginx ends up with no replica it will use (502s).
