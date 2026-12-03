# Phase 4 Summary: Content Management and Releases (the CMS)

## Phase Goal

Let editors change the catalog **through the API**, safely:
- two editors can't overwrite each other's work (If-Match);
- nothing reaches learners until a **second person** reviewed it;
- a publish is atomic and becomes a numbered release;
- a removed topic never erases a learner's history;
- every change is in an audit log;
- apps that already have release N download **only what changed**.

## What Was Implemented

**Tables** (migration `8489319c93a6`):
- `users.role`: LEARNER / EDITOR / ADMIN (everyone starts as LEARNER).
- `draft_workspace`: one row with the draft's `revision` (+1 on every change) and `based_on_release`.
- `draft_entities`: the draft copy of the catalog, one row per entity: `(kind, id)`, `parent_id`, `position`, `data` (JSONB, the same fields as the YAML files) and `version` (the ETag).
- `content_reviews`: a "pull request" for the whole draft, pinned to a `draft_revision`. Statuses: SUBMITTED → APPROVED → PUBLISHED, or REJECTED / SUPERSEDED.
- `audit_log`: append-only. Who, what, `before`/`after` JSONB, `details`, request id.
- On the five catalog tables: `changed_in_release` (indexed) and `retired_in_release`.
- `catalog_releases.published_by`.

**Endpoints** (under `/api/v1`):

| Method | Path | Role | What it does |
| --- | --- | --- | --- |
| GET | `/admin/draft` | editor | Revision, problems, change summary (the draft is created on first use) |
| GET | `/admin/draft/diff` | editor | Field-by-field diff against the published catalog |
| GET | `/admin/draft/{kind}?parentId=` | editor | The draft's roadmaps / sections / topics / resources / challenges |
| GET | `/admin/draft/{kind}/{id}` | editor | One entity + `ETag: "v3"` |
| PUT | `/admin/draft/{kind}/{id}` | editor | `If-None-Match: *` creates; `If-Match: "v3"` updates (412 if stale, 428 if missing) |
| DELETE | `/admin/draft/{kind}/{id}` | editor | `If-Match`; 409 `HAS_CHILDREN` for a non-leaf |
| POST | `/admin/reviews` | editor | Submit the draft (must be valid and different from the release) |
| GET | `/admin/reviews`, `/admin/reviews/{id}` | editor | List; detail with the diff while it's current |
| POST | `/admin/reviews/{id}/approve`, `/reject` | admin | Never your own; approve refuses a stale review |
| POST | `/admin/releases` | admin | `{reviewId}`: publish the approved draft as the next release |
| GET | `/admin/users?email=&role=` | admin | Find accounts |
| PUT | `/admin/users/{id}/role` | admin | Change a role (not your own), audited |
| GET | `/admin/audit?entityKind=&entityId=&actorId=&action=&before=` | admin | The log, newest first, keyset paged |
| GET | `/catalog/changes?since=N` | public | Rows changed after release N + ids removed; ETag/304; 409 `CATALOG_RESYNC` |

`GET /me` now includes `role`, so the apps can show CMS screens to editors only.

**Changed behaviour:**
- **Publishing retires instead of deleting.** Phases 1–3 refused an import that removed a topic with learner history. Now the topic is retired: it leaves the catalog and every percentage, its row stays, the history stays, and bookmarks on it are deleted in the same transaction.
- **Only real changes are stamped.** The upsert updates a row only when a value differs (`IS DISTINCT FROM`), so a typo fix marks exactly one row with the new release.
- **`scripts/import_content.py` respects the draft.** It refuses while the CMS draft has unpublished edits (`--discard-draft` to override). After publishing the files, it resets the draft. `seed_demo_data.py` follows the same rule.

**New scripts and demo accounts:**
- `scripts/set_role.py email ROLE` makes the first admin; it is audited with an empty actor ("the system").
- The seed creates `editor@devjourney.app` (EDITOR) and `admin@devjourney.app` (ADMIN), dev only, with the same demo password.

