# DevJourney API Roadmap

Backend for the **DevJourney** learning-hub apps:
- Android: `~/AndroidStudioProjects/DevJourney` (Compose, MVVM, Room v1, Hilt, branch `main`)
- iOS: `~/BitFuse/iOS/DevJourney` (SwiftUI, SwiftData, Swift 6, MainActor default isolation, branch `main`)

Built phase by phase like SpendWise, Evently, Momentum and ConnectHub. Each phase ends with:
- passing tests;
- a `docs/PHASE_N_SUMMARY.md`;
- an updated README and LEARNING_NOTES;
- a review, then a commit.

After the backend come the **Android** integration and then the **iOS** integration, each on the app's `feature/api-binding` branch.

**Stack:** async FastAPI + SQLAlchemy `AsyncSession` + asyncpg, PostgreSQL, Alembic, Redis + arq (from Phase 3), port **8008**.

**Status:**
- Plan **approved on 2026-12-03** with every recommended decision:
  - DevJourney now, RoamReady next;
  - one merged catalog of five roadmaps, shown in both apps (the README explains what the catalog is and why it is merged);
  - an outbox with idempotent writes instead of a full two-way sync;
  - spaced review in Phase 5;
  - reminders: Phase 7 builds real FCM push behind `PUSH_PROVIDER=log` (as in ConnectHub), and asks for the Firebase files when it starts.
