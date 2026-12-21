# DevJourney API

The backend for the **DevJourney** learning-hub apps:
- Android: Compose, MVVM, Room, Hilt;
- iOS: SwiftUI, SwiftData.

It is the 6th backend in the series (after SpendWise, Evently, Momentum and ConnectHub). Like the last three, it is **async**: FastAPI, SQLAlchemy `AsyncSession`, asyncpg, PostgreSQL and Alembic. It runs on port **8008**.

- Plan and phases: [docs/ROADMAP.md](docs/ROADMAP.md)
- What each phase built: [Phase 1](docs/PHASE_1_SUMMARY.md), [Phase 2](docs/PHASE_2_SUMMARY.md), [Phase 3](docs/PHASE_3_SUMMARY.md), [Phase 4](docs/PHASE_4_SUMMARY.md), [Phase 5](docs/PHASE_5_SUMMARY.md), [Phase 6](docs/PHASE_6_SUMMARY.md), [Phase 7](docs/PHASE_7_SUMMARY.md), [Phase 8](docs/PHASE_8_SUMMARY.md)
- Every concept so far, in one place: [docs/LEARNING_NOTES.md](docs/LEARNING_NOTES.md)

**Status:** all 8 backend phases are done: foundation, accounts, the published catalog; each learner's progress, bookmarks, notes and challenge attempts; goals, streaks, the dashboard and analytics; the CMS (drafts, review, publish, audit) and catalog deltas; the learning graph (prerequisites across roadmaps, locked/ready topics, "what next?") and spaced review; full-text search over the catalog and your notes (ranking, search as you type, "did you mean"); reminders, push, data export and account deletion; production work (monthly partitions + BRIN measured at 50M events, OpenTelemetry tracing into Jaeger, Schemathesis fuzzing, Docker Compose with nginx caching and two API replicas). Next: the Android and iOS apps on this API (see the roadmap).

---

## The catalog: what it is, and why both apps share one

You asked for this section, because "catalog" is the main new idea of this project. Here it is in plain words.

### 1. Two kinds of data in a learning app

Open DevJourney on either phone and you see two very different kinds of data mixed together on the same screens.

| | **Catalog** (shared content) | **Personal state** (yours) |
| --- | --- | --- |
| Examples | The "Android Developer" roadmap, its sections, the topic "Room", its objectives, a link to the Room docs, the "Two Sum" challenge | "I completed Room on Tuesday", "I bookmarked this link", my notes, my goals, my solution to Two Sum |
| Who writes it | A small team of editors (today: us, in YAML files) | The learner, from the app |
| Who reads it | **Every** learner, the same for everyone | Only that learner |
| How often it changes | Rarely, in batches (a new topic, a typo fix) | All the time |
| Android analogy | The content of a **Play Store app listing**: same for everyone | Your **purchase history**: yours only |

**The catalog is the first column:** the roadmaps, sections, topics, resources and challenges. It is like the course list of a university: the same booklet for every student. Which courses *you* passed is personal state, kept elsewhere and linked to the booklet by ids.

Phase 1 built the catalog. Phase 2 added personal state on top (progress, bookmarks, notes, challenge attempts), each row pointing at a catalog id. The catalog answers are public and cacheable; the personal ones are `private, no-store`.

### 2. What the two apps had before

Both apps were built offline with fake, bundled data. Each one invented its own catalog:

| | Android app | iOS app |
| --- | --- | --- |
| Roadmaps | Android, Backend, AI, System Design | **iOS**, Backend, AI, System Design |
| Ids | `roadmap-android` style | `ios`, `ios-swift-optionals` style |
| Topics | 23, larger, **with** objectives | 41, smaller, **without** objectives |
| Sections | Only a text field on each topic | Same |
| Resources / challenges | 6 / 4 | 10 / 8 |

And in both apps, **shared content and personal state lived in the same rows**:
- iOS stores `isCompleted` and `isBookmarked` **on the topic row itself**;
- Android stores challenge `status` and `solutionNotes` on the challenge row;
- Android's **Refresh** button re-seeds the catalog, and because the personal state sits in the same tables, it **wipes your progress** and brings back deleted notes.

That is fine for a demo with one fake user. It cannot work with a server and real users: "Room is completed" can't be a property of the topic Room, because Sara completed it and Omar didn't.

### 3. What we built: one catalog, five roadmaps, for both apps

The server keeps **one catalog** that merges what both apps had:

| Roadmap | Category | Sections | Topics | Estimate |
| --- | --- | --- | --- | --- |
| Android Developer | MOBILE | 7 | 19 | 785 min (14 h) |
| iOS Developer | MOBILE | 7 | 17 | 740 min (13 h) |
| Backend Developer | BACKEND | 4 | 10 | 435 min (8 h) |
| AI Engineering | AI | 5 | 11 | 495 min (9 h) |
| System Design | SYSTEM_DESIGN | 4 | 10 | 400 min (7 h) |
| **Total** | | **27** | **67** | + 24 resources, 12 challenges |