**Tests:** 169 (26 new). New file: `test_cms.py`. Changed: `test_catalog_import.py` and `test_learner_views.py`, which now expect retirement instead of deletion or refusal.

### Measured

Done on the live dev server: a one-topic title change, published through editor → review → admin approve → publish.

| Answer | Bytes | Gzipped |
| --- | --- | --- |
| `GET /catalog` (200, full) | 31,751 | 8,840 |
| `GET /catalog` with a matching ETag (304) | 0 body, ~180 of headers | – |
| `GET /catalog/changes?since=1` (one topic changed) | **547** (1.7 % of full) | 323 |
| `GET /catalog/changes?since=N` (N = newest) | 196 | 111 |
| `GET /catalog/changes?since=0` (everything, flat rows) | 36,252 | 9,285 |

What the numbers say:
- **An app start with no new release** costs a 304: no body at all, one tiny query on the server. That is the common case: releases are rare and app starts are frequent.
- **After a small release,** a delta is ~1.7 % of a full download. The test `test_a_one_topic_edit_is_a_tiny_delta` keeps it under 5 %.
- **One finding: order changes ripple.** `topics.sort_order` is a position in the whole roadmap. Removing or inserting one topic therefore changes the `sort_order` of every later topic in that roadmap. In the tests, putting Room back changed 10 rows (Room plus the 9 Android topics after it). The delta stays correct and still small, but see "Future Improvements".

**Improvements beyond the plan:**
- **Idempotent saves.** Saving an entity with no actual change returns the same version and doesn't bump the revision. A double-tapped Save doesn't create noise or stale reviews.
- **"Position" is optional.** Leave it out and the entity keeps its place, or goes last under a new parent.
- **Moves are one change.** Ids never change, so moving a topic shows as `parent: a → b` in the diff, not as a delete plus an add.
- **Retired ids can come back.** If editors re-create a retired id, publishing un-retires it.
- **A review shows its diff** while it is still current; once the draft moves on, `isCurrent: false` says why there is no diff.
- **Reject needs a comment.** The editor gets told what to fix.

## Backend Concepts Demonstrated

1. **Optimistic concurrency with If-Match** (the "lost update" problem). Every entity has a version; a write must name the version it was based on. A stale write gets **412**, a write with no precondition gets **428**, and `If-None-Match: *` means "create only". No locks are held while a person is thinking.
2. **One lock order for everything.** Draft writes, review decisions and publishes all take the same advisory lock first, then touch the workspace row. With one order, there are no deadlocks, the revision has no races, and a publish can't land between an edit's check and its write. `test_two_saves_at_the_same_moment_one_wins` fires two saves at once: one 200, one 412.
3. **Pinning a review to a revision.** The draft revision is a version for the whole draft. Approve and publish check it, so what's published is exactly what was reviewed, and any later edit makes the review stale (409 `REVIEW_STALE`).
4. **Four eyes.** The approver must not be the submitter (403). This is enforced on the server; the UI hiding a button isn't security.
5. **Role-based access as dependencies.** `require_role(UserRole.EDITOR)` is a FastAPI dependency, so a learner never even gets a service object. Roles are ranked: an admin can do everything an editor can.
6. **Retiring instead of deleting (soft removal for shared data).** The catalog row stays for the foreign keys of learners' history. The read path filters `retired_in_release IS NULL`. Bookmarks, which only make sense for live content, are cleaned up in the same transaction.
7. **Change tracking for deltas.** `changed_in_release` on every row turns "what changed since N?" into one indexed range query per table. A removal is just a change whose row is retired, a tombstone in the same table.
8. **Conditional upsert.** `ON CONFLICT DO UPDATE … WHERE (columns) IS DISTINCT FROM excluded`: a no-op update is skipped, `rowcount` counts real changes, and `IS DISTINCT FROM` handles NULLs.
9. **Audit in the same transaction.** The log row is added to the session that makes the change, so both commit or neither does. Before/after JSONB answers "what exactly changed?" without a schema per entity.
10. **JSONB for a generic draft, typed tables for the published catalog.** The draft is read whole and validated by the same Pydantic models as the files; the published catalog is queried, so it keeps real columns.
11. **Validating at two levels.** Each entity's fields and its parent are checked on every save; the whole tree is checked at submit and publish (for example, no empty sections).
12. **Migrating a NOT NULL column onto existing rows:** add it nullable, back-fill, then set NOT NULL. Also, `add_column` doesn't create an ENUM type (the migration creates it by hand), and the downgrade drops the types.
13. **Keyset paging on an identity column** for the audit log: `?before=812`.