- **Android:** before the integration branch is created, the app's pending Gradle/SDK changes are committed on `main` and pushed to GitHub (the user's instruction).
- **Phase 1 done** (2026-12-03, committed): accounts, settings, the merged catalog published from `content/*.yaml` as release 1, cached public reads. 73 tests. The demo learner's streak, notes and goals move to Phases 2–3, where their tables are created. See [PHASE_1_SUMMARY.md](PHASE_1_SUMMARY.md).
- **Phase 2 done** (2026-12-03, committed): progress (last write wins + tombstones), the batch, the learning-event history, bookmarks (two FK tables), notes (client UUIDs, keyset pagination), challenge attempts, `/me/roadmaps` in 3 queries, and the demo learner's 7-day streak. 113 tests. A separate `GET /me/topics/{id}` was dropped (the apps compose Topic Detail from the offline catalog + `/me` data). See [PHASE_2_SUMMARY.md](PHASE_2_SUMMARY.md).
- **Phase 3 done** (2026-12-03, committed): goals with real periods and lazy rollover (MANUAL plus automatic TOPICS / CHALLENGES / MINUTES), streaks from the event log (gaps and islands, today's grace), `/me/dashboard` with one active-roadmap rule for both apps, `/me/analytics` with calendar and rolling ranges, demo goals. 143 tests. No Redis cache: measured query counts are small and fixed (dashboard 11, analytics 10, goals 5). See [PHASE_3_SUMMARY.md](PHASE_3_SUMMARY.md).
- **Phase 4 done** (2026-12-03, committed): the CMS. Roles (LEARNER/EDITOR/ADMIN, `scripts/set_role.py`); a JSONB draft filled from the published catalog on first use; If-Match on every edit (412/428); reviews pinned to a draft revision with four eyes; an atomic publish that **retires** removed rows (history kept, bookmarks dropped) and stamps only real changes with `changed_in_release`; `GET /catalog/changes?since=N` deltas with removals, ETag/304 and 409 `CATALOG_RESYNC`; an append-only audit log; `import_content` refuses while the draft has unpublished edits. 169 tests. Measured: a one-topic edit is a 547-byte delta vs a 31.7 KB full catalog (1.7 %); an unchanged catalog is a body-less 304. Finding: roadmap-wide `sort_order` makes one insert ripple to every later topic (see Future Improvements). See [PHASE_4_SUMMARY.md](PHASE_4_SUMMARY.md).
- **Phase 5 done** (2026-12-03, committed): the learning graph. `topic_prerequisites` (62 edges across roadmaps, in the YAML files and the CMS) with cycles refused by the content check, the CMS (`PREREQUISITE_CYCLE`, `HAS_DEPENDENTS`) and a recursive CTE at publish; a stable topological path per roadmap (Vector Search moves before RAG Pipelines); DONE/READY/LOCKED + `lockedBy` (soft locks) on `/me/roadmaps/{id}` and `/me/roadmaps/{id}/path`; `GET /me/next` ranked with reasons (active roadmap, next in path, started roadmap, unlocks, fits an open goal); spaced review `topic_reviews` (1/3/7/21 days, then graduated; reviews keep the streak); the dashboard never recommends a locked topic. Catalog format 2 (`-f2` ETags). Hypothesis property tests on the graph rules. 204 tests. The live check found and fixed a stale stored-hash comparison in `import_content`. Schema differences from the sketch: `prerequisite_id` + `position` (not `requires_topic_id`), and reviews use a `step` on a fixed ladder (not `interval_days` + `streak`). See [PHASE_5_SUMMARY.md](PHASE_5_SUMMARY.md).
- **Phase 6 done** (2026-12-03, committed 4e4983f): search. A `devjourney_search` configuration (English + unaccent); `search_documents` (one weighted tsvector per live catalog item, GIN) refreshed inside the publish transaction for the rows the release stamped (+ topics of renamed sections); `notes.search_vector` as a stored generated column; `GET /search` with five typed groups, totals, offset paging, `{text, highlighted}` parts, prefix search on the last word, "did you mean" from a published-only vocabulary (pg_trgm GiST + optimal string alignment distance), and an any-word fallback (`matchedAllWords`). 250 tests (incl. a Hypothesis fuzz test of the endpoint). Measured on 32,128 documents + 220,000 notes: 2–45 ms per search. Measuring found and fixed a Phase 4 bug: publishing more than ~3,000 topics hit PostgreSQL's 32,767 bind-parameter limit (now arrays + batches). The notes index is a plain GIN after measuring a btree_gin composite (no clear winner). See [PHASE_6_SUMMARY.md](PHASE_6_SUMMARY.md).
- **Phase 7 done** (2026-12-03, committed c651627): reminders, push, export and deletion. Redis + arq (db 4) and a worker; `reminder_schedules` with a UTC `next_fire_at` claimed each minute with `FOR UPDATE SKIP LOCKED`, recomputed from the wall clock (DST-safe); three reminders (daily if not learned today, streak alert at 20:00 when at risk, Monday 08:00 summary) with at-most-once delivery, a quiet gap, once per kind per day and a 30-minute lateness cutoff; FCM via ConnectHub's push code (`PUSH_PROVIDER=log` until the new DevJourney Firebase project's key arrives); `GET /me/reminders`, `POST /me/reminders/test`; exports (ZIP: JSON + notes as Markdown) with 15-minute HMAC-signed links; `POST /me/deletion`. 304 tests, 9 sabotage checks. Measured at 100,000 learners: 1.5 ms per idle minute, a 27,189-reminder spike claimed and queued in 7.1 s (5.5 s of it Redis enqueues), 3 ms per reminder. Also fixed: `/search` answers weren't `private, no-store`. See [PHASE_7_SUMMARY.md](PHASE_7_SUMMARY.md).
- **Phase 8 done** (2026-12-03, committed): production. `learning_events` in monthly RANGE partitions (migration `8331a748fc13`, PK `(id, local_date)`, DEFAULT partition) with a BRIN on `local_date` and a nightly `maintain_partitions` job (LIKE + ATTACH, 3 months ahead); `GET /admin/stats/activity`; OpenTelemetry (off by default) from requests through SQL and Redis into arq jobs, `X-Trace-Id`, trace ids in logs; Schemathesis over all 68 operations (`scripts/fuzz_api.py` + a reviewed baseline): 3 different 500s and ~90 contract gaps fixed (documented `ErrorResponse`, strict dates, BIGINT bounds, RFC 9110 precondition order); Docker Compose (nginx with a catalog cache, API x2, worker, PostgreSQL, Redis, Jaeger). 325 tests. Measured at 50M events (two runs): per-learner queries no faster, VACUUM per month ~15× faster (375 → 24 ms), BRIN 624 kB vs a 331 MB B-tree and 304 → 188 ms for a 7-day range over everyone; the deletion batch needed a fix after partitioning (~1 s → 50 ms). Load: 282 requests/s with 0 errors, 97.7 % of catalog reads served by nginx, tracing under 1 ms; a rolling restart dropped no requests (~20 s slower). See [PHASE_8_SUMMARY.md](PHASE_8_SUMMARY.md).

---

## Why DevJourney, and What It Teaches

The 6th backend. The focus is still **backend expertise**. NoteMind (AI) waits for the AI track.

