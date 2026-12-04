# Phase 8 Summary: Production (Partitions, Tracing, Fuzzing, Containers)

## Phase Goal

Make DevJourney ready for real traffic and real data, and prove it with measurements, not hopes:
- **A history table that can grow for years:** `learning_events` split into monthly partitions with a BRIN index, measured at **50 million events**.
- **See one request end to end:** OpenTelemetry traces from the API through PostgreSQL and Redis into the worker's job, shown in Jaeger.
- **Let a machine attack the API:** Schemathesis generates thousands of requests from the OpenAPI schema and checks every answer.
- **Run it like production:** Docker Compose with nginx (load balancing + a shared catalog cache), two API replicas, the worker, PostgreSQL, Redis and Jaeger; a load test, including a rolling restart.

## What Was Implemented

### 1. Monthly partitions + BRIN on `learning_events`

**Migration `8331a748fc13`** (an existing table can't become partitioned in place):
1. rename the old table, its primary key and its identity sequence (index and sequence names are global in a schema);
2. create `learning_events` with `PARTITION BY RANGE (local_date)`; the primary key becomes `(id, local_date)` (a unique key must contain the partition key);
3. create one table per month from the oldest event to 3 months ahead, plus `learning_events_default`;
4. copy the rows with `OVERRIDING SYSTEM VALUE` (ids kept), `setval` the new sequence, build the indexes, drop the old table, `ANALYZE`.

The downgrade does the reverse. It was run down and up on the dev database; `alembic check` is clean (`alembic/env.py` ignores the partition tables, which the models don't list).

**Indexes:**
- B-tree `(user_id, occurred_at)` and `(user_id, local_date)`: every per-learner query (streak, analytics, export);
- **BRIN `(local_date)`**: date ranges over everyone (the new admin stats). 624 kB at 50M rows, where a B-tree on the same column was 331 MB.

**Keeping months ahead** (`app/services/event_partitions.py`, job `maintain_partitions`, nightly at 03:17 and at worker start):
- creates the current month to +3 months, plus any month whose rows ended up in DEFAULT;
- `CREATE TABLE ... (LIKE learning_events INCLUDING DEFAULTS INCLUDING CONSTRAINTS)` then `ATTACH PARTITION`: SHARE UPDATE EXCLUSIVE on the parent, so reads and writes continue. (`CREATE TABLE ... PARTITION OF` takes ACCESS EXCLUSIVE: every streak query would wait.)
- rows already in DEFAULT for that month are moved first (`DELETE ... RETURNING` into the new table), in the same transaction;
- an advisory lock makes two runs at once queue instead of race.

**The deletion job changed** (`app/jobs/account_jobs.py`): its batch `DELETE ... WHERE (id, local_date) IN (subquery)` became a hash join over a sequential scan of every month after partitioning. Repeating `user_id = :user_id` on the outer query fixed it (numbers below). The same fix went into the notes batch.

**`GET /admin/stats/activity?days=1..90`** (editor): per day, events, active learners, topics, challenges, reviews; plus the range totals ("active learners" counted once over the range). One `GROUPING SETS ((local_date), ())` scan reads only the months involved; quiet days are filled with zeros.

### 2. OpenTelemetry tracing (`app/core/tracing.py`)

- **Off by default** (`OTEL_ENABLED=false`): development and tests pay nothing. Compose turns it on.
- **API:** a SERVER span per request (FastAPI instrumentation; `/health` and `/ready` excluded), CLIENT spans for every SQL statement (SQLAlchemy) and Redis command.
- **Into the worker:** `enqueue()` adds a `trace_context` argument (W3C `traceparent`); `traced_job()` wraps every job and cron and opens a CONSUMER span `job <name>` under it. One trace = request → SQL → enqueue → job → its SQL.
- **Sampling:** `ParentBased(root=SkipOrphanClientSpans(ratio))`: the decision is made once, at the root, and children follow. Root CLIENT spans are dropped: a pool ping or a stray query outside any request isn't work anyone asked for.
- **Export:** OTLP over HTTP, `BatchSpanProcessor` (a background thread): a request never waits for Jaeger.
- **Logs and responses carry the trace id:** `trace_id` in every log line, `X-Trace-Id` on every response. From a bug report to the exact trace.
- **A trap found by the tests:** the SQLAlchemy instrumentation declares `sqlalchemy < 2.1` (we run 2.1.9) and silently instrumented NOTHING, with one log line. `skip_dep_check=True`, and `tests/test_tracing.py` checks that SQL spans really appear.

### 3. Schemathesis fuzzing (`scripts/fuzz_api.py`)

Fresh tables in the TEST database + the catalog + an ADMIN account; the API on 127.0.0.1:8018 (rate limits off, Redis db 13); `st run --checks all` with the admin's token; reports (JUnit, HAR) in `var/fuzz/`. `POST /me/deletion` is excluded (it would delete the account doing the fuzzing).

**Run 1: 102 unique failures.**

| What | Count | Fix |
| --- | --- | --- |
| 500: `\u0000` in text (PostgreSQL can't store NUL) | 1 | `DBAPIError` handler: SQLSTATE 22021/22P05 → 422 "Text can't contain the NUL character" |
| 500: non-ASCII export signature (`hmac.compare_digest` refuses non-ASCII str) | 1 | `signature` must match `^[0-9a-f]{64}$`; compare bytes |
| Undocumented status codes | 45 | `app/api/openapi_errors.py`: `errors(401, 404, ...)` on routers and routes |
| Error bodies not matching the schema | 38 | `ErrorResponse` (`detail, code, errors[], requestId`) documented; FastAPI's `HTTPValidationError` is gone |
| `405` without the right `Allow` header | 4 | Built from the OpenAPI paths (FastAPI 0.165 doesn't flatten included routers) |
| Settings: `null` offered for never-null fields | (in the 38) | Non-optional types with a default; `null` still refused |
| Business rules the schema can't express | 13 | → the baseline |

**Run 2: 22 failures; run 3 found more, all fixed:**

| What | Fix |
| --- | --- |
| 500: `?before=9223372036854775808` (BIGINT overflow in asyncpg) | `le=BIGINT_MAX` (`app/api/params.py`) on `before` and `/catalog/changes?since` |
| `occurredAt=0.5`, `"updatedAt": 0`, then `7.5e-238`: numbers read as Unix time | `ClientDateTime` (`app/schemas/common.py`): an ISO-8601 instant with its offset, nothing else |
| `If-Match:` (empty) accepted | `min_length=1` on If-Match / If-None-Match |
| Draft PUT: `"position": false` read as 0, and the ETag checked before the body | `StrictInt`; the content check runs before the lock and the ETag (RFC 9110 §13.2.1: a request that's wrong anyway is a 422, not a 412) |

**The baseline** (`scripts/fuzz_baseline.json`, 21 entries): the failures we read and accepted. All are the API being right about rules a schema can't express:
- a time zone that is a string but no IANA zone (`"000"`): 422;
- `occurredAt` more than 30 days old: `OCCURRED_AT_TOO_OLD`;
- a made-up cursor, the same topic twice in a batch, an unknown topic on a note, a reserved e-mail domain (`.test`);
- the CMS: a stale or made-up If-Match (412), no precondition (428), `data` breaking the content rules, nothing to review, a whitespace-only reject comment;
- no push device for a test reminder; NUL in a query string;
- one false positive: Schemathesis calls `reminderTime` "required" in PATCH `/settings`, but the schema has no `required` list (`tests/test_fuzz_findings.py` checks that).

Schemathesis records an entry as (operation, check, status), so the baseline hides only those combinations. **A lesson:** `--update-baseline` adds whatever the run found, and once it added a real bug (the `7.5e-238` datetime). It was caught by reading the file. Update it only after reading every new failure.

**Final:** 3 seeds × 100 examples per operation: 6,840 + 6,473 + 6,663 generated requests, **0 new failures**. Warnings left: 8 operations mostly answer 404 (no ids to reach them, e.g. `/admin/reviews/{id}`), and some "mostly rejected" operations (the business rules above).

### 4. Containers (`Dockerfile`, `docker-compose.yml`, `deploy/nginx.conf`)

| Service | What |
| --- | --- |
| `proxy` | nginx 1.28 on :8088: round robin over the replicas (Docker DNS re-resolved every 5 s), keep-alive upstream, the **catalog cache** |
| `api` ×2 | One Uvicorn process each, no published port; pool 10 + 10 |
| `worker` | arq; pool 10 + 0 (= its 10 jobs); mounts `secrets/` read-only for FCM |
| `migrate` | `alembic upgrade head`, once, then exits |
| `catalog` | publishes `content/` (a no-op when unchanged), once |
| `db` | PostgreSQL 18 with `pg_stat_statements`; 127.0.0.1:5448 |
| `redis` | Redis 8 with AOF |
| `jaeger` | Jaeger 2.23 all-in-one; UI on 127.0.0.1:16686 |

**The catalog cache:** only `/catalog`, `/roadmaps`, `/topics`, `/resources`, `/challenges` (never `/me/...`). nginx follows the API's `Cache-Control: public, max-age=300` + ETag:
- `proxy_cache_lock`: 500 apps miss at once → ONE request reaches the API;
- `proxy_cache_background_update` + `use_stale updating`: stale-while-revalidate;
- `proxy_cache_revalidate`: refreshes with If-None-Match, so the API's answer is a body-less 304;
- `X-Cache-Status` for curl and the load test;
- per-request headers (`X-Request-ID`, `X-Trace-Id`) are hidden from cached answers; nginx adds its own `X-Request-ID` (see Findings).

**Differences from ConnectHub's setup:** one-shot `migrate` and `catalog` services (the replicas start only after both succeed), Jaeger instead of Prometheus, no WebSocket upgrade handling (DevJourney has no Socket.IO), an nginx cache, a shared `exports` volume (the worker writes ZIPs, the API serves them).

## Measured

### 50 million events (`scripts/measure_partitions.py`)

730 days, 200,000 learners with a skewed activity (power learners and occasional ones), 68,500 events a day, in the TEST database (schema `measure`). Plain table vs partitioned, same data. Run twice (the learners are random each time); the tables show run 2, with run 1 in brackets where it differs.

| | Plain | Partitioned |
| --- | --- | --- |
| Load 50,005,000 rows | 156 s | copy 70 s (25 months, PK built while loading) |
| Indexes built | PK 31.5 s, (user_id, local_date) 42.1 s, (local_date) 12.8 s | (user_id, local_date) 76.4 s, BRIN 7.1 s |
| First VACUUM ANALYZE | 11.1 s | 37.0 s |
| Table + indexes | 8,238 MB | 8,341 MB |
| Primary key | `(id)` 1,071 MB | `(id, local_date)` 1,503 MB |
| Date index | B-tree 331 MB | **BRIN 624 kB** |
| One month (table + indexes) | – | 343 MB |

| Query (warm, median of 5) | Plain | Partitioned |
| --- | --- | --- |
| Streak, power learner (~14,500 events) | 6.16 ms [5.89] | 9.35 ms [5.68] |
| Streak, regular / occasional learner | 0.23–0.33 ms [0.44–0.82] | 0.34–0.45 ms [0.46–0.56] |
| One week, any learner | 0.07–0.39 ms | 0.10–0.24 ms |
| Export, power learner | 19.09 ms [15.90] | 17.28 ms [14.33] |
| All learners, last 30 days | 726 ms [654] with the B-tree; 7,634 ms full scan | 954 ms [868] pruning; 991 ms [898] + BRIN |
| All learners, last 7 days | **142 ms** with the B-tree; 4,800 ms full scan | 304 ms pruning; **188 ms** + BRIN |
| Deletion batch (5,000 rows of one learner) | 1,162 ms [875] | 1,033 ms [879] → **49.5 ms [41.7]** with `user_id` outside |
| VACUUM after 10,000 deletes | 375 ms [256] | **24 ms [19]** (one month) |

**Reading it:**
- **Per-learner queries don't get faster.** The `(user_id, local_date)` B-tree does the work either way. The power learner's streak visits all 26 partitions' indexes (26 scans in the plan): 6–9 ms partitioned vs ~6 ms plain, within run-to-run noise for everyone else.
- **Ranges over everyone:** pruning reads only the touched months, but a whole month even for 7 days. That's where BRIN pays: 304 → 188 ms for 7 days (it skips the month's other blocks), nothing for 30 days (two whole months are read anyway). The plain table's B-tree on the date is still the fastest (142 ms) because it reads exactly those rows, for 331 MB of index, on every insert.
- **What partitions really buy is maintenance:** VACUUM, index rebuilds and autovacuum work per month (~15× faster here); old months stop changing; a month can be detached or archived in one statement instead of a 50M-row `DELETE`.
- **The cost:** a wider primary key (+432 MB), a slower first VACUUM ANALYZE (37 vs 11 s), every query without `local_date` visits every month, and **write paths must be re-measured** after partitioning (the deletion batch).

### The Compose stack under load (`scripts/load_mixed.py`)

300 simulated learners, each with ~60 days of history, one action every ~1 s (dashboard 22 %, catalog with If-None-Match 12 %, progress 15 %, roadmap, next, notes, search, analytics, reviews, topic). Colima, 4 CPUs, 6 GB, everything on one MacBook.

| Run | Requests | 5xx / 429 / network | Steady-state p50 / p95 |
| --- | --- | --- | --- |
| Tracing on (100 %) | 17,327 in 61 s = **282/s** | 0 / 0 / 0 | ~8 ms / 20–30 ms |
| Tracing sampled at 0 | 17,478 in 62 s = 283/s | 0 / 0 / 0 | ~7–8 ms / 13–25 ms |
| One replica restarted at 25 s | ~280/s | **0 / 0 / 0** | see the timeline |

- **The catalog cache:** 2,828 HITs, 68 MISSes (**97.7 %** served by nginx). 1,718 catalog checks were a body-less 304. One run crossed the 5-minute max-age: 68 answers were `STALE` (served while one background request refreshed the copy).
- **Tracing cost:** under 1 ms of p50, within the noise of this machine.
- **The database isn't the bottleneck:** `pg_stat_statements` shows every hot query under 0.25 ms on average (streak 0.09 ms, event insert 0.16 ms, search 0.24 ms). The time is Python in two Uvicorn processes sharing 4 CPUs with everything else.

**Rolling restart** (timeline, p50 / p95 per 5 s):

| Seconds | 10–25 | 25–30 | 30–35 | 35–40 | 40–45 | 45–50 | 50–60 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| p50 ms | 8 | 118 | 70 | 17 | 9 | 21 | 8–9 |
| p95 ms | 18–27 | 606 | 283 | 248 | 795 | 282 | 29–105 |

`docker stop` took 0.7 s (in-flight requests finished; Uvicorn's graceful shutdown). nginx logged 4 "connection reset" from the stopping replica and **retried those GETs on the other one**: no request failed. Learners noticed ~20 s of slower answers: one replica carrying everything, then the new one warming up (pool connections, first requests). An earlier run without the per-kind counters had 4 client-side network errors that the re-run didn't reproduce.

## Backend Concepts Demonstrated

- Declarative RANGE partitioning, partition pruning, DEFAULT partitions, `ATTACH PARTITION` lock levels
- Online table restructuring in a migration (rename, copy with `OVERRIDING SYSTEM VALUE`, `setval`)
- BRIN vs B-tree: size, correlation with physical order, when each wins
- `GROUPING SETS` for per-day rows and a total in one scan
- Distributed tracing: spans, kinds, context propagation through a queue, head sampling, batch export
- Correlating logs, responses and traces with one id
- Contract testing with property-based fuzzing; a failure baseline
- Input strictness at the edge (Pydantic lax vs strict), BIGINT bounds, RFC 9110 precondition order
- Container images (non-root, layer order), one-shot init services, replicas, health checks, graceful shutdown
- A shared HTTP cache (lock, stale-while-revalidate, revalidation), cache key design, per-request headers in cached answers
- Load testing with latency timelines; rolling restarts

## Data Flow

```
App ──HTTP──► nginx :8088 ──┬─ public catalog path? ── cache HIT ──► answer (X-Cache-Status: HIT)
                            │                          MISS/stale ─┐
                            └─ everything else ────────────────────┴─► api replica 1 or 2
                                                                         │ SERVER span
                                                                         ├─ SQL (CLIENT spans) ──► PostgreSQL
                                                                         │                         learning_events
                                                                         │                         ├─ y2026m11
                                                                         │                         ├─ y2026m12 ◄─ today's writes
                                                                         │                         └─ default (empty)
                                                                         └─ enqueue + traceparent ──► Redis
                                                                                                       │
worker ◄──────────────────────────────────────────────────────────────────────────────────────────────┘
  CONSUMER span "job build_export" (same trace) ── SQL ──► PostgreSQL
  cron maintain_partitions (03:17): months ahead, empty DEFAULT

every process ──OTLP/HTTP (batched)──► Jaeger :4318 ──► UI :16686
```

## Important Files

| File | What |
| --- | --- |
| `alembic/versions/..._8331a748fc13_partition_learning_events_by_month.py` | The migration |
| `app/services/event_partitions.py` | Creating months safely (LIKE + ATTACH, moving rows out of DEFAULT) |
| `app/jobs/maintenance_jobs.py` | The nightly `maintain_partitions` job |
| `app/services/activity_stats.py` | `/admin/stats/activity` (GROUPING SETS, BRIN-friendly range) |
| `app/core/tracing.py` | Setup, sampler, `traced_job`, trace ids |
| `app/api/openapi_errors.py`, `app/schemas/errors.py` | Documented error responses |
| `app/api/params.py` | `BIGINT_MAX` |
| `app/schemas/common.py` | `ClientDateTime` |
| `scripts/measure_partitions.py` | The 50M measurement |
| `scripts/fuzz_api.py`, `scripts/fuzz_baseline.json` | Fuzzing + the accepted failures |
| `scripts/load_mixed.py` | The load test (timeline, cache status, rolling restart) |
| `Dockerfile`, `docker-compose.yml`, `deploy/nginx.conf` | The stack |
| `tests/test_partitions.py`, `test_activity_stats.py`, `test_tracing.py`, `test_fuzz_findings.py` | 21 new tests |

## Important Classes

- `SkipOrphanClientSpans` (sampler): drops spans that would start a trace from a CLIENT call.
- `traced_job(function)`: wraps an arq job; continues the caller's trace from `trace_context`.
- `ensure_partitions(connection, today, months_ahead)`: idempotent, safe to run concurrently.
- `ClientDateTime`: an `AwareDatetime` that refuses numbers.
- `ErrorResponse` / `FieldError`: the one error shape, now in the schema.

## Interview Notes

- **"When would you partition a table?"** When it's large AND you query or maintain it by a range (time). Not for single-row lookups by another key: the per-learner queries here stayed the same at 50M rows. The wins were VACUUM per month (~15× faster), detaching old data, and range scans that touch only a few months.
- **"What breaks when you partition?"** Unique keys must include the partition key; queries without it visit every partition; plans change (our deletion batch went from milliseconds to ~1 s until the user filter was repeated); someone must create future partitions; DDL lock levels matter.
- **"BRIN or B-tree?"** BRIN when the column follows the physical order (append-only timestamps): kilobytes instead of hundreds of MB. Useless for random keys. With monthly partitions it competes with pruning, so it helps only ranges smaller than a month.
- **"How do you follow a request into a background job?"** Inject the trace context (W3C traceparent) into the job's payload; extract it in the worker and open a CONSUMER span under it.
- **"What does fuzzing find that tests don't?"** The gap between the documented contract and the code: undocumented statuses, inputs the database rejects, lax parsing. Our tests checked what we thought of; Schemathesis sent `7.5e-238` as a date.
- **"How do you deploy without dropping requests?"** Several replicas behind a proxy that retries idempotent requests on connection errors, graceful shutdown on SIGTERM, health checks before traffic; and expect a latency bump while capacity is reduced.

## Findings

1. **Partitioning made the deletion batch ~29× slower at 2M rows** (6.1 → 174.6 ms) and stayed ~1 s at 50M (5,000 rows: 1,033 ms partitioned, 1,162 ms plain), until `user_id = :user_id` was repeated outside the subquery (49.5 ms, faster than the plain table).
2. **The SQLAlchemy instrumentation did nothing** on SQLAlchemy 2.1 (version check). Only a test that looks for SQL spans catches it.
3. **Fuzzing found 3 different 500s** (NUL, non-ASCII signature, BIGINT overflow) and many contract gaps; and that Pydantic reads `"7.5e-238"` as a date.
4. **A cached answer repeated someone else's request id.** Per-request headers must not be cached.
5. **Editing `deploy/nginx.conf` didn't reach the container:** a single-file bind mount follows the inode, and the editor wrote a new file. `docker compose up -d --force-recreate proxy`.
6. **The load script guessed a column** (`retired_at` instead of `retired_in_release`): scripts that talk SQL directly need the same care as the app.
7. **Any client could pick its own IP (found later, by RoamReady's Phase 8, which copied this nginx.conf).** nginx APPENDED to the client's `X-Forwarded-For` (`$proxy_add_x_forwarded_for`), and Uvicorn (`--forwarded-allow-ips '*'`) takes the FIRST entry, so `X-Forwarded-For: 1.2.3.4` became the client's IP and every request got a fresh per-IP login limit. Fixed: `proxy_set_header X-Forwarded-For $remote_addr;` (overwrite). Checked on the Compose stack: 25 failed logins, each with a different spoofed header and a different email, answered 20 × 401 then 429 from #21 on; the old header shape (`10.88.N.1, <nginx>`), sent straight to a replica, got 25 × 401 and no 429.
8. **A rolling restart of BOTH replicas can leave nginx no live upstream (also found by RoamReady).** A replica that refuses a connection is skipped for `fail_timeout`, 10 s by default. In RoamReady, Docker saw the restarted replica healthy after ~6 s, nginx still skipped it, and restarting the second one then gave 753 × 502 "no live upstreams". Our load test restarted only one replica, so it never showed. Fixed: `max_fails=1 fail_timeout=3s` on the upstream server (not re-measured here).

## Learning Checklist

- [ ] I can explain why the primary key became `(id, local_date)`.
- [ ] I can say which lock `ATTACH PARTITION` takes, and why we don't use `PARTITION OF`.
- [ ] I can read an `EXPLAIN` and tell whether partitions were pruned.
- [ ] I know when BRIN helps and when it's useless.
- [ ] I can follow one trace from a request into a job in Jaeger.
- [ ] I can explain head sampling and why children follow the root.
- [ ] I can run Schemathesis, read a failure, and decide: fix or baseline.
- [ ] I can explain RFC 9110's precondition order (422 before 412).
- [ ] I can explain each nginx cache directive and why `/me` paths are never cached.
- [ ] I can read a latency timeline from a rolling restart.

## Future Improvements

- **Detach and archive old months** (e.g. > 2 years) to cheap storage; the streak only needs recent ones.
- **Tail sampling** in an OpenTelemetry Collector (keep every error trace, 5 % of the rest) instead of a head ratio.
- **Metrics** (request rate, latency histograms, queue depth) with Prometheus next to the traces, as ConnectHub has.
- **Schemathesis in CI** with the baseline, and OpenAPI links so it can reach `/admin/reviews/{id}`.
- **Slow-start for a restarted replica** (nginx Plus `slow_start`, or a warm-up request before the health check passes).
- **A CDN** in front of the catalog paths, with the same Cache-Control.

## How to Run

```bash
.venv/bin/python -m scripts.measure_partitions --small
```

```bash
.venv/bin/python -m scripts.fuzz_api --seed 8008
```

```bash
docker compose up --build -d
```

```bash
.venv/bin/python -m scripts.load_mixed --db-url "postgresql+asyncpg://devjourney_api_user:<POSTGRES_PASSWORD>@127.0.0.1:5448/devjourney_db" --users 300 --duration 60 --restart-at 25
```

```bash
docker compose down
```

Jaeger: http://localhost:16686 (service `devjourney-api`, then a trace with `job build_export`). Every response's `X-Trace-Id` finds its trace.