## Data Flow

**An edit**
```
PUT /admin/draft/topic/android-room  If-Match: "v1"
require_role(EDITOR) → DraftService.put
  advisory lock (4242) → ensure_draft (fill from the published catalog on first use)
  SELECT the entity (populate_existing) → If-Match "v1" == version 1? else 412
  TopicFields.model_validate(data) → 422 CONTENT_INVALID with field errors
  parent exists and is a section? → else 422
  version 2, workspace.revision + 1, audit row (before/after) → COMMIT
→ 200, ETag: "v2"
```

**Review and publish**
```
editor  POST /admin/reviews        lock → assemble the whole draft → diff vs published (not empty)
                                   → supersede open reviews → review(revision 7, SUBMITTED) + audit
admin   POST /reviews/{id}/approve lock → SUBMITTED? not mine? revision still 7? → APPROVED + audit
admin   POST /admin/releases       lock → APPROVED? revision still 7?
                                   → publish_content(assembled draft):
                                       upsert changed rows (stamp release 2), retire missing rows,
                                       drop their bookmarks, release row (published_by)
                                   → review PUBLISHED(release 2) + audit → ONE COMMIT
```

**An app catching up**
```
GET /catalog/changes?since=1      (REPEATABLE READ: release number and rows from one moment)
  newest = 2 → cached bytes for (2, since=1)? → else, per table:
  SELECT … WHERE changed_in_release > 1 → live rows = upserts, retired rows = removals
→ {"fromRelease": 1, "release": 2, "upserts": {...}, "removals": {...}}
   ETag "catalog-changes-1-r2-f1"; the next identical call is a 304
```

## Important Files

| File | Role |
| --- | --- |
| `app/models/cms.py` | `DraftWorkspace`, `DraftEntity`, `ContentReview`, `AuditLogEntry` |
| `app/models/catalog.py` | `ReleaseTrackedMixin` (`changed_in_release`, `retired_in_release`) |
| `app/domain/content.py` | `*Fields` models (one entity) next to `*Content` (with children) |
| `app/domain/content_diff.py` | `flatten`, `diff`: pure, no database |
| `app/services/catalog_import.py` | `publish_content` (no commit), retirement, conditional upsert, `load_published_content` |
| `app/services/draft_service.py` | The draft, If-Match, parent rules, `assemble_draft`, `publish_files`, `reset_draft` |
| `app/services/review_service.py` | `ReviewService` (submit, approve, reject, publish), `AdminService` (roles, audit) |
| `app/services/audit.py` | `record()`: one helper for every audit row |
| `app/services/catalog_service.py` | `changes(since)` and its byte cache |
| `app/api/routes/admin.py`, `catalog.py` | The endpoints |
| `app/api/deps.py` | `require_role`, `EditorUser`, `AdminUser` |
| `scripts/set_role.py`, `scripts/import_content.py` | The first admin; files vs draft |
| `tests/test_cms.py` | 24 tests, including the size measurement |

## Important Classes

- `UserRole`, `DraftKind`, `ReviewStatus`, `AuditAction` (enums).
- `DraftWorkspace`, `DraftEntity`, `ContentReview`, `AuditLogEntry` (models).
- `DraftService` (`overview`, `full_diff`, `list`, `get`, `put`, `delete`) and the module functions `ensure_draft`, `assemble_draft`, `draft_matches_published`, `reset_draft`, `publish_files`.
- `ReviewService` (`submit`, `list`, `get`, `approve`, `reject`, `publish`), `AdminService` (`find_users`, `set_role`, `audit`).
- `ImportResult` (now `changed_rows` and `retired`), `publish_content`, `import_content`, `take_publish_lock`.
- Errors:
  - `PreconditionFailedError` (412) and `PreconditionRequiredError` (428);
  - `ContentInvalidError` and `DraftInvalidError` (422);
  - `HasChildrenError` (409);
  - `ReviewStaleError` and `ReviewStateError` (409);
  - `NothingToReviewError` (422);
  - `CatalogResyncError` (409).
