# Phase 1 Summary: Foundation, Accounts and the Published Catalog

## Phase Goal

Stand up the async backend and give both apps **one shared, published catalog** (5 roadmaps, 27 sections, 67 topics, 24 resources, 12 challenges) that they can download once and refresh cheaply with HTTP caching. Add accounts, devices and server-side settings so Phase 2 can attach personal progress to the catalog.

## What Was Implemented

**Foundation (ported from ConnectHub, trimmed):**
- async config, engine and sessions, the error shape with `requestId`, the request-id middleware, logging, an injectable clock;
- JWT access tokens + rotating refresh tokens with reuse detection, argon2 passwords, the installation id header;
- device registration (`PUT/DELETE /me/devices/{installationId}`) and a database-backed rate limiter;
- `/health` and `/ready`.

**Accounts:**
- `users` without the ConnectHub `@handle` (DevJourney has no public profiles);
- `user_settings`, created with the account: `time_zone` (IANA, default UTC), `reminder_enabled`, `reminder_time` (wall clock), `selected_roadmap_id`;
- `GET/PATCH /me`, `GET/PATCH /settings`. PATCH separates "left out" from `null`.
- Sign-up race: two sign-ups with one email at the same moment → one 201, one `409 EMAIL_TAKEN` (the UNIQUE index decides, the service turns the `IntegrityError` into a clean error).

**The catalog:**
- `content/` YAML files: the merge of both apps' catalogs (the README explains what and why).
- `app/domain/content.py`: Pydantic rules for the files; every problem reported at once, with file names.
- Tables `roadmaps`, `sections`, `topics`, `resources`, `challenges`, `catalog_releases`, one Alembic migration.
- `scripts/import_content.py` (`--check`, `--note`): idempotent publish to numbered releases, in one transaction, under an advisory lock.
- Public reads: `/catalog`, `/roadmaps`, `/roadmaps/{id}`, `/topics/{id}`, `/resources`, `/challenges`, with strong ETag, `If-None-Match` → 304, `Cache-Control: public, max-age=300`, `X-Catalog-Release`.
- An in-memory snapshot per release: after the first request, any catalog endpoint costs one SQL query.

**Seed:** `scripts/seed_demo_data.py` publishes the catalog and creates the demo learner (time zone Asia/Karachi, Android roadmap selected).

**Tests:** 73, against a real PostgreSQL test database (auth 15, devices, account, content, catalog import, catalog API).

**Improvements I added beyond the plan:**
- **Estimates are computed** from topic minutes (`estimatedMinutes`, `estimatedHours` rounded up) instead of being typed into the files, so they can't go stale.
- **Previous/next topic** on Topic Detail (within the roadmap, across sections): a "Next topic" button for the apps without extra logic.
- **`CATALOG_NOT_PUBLISHED`** (404) on a fresh server, with a hint to run the import, instead of an empty catalog that looks valid.
- **`https://`-only links** and **1–6 unique objectives** enforced by the content checker.
- A **query-count test** that proves the snapshot cache works (6 queries to build, then 1 per request).

**Moved to a later phase:** the plan said the demo learner would get the apps' demo state (a 7-day streak, notes, goals). Those tables only exist from Phases 2 and 3, so the seed grows there; Phase 1 seeds the account and settings.

## Backend Concepts Demonstrated

1. **Shared content vs personal state.** Catalog rows contain nothing about any user. Personal state (Phase 2) points at catalog ids.
2. **Content as code.** The source of truth is reviewed YAML in git; the database is a published copy of it.
3. **Validation that reports everything.** Collect all problems into a list, raise one `ContentError` at the end, like a compiler.
4. **Idempotency by content hash.** SHA-256 of the normalized content: comments and quoting don't change it; text does. Same hash as the newest release → no new release.
5. **Upsert:** `INSERT … ON CONFLICT (id) DO UPDATE SET col = excluded.col`. `excluded` is the row that was refused.
6. **Delete what disappeared,** children first (resources → topics → sections → roadmaps), in the same transaction.
7. **Atomic publish through MVCC.** Readers see the last committed state, so a release appears all at once.
8. **Advisory locks.** `pg_advisory_xact_lock(4242)` is a named mutex inside PostgreSQL, released automatically at COMMIT/ROLLBACK. It serializes imports without locking any table.
9. **Composite + deferred foreign keys.** `topics(section_id, roadmap_id) → sections(id, roadmap_id)` keeps a topic's roadmap consistent with its section's, and `DEFERRABLE INITIALLY DEFERRED` moves the check to COMMIT so a multi-statement move is allowed.
10. **PostgreSQL arrays + CHECK.** `objectives TEXT[]` with `CHECK (cardinality(objectives) BETWEEN 1 AND 6)`.
11. **HTTP conditional requests.** Strong ETag, `If-None-Match` with weak comparison, `*`, lists of tags; 304 repeats the validators; `Cache-Control: public`.
12. **Caching keyed by version.** A cache whose key includes the release number never needs invalidation.
13. **Consistent multi-table reads.** `REPEATABLE READ` makes the 6 queries that build a snapshot see one moment.
14. **Thundering herd protection.** One `asyncio.Lock`: the first request builds the snapshot, the others wait and reuse it (double-checked after the lock).
15. **Pre-serialized responses.** `/catalog` returns bytes built once per release; no Pydantic work per request.
16. **PATCH semantics.** `model_fields_set` tells "not sent" from "sent as null".
17. **Wall-clock times + IANA zones.** A reminder at "20:30" stays at 20:30 local time across daylight-saving changes.

## Data Flow