| Project | What it taught |
| --- | --- |
| SpendWise (sync) | Auth and refresh tokens; data owned by one user; money; SQL aggregation; a scheduler; production basics |
| Evently (async) | The event loop; races on shared rows; idempotency keys; outbox + worker; rate limits; SSE + LISTEN/NOTIFY |
| Momentum (async) | Offline two-way sync; calendars; analytics at scale; Redis, arq; ETag/If-Match; Docker; Prometheus |
| ConnectHub (async) | Per-viewer data; feeds (fan-out); hot counters; FCM push; Socket.IO chat; media uploads; moderation |
| **DevJourney** (async) | **Content that changes under users' feet**: a CMS with versioned releases, a learning graph, event history, search ranking, tracing |

In every earlier project, the rows were either the user's own (habits, expenses) or written by other users (posts). DevJourney has a third kind: **editorial content** (roadmaps, topics, resources, challenges), written by a small team of editors and read by every learner, with **personal progress attached to it**. That brings new problems:

1. **Content releases.** Editors fix typos, add topics, split sections, retire old topics. Learners must never see a half-edited roadmap, and their progress must survive the edit. We build **draft → review → publish** with **immutable, numbered catalog releases**, exactly like a mobile app release.
2. **Delta delivery to offline apps.** Both apps are offline-first. They should download the catalog once, then only **what changed since release N** (upserts + removals), with HTTP caching (`ETag`, `Cache-Control`, `304`) so a CDN could serve it.
3. **A learning graph.** Topics have **prerequisites** (Coroutines before Flow, SQL before indexes). That is a directed acyclic graph (DAG): cycle detection at publish time, **recursive CTEs** in PostgreSQL, a topological "path" order, and "locked/ready" state per learner. This is new: graph queries haven't appeared in any earlier project.
4. **History instead of state.** Today the apps keep ONE `completedAt` per topic and overwrite it, so un-completing and re-completing a topic erases streak days. The backend keeps an **append-only learning-event log** and derives streaks, analytics and goal progress from it.
5. **Goals with real periods.** Both apps have a manual counter that never resets. The backend makes goals real: daily/weekly/monthly windows in the user's time zone, **automatic progress** from activity, and **lazy rollover** (no midnight cron job).
6. **Search ranking.** Weighted full-text search (title > objectives > description), highlighted snippets, typo tolerance, and per-user notes search in one grouped result, like the apps' Search screen.
7. **Smart reminders and data export.** Reminders that only fire if you haven't learned today ("streak at risk"), and a "download my data" job (ZIP with notes as Markdown) behind a short-lived link.
8. **Operations you haven't done yet.** **OpenTelemetry tracing** (follow one request through API → DB → Redis → worker), **property-based API fuzzing** from the OpenAPI schema (Schemathesis), and **table partitioning** for the event log.

---

## What the Apps Have Today (from their code, 2026-12-03)

Both apps are fully offline on fake data. Neither has networking yet: Android has no Retrofit, serialization or `INTERNET` permission, and iOS loads a bundled JSON file.

| | Android | iOS |
| --- | --- | --- |
| Roadmaps | `roadmap-android`, `-backend`, `-ai`, `-system-design` (with `estimatedHours`) | `ios`, `backend`, `ai`, `system-design` |
| Topics | 23, with `objectives: List<String>` | 41, no objectives |
| Sections | only a string on each topic (`sectionTitle`) | same |
| Progress | `progress` table, one row per topic, no user | `isCompleted` / `completedAt` on the shared topic row |
| Bookmarks | polymorphic `(targetId, targetType)` | `isBookmarked` flags on topics and resources |
| Notes | client UUID, title, content, optional topic, `updatedAt` | client UUID + `createdAt` |
| Goals | seeded only, manual `currentCount`, `cadence` | user-created, manual `currentCount`, `period` |
| Challenges | 4, status NOT_STARTED/IN_PROGRESS/COMPLETED + solution notes | 8, `isCompleted` + solution notes |
| Resources | 6, with `source` and `description`; types include TOOL | 10, no TOOL |
| Analytics | UTC day buckets, rolling 7/30 days | device calendar, last 7 days |
| Dashboard | **100% static** (hard-coded 7-day streak, 42%) | live (active roadmap, recommended topic, recent notes) |
| Reminders | WorkManager job that does nothing | local daily notification at a chosen time |
| Search | in-memory `contains`, 5 kinds | in-memory `contains`, 5 kinds |
| Tests | 26 unit, 0 instrumented | 50 (Swift Testing) |