- Schemas: `DraftEntityWrite`, `DraftEntityResponse`, `DraftOverviewResponse`, `DraftDiffResponse`, `ReviewResponse`, `ReviewDetailResponse`, `PublishRequest`, `PublishResponse`, `AuditPage`, `CatalogChangesResponse` (+ the flat `*Row` shapes).

## Interview Notes

- **"Two admins edit the same record. How do you stop one from silently overwriting the other?"** Optimistic concurrency: a version per record, sent back in `If-Match`. A mismatch gives 412 and the client reloads and re-applies. Require the header (428) so a careless client can't skip the check.
- **"Optimistic or pessimistic locking?"** Optimistic when conflicts are rare and people take minutes to edit (don't hold DB locks across human time). Pessimistic, a short lock during the write itself, for the few lines that must be serialized (here: the advisory lock around each save).
- **"How do you make sure what's published is what was approved?"** Pin the approval to a version of the whole draft and check it at publish time. Any later edit bumps the version and invalidates the approval.
- **"How do you remove content that users' data points at?"** Don't delete it; retire it. Filter retired rows on reads, keep the foreign keys valid, and clean up only what no longer makes sense (bookmarks).
- **"How do clients sync a catalog without downloading everything?"** Stamp each row with the release that last changed it. A client sends its release; the server returns rows with a higher stamp (tombstones included). If the client is ahead of the server, answer "resync" (409).
- **"How do you build an audit log you can trust?"** Write it in the same transaction as the change, make it append-only (no UPDATE/DELETE in code, ideally revoked at the DB level), store before/after, and link it to the request id.
- **"How do you add a NOT NULL column to a big table?"** Add it nullable, back-fill (in batches if it's huge), then set NOT NULL. Choose a back-fill value that is safe: here "the newest release" over-reports changes rather than missing them.

## Learning Checklist

- [ ] I can explain the lost-update problem and how If-Match/412/428 solve it.
- [ ] I can explain why every CMS write takes the same lock first, and what a different order could cause.
- [ ] I can explain why a review is pinned to a draft revision.
- [ ] I can say why a removed topic is retired, and what happens to its bookmarks, progress and notes.
- [ ] I can write the conditional upsert (`ON CONFLICT … DO UPDATE … WHERE … IS DISTINCT FROM`) and say why `!=` isn't enough.
- [ ] I can describe what `GET /catalog/changes?since=N` returns and when it answers 409.
- [ ] I can explain why the draft is JSONB but the published catalog has typed tables.
- [ ] I can explain why the import script refuses while the draft has edits.
- [ ] I can make the first admin on a fresh server.

## Future Improvements

- **Gap-based or fractional ordering.** One insert re-numbers every later topic in a roadmap. Gaps (10, 20, 30) or fractional keys ("a", "am", "b") would change one row instead. That is worth doing if catalogs grow large or deltas get chatty.
- **Several drafts (branches).** Today there is one shared draft and one open review. Large teams would want per-change drafts that merge, much like git branches.
- **Scheduled publishing** ("publish at 09:00 Monday") with an arq job.
- **Revoke UPDATE/DELETE on `audit_log`** for the app's database role (Phase 8 production setup).
- **Gzip responses** (nginx in Phase 8): the full catalog shrinks from 31.7 KB to 8.8 KB, and the delta from 547 B to 323 B.
- **Preview a draft as a learner** (`GET /admin/draft/catalog` in the public shape) so editors see exactly what the app will show.
- Phase 5 adds prerequisites to the draft and **cycle detection at publish**; Phase 6 rebuilds the search index on publish.