**Publish:**
```
content/*.yaml
  → load_content()             parse YAML, Pydantic per file, cross-file checks   (ContentError: list of problems)
  → content.content_hash()     SHA-256 of the normalized JSON
  → import_content(db)         BEGIN
                                 pg_advisory_xact_lock(4242)          one import at a time
                                 newest release hash == ours? → ROLLBACK, "no change"
                                 upsert roadmaps, sections, topics, resources, challenges
                                 delete rows missing from the files (children first)
                                 INSERT catalog_releases (max + 1, hash, counts, note)
                               COMMIT                                  deferred FK checked here
```

**Read:**
```
GET /api/v1/catalog  (If-None-Match: "catalog-r1-f1")
  → CatalogService.snapshot()
        SELECT newest release                         1 query, every request
        snapshot for that release in memory?  yes → reuse
                                              no  → asyncio.Lock → REPEATABLE READ → 5 table reads → build
  → ETag matches? → 304 (no body)
  → else 200 with snapshot.catalog_json + ETag + Cache-Control + X-Catalog-Release
```

## Important Files

| File | Role |
| --- | --- |
| `content/roadmaps/*.yaml`, `content/challenges.yaml` | The catalog's source |
| `app/domain/content.py` | Rules for the content files, hash, counts |
| `app/models/catalog.py` | Catalog tables, composite FK, array CHECK |
| `app/models/user.py`, `user_settings.py`, `device.py`, `refresh_token.py` | Accounts |
| `app/services/catalog_import.py` | The publish |
| `app/services/catalog_service.py` | Snapshot cache and lookups |
| `app/core/http_cache.py` | ETag, If-None-Match, 304, Cache-Control |
| `app/api/routes/catalog.py` | Public catalog endpoints |
| `app/api/routes/settings.py`, `app/schemas/settings.py` | Settings and their PATCH rules |
| `alembic/versions/2026_12_03_1402-…_create_accounts_and_catalog.py` | The migration |
| `scripts/import_content.py`, `scripts/seed_demo_data.py` | Publish, demo data |
| `tests/test_catalog_import.py`, `tests/test_catalog_api.py`, `tests/test_content.py` | Catalog tests |

## Important Classes

- `Content`, `RoadmapContent`, `SectionContent`, `TopicContent`, `ResourceContent`, `ChallengeContent`: the file shapes (`extra="forbid"`, camelCase aliases).
- `ContentError(problems)`: every problem at once.
- `ImportResult(changed, release, counts, removed)`: what a publish did.
- `Roadmap`, `Section`, `Topic`, `Resource`, `Challenge`, `CatalogRelease`: the tables.
- `CatalogSnapshot`: one release, read-only, with lookup dictionaries and the pre-built JSON.
- `CatalogService`: `newest_release()`, `snapshot()`.
- `CatalogNotPublishedError`: 404 `CATALOG_NOT_PUBLISHED`.
- `SettingsUpdate`: PATCH body with the not-null rule; `SettingsService`, `MeService`.

## Interview Notes

- **"How do you ship content changes to mobile apps without an app release?"** Version the content on the server as immutable numbered releases; the app keeps a local copy and its release ETag; it asks with `If-None-Match` and gets 304 or the new release. Phase 4 adds deltas since release N.
- **"How do you make a bulk update atomic for readers?"** One transaction. Under MVCC, readers see the last committed version of every row, so they get all of the new release or none of it.
- **"Two deployments run the import at the same time. What happens?"** Without a lock, both read "newest is release 1", both write release 2 → primary key clash or duplicated work. `pg_advisory_xact_lock` makes the second wait; it then sees the first one's release (and no change, if the content is the same).
- **"Why a composite foreign key?"** Because `roadmap_id` is stored on topics for fast filtering, it must never disagree with the section's roadmap; the database guarantees it instead of the code hoping for it.
- **"What does DEFERRABLE INITIALLY DEFERRED do?"** It moves the FK check from each statement to COMMIT, so a transaction may pass through an inconsistent state if it ends consistent.
- **"Strong vs weak ETag?"** Strong promises byte-identical bodies (we serve the same bytes per release); weak only promises semantic equality. `If-None-Match` uses the weak comparison (`W/"x"` matches `"x"`).
- **"How do you invalidate this cache?"** I don't: the key contains the release number, and a new release is a new key.
- **"Why store the reminder as 20:30 and not as a UTC timestamp?"** Because the user means a local time; UTC would shift by an hour at each DST change. The next UTC fire time is computed from (wall time, zone, today) when needed (Phase 7).

## Learning Checklist

- [ ] I can explain the difference between the catalog and personal state, and why the apps mixed them.
- [ ] I can list three reasons for one merged catalog, and its one-time cost.
- [ ] I can read `INSERT … ON CONFLICT DO UPDATE SET x = excluded.x` and say what `excluded` is.
- [ ] I can explain why the import is safe to run twice, and safe to run twice at once.
- [ ] I can explain when a deferred foreign key is checked, and why the section-move test needs it.
- [ ] I can describe the ETag → 304 exchange from the app's side.
- [ ] I can explain why the snapshot cache never needs invalidating.
- [ ] I can explain `model_fields_set` and why `null` clears the selected roadmap but is refused for the time zone.

## Future Improvements

- Phase 2: personal progress, bookmarks, notes and challenge attempts on top of catalog ids; the demo learner's notes and streak.
- Phase 4: editor drafts, review, a diff preview, `GET /catalog/changes?since=N` with tombstones, retired topics that keep learners' history.
- The snapshot lives per process; with several API processes each builds its own (cheap: 6 queries per release). A shared Redis copy is only worth it if measurements say so.
- `max-age=300` could become `stale-while-revalidate` once a CDN sits in front (Phase 8).
- Compress `/catalog` (gzip, ~32 KB → ~6 KB) in nginx in Phase 8.