Fake-era shortcuts the backend must replace:
- **No user anywhere**, and catalog rows mix shared content with personal state (`isCompleted` on topics, `status` + `solutionNotes` on challenges).
- **Android's Refresh button re-seeds everything**, resetting your progress and bringing back deleted notes.
- **The two apps have different catalogs** (different ids, an Android roadmap vs an iOS roadmap).
- Goals never roll over and aren't linked to activity; streak history is lost on un-complete.
- "Mark section complete" sends one write per topic.

**Note:** the Android working tree has uncommitted changes (`app/build.gradle.kts`, `libs.versions.toml`, gradle wrapper: SDK 36 → 37 and version bumps). They must be committed or set aside by the user before `feature/api-binding` is created.

---

## Technical Decisions

- **One canonical catalog on the server.** It merges both apps' content into **five roadmaps**: Android, iOS, Backend, AI Engineering, System Design. Sections become a real table. Topics keep Android's `objectives`. Both apps show all five roadmaps, with the platform roadmap preselected (`selectedRoadmapId`, which Android already has in Settings).
- **Content as code.** The catalog lives in `content/*.yaml` in the repo, validated by Pydantic. `scripts/import_content.py` publishes it as a release. Editors also edit through the admin API (Phase 4): from then on, the database draft is where editing happens, and the files are the bootstrap.
- **Ids:** catalog ids are readable slugs (`android`, `android-coroutines`, `res-kotlin-docs`, `ch-two-sum`). User-created rows (notes, goals) use **client UUIDs with idempotent `PUT`**, which both apps already generate.
- **Dates:** ISO-8601 UTC on the wire. The user's IANA time zone is stored in settings and used for streaks, goal periods and reminders. Each device shows local time.
- **Offline writes: an outbox, not full two-way sync.** Momentum already taught full sync (versions, tombstones, three-way merge). DevJourney's personal data has simpler shapes: completion is a toggle, bookmarks are a set, notes are last-write-wins by `updatedAt`. So every write is an **idempotent PUT/DELETE carrying the client's `occurredAt`**, and the apps keep a small outbox that replays it when online. The server checks the client clock (not in the future, not older than N days) and explains that choice.
- **Bookmarks:** two tables with real foreign keys (`topic_bookmarks`, `resource_bookmarks`) instead of Android's polymorphic table. We compare both designs in the Phase 2 summary.
- **Challenges:** catalog challenges + per-user `challenge_attempts` (status, solution notes, completed at). Reopening a challenge becomes possible.
- **Retired content keeps your history.** A retired topic disappears from the catalog and from percentages, but your completions and notes stay (notes show "topic retired").

---

## Data Model (first sketch)

**Catalog (shared, versioned):**
- `roadmaps` (id slug, title, description, category, estimated_hours, sort_order, status)
- `sections` (id, roadmap_id, title, sort_order)
- `topics` (id slug, section_id, title, description, difficulty, estimated_minutes, objectives TEXT[], sort_order, retired_at)
- `topic_prerequisites` (topic_id, requires_topic_id): the graph, Phase 5
- `resources` (id, topic_id, title, url, type, source, description)
- `challenges` (id, topic_id, title, description, difficulty)
- `catalog_releases` (number, published_at, published_by, notes, changes JSONB); every catalog row carries `changed_in_release`, and removals are kept as tombstones for the delta
- Phase 4 adds draft copies, `content_reviews`, and `audit_log`

**Accounts:** `users` (role LEARNER/EDITOR/ADMIN), `refresh_tokens`, `devices` (installation id, push token), `user_settings` (time_zone, theme, dynamic_color, reminder_enabled, reminder_time, selected_roadmap_id, onboarding_done)

**Personal:**
- `topic_progress` (user, topic, completed_at): current state
- `learning_events` (BIGINT id, user, kind, topic/challenge, occurred_at, local_date): append-only; partitioned by month in Phase 8
- `topic_bookmarks`, `resource_bookmarks` (user, target, created_at)
- `notes` (client UUID, user, topic_id nullable, title, content, created_at, updated_at, deleted_at)
- `goals` (client UUID, user, title, period DAILY/WEEKLY/MONTHLY, target, mode MANUAL/TOPICS/CHALLENGES/MINUTES, created_at, archived_at) + `goal_periods` (goal, period_start, count)
- `challenge_attempts` (user, challenge, status, solution_notes, updated_at, completed_at)
- `topic_reviews` (user, topic, due_on, interval_days, streak): spaced review, Phase 5
- Phase 7: `reminder_schedule` (user, next_fire_at UTC), `data_exports`