How the merge was done:
- **Every iOS id is kept** (`ios-swift-optionals`, `res-swift-tour`, `ch-two-sum` …), so the iOS app's integration later is a small mapping. A test (`tests/test_content.py`) guards this.
- **Android's topics were split** to the same size as the iOS ones (30–50 minutes each), and got ids in the same style (`android-kotlin-null-safety`, `android-room`).
- **Every topic has objectives** (Android had them, iOS didn't), because they make Topic Detail useful.
- The shared roadmaps (Backend, AI, System Design) were combined, then a few topics were added where a learner would clearly miss them (`be-fastapi-async`, `be-pg-transactions`, `ai-prompt-evals`, `ai-langchain`, `ai-mcp`, `sd-scale-estimation`, `sd-queues-retries`).
- **Sections are real rows** with ids, not repeated text. That also fixes a bug: Android had two different sections both called "App architecture", and grouping by text merged them.
- **Estimates are computed**, not typed: a roadmap's hours are the sum of its topics' minutes, rounded up. They can't drift out of date.
- **No personal fields** in the catalog: no `isCompleted`, no `isBookmarked`. A test checks the JSON for them.

### 4. Why merge instead of one catalog per app?

The alternative was two catalogs: an "Android catalog" served to Android, an "iOS catalog" served to iOS. We chose one, for these reasons:

1. **One copy to maintain.** Backend, AI and System Design are the same subjects on both platforms. With two catalogs, every typo fix, new link or new topic would be done twice, and the two copies would slowly drift apart (they already had: 23 vs 41 topics, 6 vs 10 resources).
2. **Your progress follows you, not your phone.** Personal state points at catalog ids. If both apps use the same ids, completing "Indexing" on an iPhone shows as completed on an Android tablet. With two catalogs, `be-pg-indexing` on iOS and some other id on Android would be two unrelated topics.
3. **Both apps get all five roadmaps.** An Android developer can also learn iOS, and vice versa. The app **preselects its own platform's roadmap** (the `selectedRoadmapId` setting, which Android already had), so nothing feels foreign.
4. **The server can do things neither app could:** versioned releases (section 5), one search index (Phase 6), one learning graph with prerequisites across roadmaps, e.g. "SQL before RAG pipelines" (Phase 5).
5. **It is how real products work.** Duolingo, Coursera and the Play Store keep one content catalog and many clients. The client chooses what to *show*; the server owns what *exists*.

What it costs: each app needs a small mapping in its integration phase (8A), and Android's ids change. We pay that once. The two-catalog cost would be paid on every edit, forever.

### 5. How the catalog is edited and published: content as code

The catalog lives in this repo as **YAML files**, reviewed like code:

```
content/
  roadmaps/01-android.yaml        one roadmap per file: sections → topics → resources
  roadmaps/02-ios.yaml
  roadmaps/03-backend.yaml
  roadmaps/04-ai.yaml
  roadmaps/05-system-design.yaml
  challenges.yaml                 challenges, each optionally linked to a topic
```

Publishing goes through one script:

```bash
.venv/bin/python -m scripts.import_content --check
```

```bash
.venv/bin/python -m scripts.import_content --note "Fix Room objectives"
```

1. **Check** (`app/domain/content.py`). Pydantic validates every file: no unknown keys (a typo like `objective:` is caught), slug ids, `https://` links only, 1–6 objectives, ids unique across all files, challenges pointing at real topics. It reports **every** problem at once, each with its file name, like a compiler.
2. **Compare.** The content gets a fingerprint (a SHA-256 hash of its normalized form). If it equals the newest release's fingerprint, nothing happens: running the import twice is safe.
3. **Publish** (`app/services/catalog_import.py`), all in **one database transaction**:
   - insert or update every row that really changed (`INSERT … ON CONFLICT DO UPDATE … WHERE` a value differs), stamping it with the new release number;
   - **retire** rows that are no longer in the content (never delete: learners' history points at them);
   - write a new numbered release (`catalog_releases`: 1, 2, 3 …).

   Apps reading during the publish see either the old catalog or the new one, never a half-written mix: PostgreSQL only shows a transaction's changes once it commits.

A **release** is to the catalog what a version is to an app on the store: an immutable, numbered snapshot.

**Editing through the API (the CMS, Phase 4).** Once editors work in the CMS, the **database draft** is where editing happens, and the files become the bootstrap:

```
editor   PUT /admin/draft/topic/android-room   If-Match: "v1"     edit (412 if someone saved first)
editor   POST /admin/reviews                                       "please publish the draft at revision 7"
admin    GET /admin/reviews/{id}                                   read the field-by-field diff
admin    POST /admin/reviews/{id}/approve                          not their own submission (four eyes)
admin    POST /admin/releases {reviewId}                           the draft becomes release N, atomically
```

- An edit made after the review makes it stale: what gets published is always exactly what was reviewed.
- Every change lands in an append-only **audit log**, with before/after.
- `import_content` refuses while the draft has unpublished edits; `--discard-draft` overrides that on purpose.
- `scripts/set_role.py email ADMIN` makes the first admin.
- The demo seed creates `editor@devjourney.app` and `admin@devjourney.app`.

### 6. How the apps download it: HTTP caching

The catalog is the same for everyone and changes rarely, so it is built for caching:

```
GET /api/v1/catalog
→ 200   ETag: "catalog-r1-f1"   Cache-Control: public, max-age=300   X-Catalog-Release: 1
        { "release": 1, "roadmaps": [...], "resources": [...], "challenges": [...] }   (~32 KB)

GET /api/v1/catalog   If-None-Match: "catalog-r1-f1"
→ 304 Not Modified   (no body)
```

- The **ETag** names the release (`r1`) and the JSON format version (`f1`, bumped if the response shape ever changes).
- The app saves the ETag next to its local copy. On start or pull-to-refresh it sends it back. **304** means "you are up to date" (nothing to download); **200** means "here is the new release": replace the local catalog tables in one Room/SwiftData transaction.
- `Cache-Control: public` lets a CDN or nginx cache it too (Phase 8).
- On the server, each release is turned into JSON **once** and kept in memory, so serving the catalog costs one tiny query ("what is the newest release?"). A test counts the queries.

**Deltas (Phase 4).** An app that already has release N asks `GET /catalog/changes?since=N` and gets only the rows that changed, plus the ids that were removed: 547 bytes for a one-topic edit instead of 31.7 KB. Every catalog row remembers the release that last changed it, so this is one indexed query per table.

So the apps keep working fully offline, as today, and the network is only used to refresh the content.

---

## Quick Start

Requirements: Python 3.15, PostgreSQL 18 (Postgres.app), Redis (Phase 7: `brew services run redis`). The `.env` file holds the database URLs, the JWT secret and the demo password; it is git-ignored and never printed.

```bash
python3.15 -m venv .venv
```

```bash
.venv/bin/pip install -r requirements-dev.txt
```

```bash
.venv/bin/alembic upgrade head
```

```bash
.venv/bin/python -m scripts.seed_demo_data
```

```bash
.venv/bin/uvicorn app.main:app --reload --port 8008
```

The worker (Phase 7: reminders, exports, account deletion) runs next to it, in a second terminal:

```bash
.venv/bin/arq app.jobs.worker.WorkerSettings
```

Pushes go to the server log (`PUSH_PROVIDER=log`) until a Firebase key is set (`PUSH_PROVIDER=fcm` + `FIREBASE_CREDENTIALS_FILE`; check it with `python -m scripts.check_fcm`).

Then open http://127.0.0.1:8008/docs. The demo learner is `demo@devjourney.app`; the password is `DEMO_USER_PASSWORD` in `.env`. It has a 7-day learning streak, 8 completed Android topics (42%), bookmarks, two notes, Two Sum in progress and 4 goals (one done today). For the CMS, the seed also creates `editor@devjourney.app` (EDITOR) and `admin@devjourney.app` (ADMIN) with the same password. These are demo accounts only; a real server gets its first admin from `scripts/set_role.py`.

Tests use their own database (`TEST_DATABASE_URL`):

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python -m pyflakes app tests scripts alembic
```

### Phase 8: the whole stack in containers

Colima (or Docker Desktop) running; `.env` also holds `POSTGRES_PASSWORD`. Ports: nginx 8088, PostgreSQL 5448, Jaeger UI 16686, so the stack runs next to the development setup.

```bash
docker compose up --build -d
```

```bash
docker compose ps
```

Then http://localhost:8088/docs (through nginx, two replicas) and http://localhost:16686 (traces). `curl -i http://localhost:8088/api/v1/catalog` twice shows `X-Cache-Status: MISS`, then `HIT`. The load test (300 learners, 60 s, one replica restarted 25 s in):

```bash
.venv/bin/python -m scripts.load_mixed --db-url "postgresql+asyncpg://devjourney_api_user:<POSTGRES_PASSWORD>@127.0.0.1:5448/devjourney_db" --restart-at 25
```

```bash
docker compose down
```

Fuzz every endpoint (TEST database, its own server on 8018; exit 0 = nothing new beyond `scripts/fuzz_baseline.json`):

```bash
.venv/bin/python -m scripts.fuzz_api --seed 8008
```

Tracing in development: set `OTEL_ENABLED=true` in `.env` and run a Jaeger that accepts spans on localhost:4318 (the Compose one keeps 4318 inside its network):

```bash
docker run --rm -d --name jaeger-dev -p 16686:16686 -p 4318:4318 jaegertracing/jaeger:2.23.0
```

---

## Deployment (AWS EC2)

Runs on the same EC2 instance as SpendWise and the other APIs: one Nginx site with HTTPS, one path per API. This API lives at **`https://<domain>/devjourney/`**, as the `devjourney-api` systemd service on `127.0.0.1:8008`, with the arq worker as `devjourney-worker` and the server's own Redis. One-time setup is `deploy/ec2/setup_server.sh`; after that every deploy (migrations, then the catalog from `content/`) is one command from your Mac:

```bash
ssh spendwise-ec2 'sudo bash /opt/devjourney/devjourney-api/deploy/ec2/deploy.sh'
```

Steps, the Neon URL change for asyncpg, push notifications and what runs compared with docker-compose.yml: **[docs/DEPLOY_EC2.md](docs/DEPLOY_EC2.md)**.

---

## API

Paths sit under `/api/v1` (except the health checks). Errors use one shape: `{"code", "detail", "errors"?, "requestId"}`.

| Method | Path | Auth | What it does |
| --- | --- | --- | --- |
| POST | `/auth/register` | – | Create an account (+ default settings). Rate limited per IP |
| POST | `/auth/login` | – | Form login → access + refresh token. Send `X-Installation-Id` |
| POST | `/auth/refresh` | – | Rotate the refresh token (reuse kills the family) |
| POST | `/auth/logout` | – | Revoke the session (always 204) |
| GET / PATCH | `/me` | ✓ | Your profile; PATCH changes the name |
| GET | `/me/devices` | ✓ | Your signed-in devices |
| PUT / DELETE | `/me/devices/{installationId}` | ✓ | Register / forget a device and its FCM push token |
| GET / PATCH | `/settings` | ✓ | Time zone, daily reminder on/off + time (`"HH:MM"`), streak alert, weekly summary, selected roadmap |
| GET | `/catalog` | – | The whole published catalog (cached, see above) |
| GET | `/roadmaps`, `/roadmaps/{id}` | – | Roadmap cards with computed counts and hours; one roadmap with sections and topics |
| GET | `/topics/{id}` | – | One topic: objectives, resources, challenges, prerequisites, what it unlocks, previous/next in path order |
| GET | `/catalog/changes?since=N` | – | Only what changed after release N (upserts + removals); 409 `CATALOG_RESYNC` |
| GET | `/resources?type=&topicId=` | – | Resources, filtered |
| GET | `/challenges?difficulty=&topicId=` | – | Challenges, filtered |
| GET | `/health`, `/ready` (no `/api/v1` prefix) | – | Liveness; readiness checks the database |
| PUT | `/me/progress/topics/{id}` | ✓ | `{completed, occurredAt}`, last write wins |
| POST | `/me/progress/batch` | ✓ | Up to 100 changes, all or nothing ("Mark section complete") |
| GET | `/me/progress` | ✓ | My completed topics and challenge attempts |
| PUT | `/me/challenges/{id}` | ✓ | `{status, solutionNotes, occurredAt}` (reopening allowed) |
| GET | `/me/roadmaps`, `/me/roadmaps/{id}` | ✓ | The catalog with my completion % and `isCompleted` / `isBookmarked` / `state` / `lockedBy` |
| GET | `/me/roadmaps/{id}/path` | ✓ | The roadmap in path order (every topic after its prerequisites): DONE / READY / LOCKED + why |
| GET | `/me/next?limit=` | ✓ | What to learn next: READY topics, ranked, each with its reasons; + reviews due |
| GET | `/me/reviews/due` | ✓ | Completed topics due for a spaced review (1, 3, 7, 21 days), most overdue first |
| POST | `/me/reviews/{topicId}` | ✓ | `{result: REMEMBERED \| FORGOT, occurredAt}` → the next review date (or graduated) |
| PUT / DELETE | `/me/bookmarks/topics/{id}`, `/me/bookmarks/resources/{id}` | ✓ | Add / remove (idempotent) |
| GET | `/me/bookmarks` | ✓ | My bookmarks, newest first |
| GET / PUT / DELETE | `/me/notes/{id}` | ✓ | Notes with the app's UUID; last write wins by `updatedAt`; soft delete |
| GET | `/me/notes?topicId=&limit=&cursor=` | ✓ | My notes, newest first, cursor pagination |
| GET | `/me/goals` | ✓ | My goals with the **current** period's count (a new day/week/month starts at 0 by itself) |
| PUT / DELETE | `/me/goals/{id}` | ✓ | Create/update (last write wins) / soft delete |
| PUT | `/me/goals/{id}/progress` | ✓ | MANUAL goals: `{count, occurredAt}` |
| GET | `/me/dashboard` | ✓ | Streak, today, active roadmap + next READY topic, reviews due, recent notes, open challenges, goals |
| GET | `/me/analytics?range=` | ✓ | `WEEK`, `MONTH`, `LAST_7_DAYS`, `LAST_30_DAYS`: every day + totals |
| GET | `/search?q=&kind=&limit=&offset=` | ✓ | Roadmaps, topics, resources, challenges and **your** notes, grouped and ranked, with highlighted titles and snippets; prefix while typing; `correctedQuery` ("did you mean") and `matchedAllWords` |
| GET | `/me/reminders` | ✓ | The three reminders: local time, next moment (UTC), last outcome; devices that can receive them |
| POST | `/me/reminders/test` | ✓ | A test notification to all my devices, now |
| POST | `/me/exports` | ✓ | "Download my data": 202, built by the worker (3 a day) |
| GET | `/me/exports`, `/me/exports/{id}` | ✓ | Status; when READY, a download link valid 15 minutes |
| GET | `/exports/{id}/download?expires=&signature=` | link | The ZIP (JSON + notes as Markdown); the signed link is the permission |
| POST | `/me/deletion` | ✓ | `{password}` → 202: the account is gone for you at once; the data follows in the background |
| GET | `/admin/draft`, `/admin/draft/diff` | editor | The draft: revision, problems, what would change |
| GET / PUT / DELETE | `/admin/draft/{kind}/{id}` | editor | Edit one roadmap / section / topic / resource / challenge (`If-Match`, `If-None-Match: *`) |
| POST / GET | `/admin/reviews`, `/admin/reviews/{id}` | editor | Submit the draft; read reviews with their diff |
| POST | `/admin/reviews/{id}/approve`, `/reject` | admin | Decide (never your own) |
| POST | `/admin/releases` | admin | Publish an approved review |
| GET / PUT | `/admin/users`, `/admin/users/{id}/role` | admin | Find accounts; change a role |
| GET | `/admin/audit` | admin | Who changed what, newest first |
| GET | `/admin/stats/activity?days=` | editor | Per day (up to 90): events, active learners, topics, challenges, reviews; + range totals |

**Offline writes (how the apps will use them):** the app updates its local database at once and queues the request in an outbox. The outbox sends it when online and retries on failure; that is safe because every write is idempotent and carries the time it happened on the phone. The server keeps the newest change per item, clamps future times to now, and refuses history writes older than 30 days (`OCCURRED_AT_TOO_OLD`).

**Which settings live on the server?** Only what the server needs or what should follow you to another device: time zone (for streaks and reminders), reminder on/off and time, selected roadmap. Theme, dynamic color and "first launch done" stay on the device, because they are about that phone, not about you.

---

## Project Structure

```
app/
  main.py                  FastAPI app, middleware, error handlers, lifespan
  core/                    config, async database, security (JWT, argon2), errors,
                           request-id middleware, rate limits, clock, http_cache (ETag/304),
                           sql_lists (PostgreSQL's 32,767-parameter limit)
  domain/                  pure rules, no database: content.py (the content files), content_diff.py,
                           client_time.py, periods.py, graph.py (cycles, path order, locked/ready),
                           search_text.py (query parsing, edit distance, highlights),
                           reminders.py (when, whether and what: DST-safe times, the rules, the texts)
  models/                  SQLAlchemy tables: accounts, catalog + releases, personal learning state,
                           search (the catalog's search index and vocabulary),
                           reminder schedules, data exports
  schemas/                 Pydantic request/response shapes (camelCase on the wire)
  repositories/            small query helpers for users, tokens, devices
  services/                the use cases: auth, account/settings, devices,
                           catalog_import (publish), catalog_service (read + snapshot),
                           progress, bookmarks, notes, learner views (/me/roadmaps),
                           goals, activity (streaks, per-day counts), insights (dashboard, analytics),
                           draft_service + review_service + audit (the CMS),
                           recommendation (path, /me/next), spaced_review,
                           search_index (kept in step with releases) + search_service,
                           reminder_service, push_delivery, export_service
  jobs/                    the arq worker (Phase 7): reminder_jobs, export_jobs, account_jobs,
                           maintenance_jobs (Phase 8: monthly partitions), worker.py
  api/                     routes + dependencies (DbSession, CurrentUser, services),
                           openapi_errors (the documented error responses), params (BIGINT_MAX)
  core/tracing.py          OpenTelemetry (Phase 8): spans for requests, SQL, Redis and jobs
content/                   the catalog, as YAML (see "The catalog")
scripts/                   import_content.py, seed_demo_data.py, set_role.py, measure_search.py,
                           measure_reminders.py, check_fcm.py, measure_partitions.py (50M events),
                           fuzz_api.py + fuzz_baseline.json (Schemathesis), load_mixed.py
alembic/                   migrations
deploy/nginx.conf          the proxy: load balancing + the catalog cache
deploy/ec2/                AWS EC2: setup_server.sh, deploy.sh, run.sh, systemd units (API + worker),
                           Nginx files, secrets template
Dockerfile, docker-compose.yml   one image; migrate, catalog, api x2, worker, proxy, db, redis, jaeger
tests/                     325 tests against a real PostgreSQL test database (+ Hypothesis property tests)
docs/                      roadmap, phase summaries, learning notes, DEPLOY_EC2
```

The layers are the same as ConnectHub's: **route → service → repository/SQL → database**. Android analogy: route = the screen's ViewModel entry point, service = a use case, repository = a DAO.

---

## One Request, Start to Finish: `GET /api/v1/topics/be-pg-indexing`

1. The **request-id middleware** gives the request an id (also returned as `X-Request-ID`, and logged).
2. FastAPI matches the route and builds `CatalogService` with a fresh `AsyncSession`.
3. `service.snapshot()` runs one query: the newest release number. If a snapshot for that release is already in memory, it is reused. If not, one coroutine builds it (an `asyncio.Lock` makes the others wait instead of all building it) inside a `REPEATABLE READ` transaction, so the five table reads see the same release.
4. `find_topic()` looks the topic up in the snapshot's dictionaries: no further SQL. Unknown → `404 NOT_FOUND`.
5. If the client sent `If-None-Match` with the current ETag → `304` with no body. Otherwise → `200` with the topic, its section and roadmap titles, resources, challenges and the previous/next topic ids, plus the cache headers.

---

## Design Decisions

- **One merged catalog** for both apps (see above).
- **Content as code (YAML in git)** first: reviewable diffs, history for free, no UI to build. Phase 4 adds the editor API; from then on the database draft is where editing happens, and the files are the bootstrap.
- **The publish is idempotent** (a content hash) and **serialized** (a PostgreSQL advisory lock, so two imports at once queue instead of both writing release N).
- **A composite foreign key** `topics(section_id, roadmap_id) → sections(id, roadmap_id)`: the database itself refuses a topic whose roadmap disagrees with its section's. It is `DEFERRABLE INITIALLY DEFERRED` (checked at COMMIT), so moving a section to another roadmap in one import works.
- **Objectives as a PostgreSQL `TEXT[]`** with `CHECK (cardinality BETWEEN 1 AND 6)`: a short ordered list that is always read with its topic doesn't need its own table.
- **Strong ETag per release**, not per response body: the release number already identifies the content, so no hashing on each request.
- **Snapshot per release, in memory.** A cache keyed by version never needs invalidating: release 2 simply gets a new key.
- **Wall-clock reminder time** (`"20:30"`, no date, no zone) + an IANA time zone: "remind me at 8:30 pm" must stay 8:30 pm after daylight-saving changes.
- **PATCH `/settings` knows "left out" from "null"** (`model_fields_set`): leaving `selectedRoadmapId` out keeps it, sending `null` clears it. `null` for a required field is refused with 422.
- **Last write wins by the phone's clock, per item** (Phase 2), with tombstones for uncompleted topics and deleted notes. Momentum's full sync engine isn't needed for these shapes.
- **State + append-only history:** `topic_progress` for "now", `learning_events` for "what happened when" (streaks in Phase 3). Un-completing no longer erases a day.
- **Two bookmark tables with real foreign keys** instead of Android's polymorphic `(targetId, targetType)`.
- **Removing catalog content never deletes learner history:** removed rows are **retired** (Phase 4). They leave the catalog and percentages, their rows stay for progress, events, notes and attempts, and only bookmarks on them are dropped.
- **If-Match on every draft edit** (412 stale, 428 missing): no lost updates between editors. **Reviews are pinned to a draft revision**, and the approver can't be the submitter.
- **One lock for every CMS write** (the publish advisory lock): no races on the draft revision, no deadlocks.
- **The draft is JSONB, the published catalog is typed tables:** the draft is read whole and checked by the same Pydantic models as the files; the published catalog is what gets queried.
- **`changed_in_release` on every catalog row** makes deltas one indexed query per table; retired rows are the tombstones.
- **My roadmaps in 3 queries**, whatever the progress: the catalog from memory plus one `UNION ALL` for my state.
- **Goals start over by themselves** (Phase 3): the current period is computed from now in the learner's time zone, and manual counts are stored per period. No midnight job.
- **Goals can count automatically** (topics, challenges, minutes) from the history, next to manual goals.
- **Streaks from the history** with gaps-and-islands SQL and today's grace; un-completing a topic never erases a learning day.
- **One "active roadmap" rule for both apps:** the selected roadmap, else the one you're furthest along in, else the first unfinished one.
- **Prerequisites are a graph across roadmaps** (Phase 5), stored as an edge table. Cycles are refused three times: by the content check, by the CMS on save, and by a recursive CTE at publish.
- **The path is a stable topological sort:** every topic after its prerequisites, otherwise exactly the editors' order. It's computed once per release, in the snapshot.
- **LOCKED is advice, not a wall:** a locked topic can still be completed (you may know it already, and an offline write must never bounce). Locked/ready is computed per request, never stored.
- **Recommendations are points + reasons**, so the apps can say *why* ("Next in Android", "Unlocks 3 topics").
- **Spaced review on a fixed ladder** (1, 3, 7, 21 days, then graduated), on the learner's calendar. A review keeps the streak but isn't a completion.
- **Search in PostgreSQL, not a search server** (Phase 6): weighted full-text search, measured at 2–45 ms on 32,000 documents and 220,000 notes, consistent with the catalog by construction.
- **A separate index table for the catalog, a generated column for notes:** the catalog changes only at publish and must show only published content, so its index is refreshed inside the publish transaction, only for the rows the release stamped. Notes change all day, so PostgreSQL recomputes their vector on every write.
- **"Did you mean" from published words only:** a vocabulary built from notes would leak them to other learners.
- **Highlight parts (`[{text, highlighted}]`), not offsets:** Kotlin, Swift and Python count string positions differently.
- **Reminders are an index scan** (Phase 7): each enabled reminder stores its next moment in UTC; a cron each minute claims only what's due (`FOR UPDATE SKIP LOCKED`) and recomputes the next moment from the wall clock (DST-safe). 1.5 ms per idle minute at 250,000 rows; 27,000 due in one minute in 7 s.
- **Reminders decide at send time, and at most once:** the rules see fresh facts (learned today? streak at risk?), the outcome is committed before the push, late ones are dropped, nudges are limited to one per kind per day with a quiet gap.
- **Exports behind a signed link** (HMAC, 15 minutes), so the phone's system downloader can fetch them without our login header; the files are written atomically and deleted after a day.
- **Account deletion is immediate for the user, asynchronous for the data:** sessions, devices and reminders end in the request; a job (with a sweeper) removes the rest.
- **Long id lists are one array parameter** (`= ANY($1)`) and big inserts are batched: PostgreSQL allows 32,767 parameters per statement (found by measuring a 10,000-topic catalog).
- **`learning_events` in monthly partitions** (Phase 8), measured at 50M rows: per-learner queries no faster (the B-tree does the work), VACUUM per month ~15× faster, old months detachable. A nightly job keeps 3 months ahead with `LIKE` + `ATTACH` (never `PARTITION OF`, which blocks every read); a DEFAULT partition catches mistakes.
- **BRIN for the date, B-trees for the learner:** 624 kB instead of 331 MB for "all learners, these days"; useless for user_id, so per-learner reads keep their B-tree.
- **Tracing off by default, on in Compose:** one trace from the request through SQL and Redis into the worker's job (the context rides in the job's arguments); `X-Trace-Id` on every response and `trace_id` in every log line.
- **The OpenAPI schema is a contract, checked by a fuzzer:** every error status is documented with the real error body; inputs are strict at the edge (no numbers as dates, no `false` as 0, BIGINT-bounded ids); validation comes before If-Match (RFC 9110).
- **nginx caches only the public catalog paths**, following the API's own Cache-Control/ETag (stampede lock, stale-while-revalidate); per-request headers are never cached. Two API replicas, so a restart drops no requests.

---

## Exercises

1. Add a sixth roadmap file (e.g. `06-devops.yaml`), run `--check`, then publish it. Which tests break, and why? What ETag does `/catalog` return now?
2. Introduce a mistake in two different files at once (a typo'd key and an `http://` link). Confirm `--check` reports both.
3. In `psql`, try to `UPDATE topics SET roadmap_id = 'ios' WHERE id = 'android-room'` and `COMMIT`. Which constraint stops you, and when?
4. Why does `/roadmaps/cobol` return 404 even when the request carries the current ETag? What could go wrong if it returned 304?
5. Run two `import_content` commands with different notes at the same moment. What do you expect, and what protects it?
6. Complete a topic with `occurredAt` one hour ago, then send `"completed": false` with a time two hours ago. What does the response say, and why? Which field tells the app that its change lost?
7. Remove `sorted(...)` in `ProgressService.set_topics` and run `pytest -k deadlock`. Read PostgreSQL's error, then explain the fix.
8. Run `EXPLAIN ANALYZE` on the notes list query for one user. Does it use `ix_notes_user_live_updated`? Is there a Sort step?
9. Create a DAILY TOPICS goal, complete a topic, then move the test clock past midnight (`frozen_clock.set(...)`). Which row was reset? (Trick question.)
10. Run the streak query from `app/services/activity.py` in `psql` for the demo learner without the final `GROUP BY`. Look at the `island` column.
11. Change the demo learner's time zone to `Pacific/Kiritimati` (UTC+14). Does the dashboard's `today` change? Do past learning days move? Why not?
12. Log in as `editor@devjourney.app` and `admin@devjourney.app` in two Swagger tabs. Both load `android-room`, then both save. Which one gets 412, and what should its client do next?
13. Delete a topic's resource in the draft, then the topic, submit, approve as the admin and publish. Call `/catalog/changes?since=<previous release>`. What's in `removals`? Does the demo learner's streak change?
14. Insert a new topic at position 0 of a section and publish. How many topics does the delta contain, and why? (See "Future Improvements" in the Phase 4 summary.)
15. Approve a review, then edit any draft entity, then publish. Which error do you get, and what would go wrong without it?
16. In the CMS, make `ai-prompt-basics` need `ai-langchain`. Read the error's cycle. Then try to delete `ai-agents-tools`.
17. In `app/domain/graph.py`, replace the heap in `topological_order` with a plain list (`pop(0)`). Which Hypothesis test fails, and what's the smallest graph it prints?
18. As the demo learner, call `/me/next`, complete the first item, and call it again. Which reasons changed, and why?
19. Complete a topic, then review it with REMEMBERED on its due day four times (move the test clock). What is `dueOn` after each step? What happens on a fifth review?
20. Run `CYCLE_SQL` from `app/services/catalog_import.py` in `psql` after inserting a looping edge inside a transaction. Look at the `path` column, then `ROLLBACK`.
21. In `psql`, compare `SELECT to_tsvector('devjourney_search', 'Kotlin Coroutines & Café')` with `to_tsvector('simple', …)`. Which words changed, and which disappeared?
22. Search for `corou`, then `corou ` (with a space), then `-corou`. Explain each answer from `parse_query`.
23. Run the catalog query from `SearchService` with `EXPLAIN ANALYZE` for a common word. Where is the time spent? Then remove the `in_page` condition around `ts_headline` and compare.
24. Rename the section `android-kotlin` in the CMS and publish. Which `search_documents` rows have a new `xmin`? Why those?
25. Run `scripts/measure_search.py --small`, then drop `ix_notes_search` and run the notes EXPLAIN by hand. When does PostgreSQL still find your notes fast, and why?
26. Compute `next_fire_at(DAILY, "America/New_York", time(2, 30), after=...)` for the night of 2027-03-14. What local time comes back, and why not 02:30?
27. Set the demo learner's daily reminder two minutes from now, run the worker, and watch `GET /me/reminders`. Then complete a topic and do it again. Which outcome do you get?
28. Stop the worker for 5 minutes around a reminder's time, then start it. Then do it for 35 minutes. What do `lastOutcome` and the worker log say each time?
29. Take a download link, change one character of `expires`, and request it. Then compute the right signature yourself with `hmac` in Python. Why can't a client do that?
30. In `send_reminder`, move the text building (`_message`) back before the first commit and run `test_the_weekly_summary`. Read the error, then explain what it would have broken in production.
31. Run `EXPLAIN SELECT count(*) FROM learning_events WHERE local_date >= current_date - 7` and then without the `WHERE`. How many partitions does each plan read? Now try `WHERE occurred_at >= now() - interval '7 days'`: why are no partitions pruned?
32. In `app/jobs/account_jobs.py`, remove `user_id = :user_id AND` from the outer learning-events DELETE and run `scripts/measure_partitions.py --small`. Compare the deletion lines, then read both plans.
33. Start the Compose stack, call `POST /api/v1/me/exports` through nginx and open its `X-Trace-Id` in Jaeger. Which span is the job, which process ran it, and how long did the job wait in Redis?
34. Remove `ClientDateTime` from `NoteWrite.updated_at` (back to `AwareDatetime`) and run `scripts/fuzz_api.py`. What does Schemathesis report, and what date did `"updatedAt": 0` become?
35. Run the load test with `--restart-at 25` twice: once as is, once with `proxy_next_upstream off;` in `deploy/nginx.conf` (recreate the proxy; `error timeout` is nginx's default, written out for clarity). Compare the 5xx column and the timeline.