---

## API (first sketch)

All paths sit under `/api/v1`.
- **Auth:** `/auth/register|login|refresh|logout`, `GET /me`, `PUT/DELETE /me/devices/{installationId}`, `GET/PATCH /settings`
- **Catalog:**
  - `GET /catalog` returns the whole published catalog with an ETag and `X-Catalog-Release`. It is cacheable.
  - `GET /catalog/changes?since=N` returns `{release, upserts, removals}`, or `409 RESYNC` when N is too old.
  - `GET /roadmaps`, `GET /roadmaps/{id}` (sections and topics with your progress), `GET /topics/{id}` (objectives, resources, challenges, your notes, prerequisites)
- **Progress:**
  - `PUT/DELETE /me/topics/{id}/completion` with `{occurredAt}`
  - `POST /me/progress/batch` for "mark section complete": one transaction, all or nothing
- **Bookmarks:** `PUT/DELETE /me/bookmarks/topics/{id}`, `/me/bookmarks/resources/{id}`, `GET /me/bookmarks`
- **Notes:** `GET /me/notes?topicId=&q=&cursor=`, `PUT /me/notes/{uuid}` (create or update, last write wins by `updatedAt`), `DELETE /me/notes/{uuid}`
- **Goals:** `GET /me/goals`, `PUT /me/goals/{uuid}`, `POST /me/goals/{uuid}/progress {delta}` (manual mode), `DELETE`
- **Challenges:** `GET /challenges?difficulty=&status=`, `PUT /me/challenges/{id}` (status, solutionNotes)
- **Insights:** `GET /dashboard`, `GET /analytics?range=week|month`, `GET /me/next` (recommendations), `GET /me/reviews/due`
- **Search:** `GET /search?q=` returns grouped results (roadmaps, topics, resources, challenges, your notes) with highlighted snippets
- **Editors:** `/admin/drafts/...`, `/admin/releases` (publish, preview the diff), `/admin/audit`
- **Account:** `POST /me/exports` → 202, `GET /me/exports/{id}` (download link), `POST /me/deletion`

---

## Phases

### Backend

1. **Foundation, accounts and the published catalog.**
   - Port the async core from ConnectHub: auth with installation id, devices, settings including the time zone, errors, rate limits, health.
   - Catalog tables, and `content/*.yaml` covering the merged five roadmaps, loaded by `import_content.py`.
   - Public catalog reads with **HTTP caching** (`Cache-Control: public`, strong ETag, `304`) and `TEXT[]` objectives.
   - Seed a demo learner with the apps' demo state (a 7-day streak, notes, goals).
2. **Personal learning state.**
   - Per-user progress, bookmarks (two FK tables vs polymorphic, compared), notes (client UUID `PUT`, soft delete), challenge attempts.
   - Batch "mark section complete" in one transaction.
   - The append-only `learning_events` log, and client `occurredAt` with clock-skew rules.
   - Per-viewer reads: roadmap list and detail with `isCompleted`, `isBookmarked` and completion % in **one query** (no N+1), measured.
3. **Goals, streaks, dashboard and analytics.**
   - Goals with real periods in the user's time zone and **lazy rollover** (the period is computed from `now`, so no midnight job runs).
   - Auto progress from events (topics, challenges, minutes) next to manual goals.
   - Streaks from the event log (gaps-and-islands SQL, today's grace).
   - `GET /dashboard`, which makes Android's static dashboard live and matches iOS's "active roadmap + recommended topic" rule.
   - `GET /analytics` with calendar week/month and rolling windows. A Redis read cache only if measurements ask for it.
4. **Content management and releases (the CMS).**
   - Editor/admin roles, a draft workspace, review states, and **If-Match on drafts** (two editors editing one topic).
   - **Atomic publish** to an immutable numbered release, with a diff preview.
   - `GET /catalog/changes?since=N` deltas with tombstones; topic retirement that keeps learners' history; an audit log with before/after JSONB.
   - Measured: full catalog vs delta size, and `304` rates.
5. **The learning graph and recommendations.**
   - `topic_prerequisites` across roadmaps, with **cycle detection at publish** (Kahn's algorithm in Python, cross-checked by a recursive CTE).
   - Topological "path" order, and locked/ready/done state per learner with a "why locked" explanation.
   - `GET /me/next`: ranked recommendations (in-progress roadmap, prerequisites met, goal-aware).
   - **Spaced review**: completed topics come back for review after 1, 3, 7 and 21 days. Hypothesis tests on the graph rules.
6. **Search.**
   - PostgreSQL full-text search with **weights** (title A, objectives B, description C), `websearch_to_tsquery`, `unaccent`, and `ts_headline` snippets.
   - **Typo tolerance** with trigram fallback ("did you mean…").
   - Notes search scoped to the owner, combined into one grouped `/search` response like the apps' screen.
   - Search indexes only published content, and is rebuilt on publish. Measured on a large generated catalog.
7. **Smart reminders, push and data export.**
   - Reminder settings on the server, and a `next_fire_at` (UTC) per user, recomputed on settings change and DST, with an index scan each minute in arq.
   - Rules: skip if you already learned today, "streak at risk" in the evening, and a weekly digest.
   - FCM via the ConnectHub push code (`PUSH_PROVIDER=log` until a Firebase project exists).
   - **Data export:** an arq job builds a ZIP (JSON plus notes as Markdown) and serves it through a short-lived signed link. Also account deletion.
8. **Production.**
   - **OpenTelemetry tracing** (API → asyncpg → Redis → arq) shown in Jaeger in Docker Compose.
   - **Schemathesis** fuzzing of every endpoint from the OpenAPI schema.
   - **Monthly partitions + BRIN index** on `learning_events`, measured at ~50M events.
   - Docker Compose (nginx with catalog caching, API x2, worker, Postgres, Redis, Jaeger) and a load test.

### Android integration (DevJourney Android, branch `feature/api-binding`)

- **8A — accounts, catalog, personal state:** committed on Android `feature/api-binding` as a19f07c (`docs/PHASE_8A_SUMMARY.md`).
  - Retrofit, OkHttp, kotlinx-serialization, `INTERNET`, BuildConfig base URL, and auth ported from ConnectHub Android.
  - Room v2: catalog tables cached by release with delta sync, and user-state tables split from the catalog (migration 1 → 2).
  - An outbox (WorkManager, network constraint) for progress, bookmarks, notes and challenges; batch section complete; the Refresh button becomes a real delta sync.
- **8B — goals, insights, search, reminders:** committed on Android `feature/api-binding` as f551c99 (`docs/PHASE_8B_SUMMARY.md`).
  - Goals screen with create/edit/delete (missing today), a live dashboard and analytics from the server, server search.
  - Settings synced; real reminder notifications by FCM push (Firebase project devjourney-db861); export download; account deletion.

### iOS integration (DevJourney iOS, branch `feature/api-binding`)

- **9A — accounts, catalog, personal state:** committed on iOS `feature/api-binding` as 5428992 (`docs/PHASE_9A_SUMMARY.md`).
  - APIClient, Keychain, AuthSession ported from ConnectHub iOS.
  - A SwiftData store v2 that splits catalog and user state, the outbox, and an Info.plist with `NSAllowsLocalNetworking`.
- **9B — goals, insights, search, reminders:** committed on iOS `feature/api-binding` as 270d3f0 (`docs/PHASE_9B_SUMMARY.md`).
  - Goals, account settings and my roadmap through the outbox; dashboard and analytics cached for offline; server search with a local fallback; export and account deletion.
  - The Daily reminder stays a local notification driven by the account's settings, because this iPhone has no APNs/Firebase yet; the phone still registers with `PUT /me/devices`.

---

## Decisions for the Plan Review

1. **DevJourney now, RoamReady after it** (recommended). RoamReady would be the 7th backend, built around geospatial queries (PostGIS), third-party data ingestion with resilient HTTP clients, and offline "city packs" behind a CDN. AndroidCleanStarter and ModularHub get no backend.
2. **One merged catalog with five roadmaps, shown in both apps** (recommended). The alternative is per-platform catalogs, which means two contents to maintain.
3. **Outbox with idempotent writes instead of Momentum-style full sync** (recommended). The full sync would repeat Momentum.
4. **Spaced review in Phase 5** (recommended). It is a small product addition that suits a learning app.
5. **Reminders push:** create a new Firebase project for DevJourney in Phase 7, or keep reminders as local notifications driven by server settings on both platforms.
6. **Commit order:** backend 1–8, then Android 8A/8B, then iOS 8A/8B, as before.
