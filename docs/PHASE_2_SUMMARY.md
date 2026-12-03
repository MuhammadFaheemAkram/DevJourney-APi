# Phase 2 Summary: Personal Learning State

## Phase Goal

Attach each learner's own data to the shared catalog: topic progress, bookmarks, notes and challenge attempts. The apps are offline-first, so every write must be **safe to retry** and **safe to arrive late**, and the history must survive un-completing. The roadmap screens must show "my progress" without one query per topic.

## What Was Implemented

**Tables** (migration `c8253f1afcc7`):
- `topic_progress`: one row per (learner, topic), `completed_at` + `changed_at`;
- `learning_events`: append-only history, BIGINT identity, `local_date`;
- `topic_bookmarks`, `resource_bookmarks`: two tables with real foreign keys;
- `notes`: client UUIDs, soft delete, a partial index for the Notes screen;
- `challenge_attempts`: status, solution notes, `completed_at`, `changed_at`.

**Endpoints** (all under `/api/v1/me`, login required):

| Method | Path | What it does |
| --- | --- | --- |
| PUT | `/progress/topics/{id}` | `{completed, occurredAt}`: last write wins |
| POST | `/progress/batch` | Up to 100 items, all or nothing ("Mark section complete") |
| GET | `/progress` | Completed topics + challenge attempts (the apps' download) |
| PUT | `/challenges/{id}` | `{status, solutionNotes, occurredAt}`; reopening is possible |
| GET | `/roadmaps`, `/roadmaps/{id}` | The catalog with my completion % and per-topic `isCompleted` / `isBookmarked` |
| PUT / DELETE | `/bookmarks/topics/{id}`, `/bookmarks/resources/{id}` | Idempotent set operations |
| GET | `/bookmarks` | Both lists, newest first |
| PUT | `/notes/{id}` | Create or update with the app's UUID; last write wins by `updatedAt` |
| DELETE | `/notes/{id}?occurredAt=` | Soft delete (tombstone) |
| GET | `/notes?topicId=&limit=&cursor=`, `/notes/{id}` | Keyset pagination, newest first |

**Rules:**
- client times: the future is clamped to now; progress and challenges older than 30 days are refused (`OCCURRED_AT_TOO_OLD`); a time without a zone is a 422;
- every personal answer has `Cache-Control: private, no-store` (one middleware rule for `/me`, `/settings`, `/auth`);
- the importer refuses to remove a topic or challenge that learners have history on, and names it; bookmarks don't block (CASCADE).

**Demo learner** (`scripts/seed_demo_data.py`, through the real services): a 7-day streak (8 Android topics on 7 consecutive Karachi days), 2 bookmarked topics, 1 bookmarked resource, 2 notes, Two Sum in progress. Android shows 42%, the number Android's static dashboard used to hard-code, now real.

**Tests:** 113 (40 new): `test_progress.py`, `test_bookmarks_notes.py`, `test_learner_views.py`.

**Improvements beyond the plan:**
- `changedAt` in every progress answer, so an app can tell that another device's newer change won.
- Reopening a challenge (`CHALLENGE_REOPENED`), which Android couldn't do.
- The importer's history guard (a clear message instead of an `IntegrityError`).
- The `private, no-store` header for every personal path.
- **Changed from the plan:** I dropped a separate `GET /me/topics/{id}`. The apps already hold the catalog offline and get all personal state from `/me/progress`, `/me/bookmarks` and `/me/notes?topicId=`, so Topic Detail needs no extra endpoint.

## Backend Concepts Demonstrated

1. **Last-write-wins registers.** Each row stores *when* its value was decided (`changed_at`, `updated_at`). A write applies only if it is newer. Equal = the same request again = no-op.
2. **Tombstones.** An uncompleted topic keeps its row; a deleted note keeps its row with `deleted_at`. Without them, a late, older write would bring the value back.
3. **Idempotent writes.** PUT of the whole new state (never "toggle"), client-generated ids for creates, and set semantics for bookmarks. An outbox can retry anything.
4. **Insert, else lock.** `INSERT … ON CONFLICT DO NOTHING RETURNING` creates the row or does nothing (the loser waits for the winner's commit), then `SELECT … FOR UPDATE` serializes the compare-and-change.
5. **Deadlock avoidance by lock ordering.** The batch locks rows in topic-id order. The test sends two batches in opposite orders; with the sort removed, PostgreSQL reports `deadlock detected` (I checked).
6. **All-or-nothing batches.** Validate every item (ids, times) before writing anything, then one transaction, one commit.
7. **State + history.** `topic_progress` answers "what's true now"; `learning_events` answers "what did I do on Tuesday". Only real changes become events.
8. **Calendar day at write time.** `local_date` uses the learner's time zone at that moment, so Phase 3's streak query is a plain `GROUP BY local_date`.
9. **Trusting client clocks, within limits.** Clamp the future; refuse the far past where history is at stake.
10. **Two FK tables vs one polymorphic table** (compared below).
11. **ON DELETE policy as a product decision.** CASCADE for worthless leftovers (bookmarks), RESTRICT for the learner's history and writing.
12. **Keyset pagination.** `WHERE (updated_at, id) < (…)` with a matching **partial index** (`WHERE deleted_at IS NULL`, `updated_at DESC, id DESC`); `limit + 1` instead of `COUNT(*)`.
13. **Avoiding N+1.** The catalog comes from memory, all my topic state from ONE `UNION ALL` query, and they are merged in Python. 3 queries whether I completed 1 topic or 19 (tested).
14. **Private caching.** `Cache-Control: private, no-store` keeps shared caches away from personal data.
15. **Expired objects after ROLLBACK.** The snapshot ends its read with ROLLBACK, which expires `user`. Services copy `user.id` in `__init__`; the seed script hit exactly this `MissingGreenlet` and was fixed the same way.

### Bookmarks: one polymorphic table vs two tables

| | Android's `bookmarks(targetId, targetType)` | `topic_bookmarks` + `resource_bookmarks` |
| --- | --- | --- |
| Foreign key | Impossible (points at different tables) | Real FK per table |
| Typo'd or deleted id | Stored silently | Refused / cascaded away |
| New bookmarkable type | Add an enum value | Add a table |
| "All my bookmarks in one list" | One SELECT | A UNION (or two SELECTs) |
| Index | `(user, targetType, targetId)` | The primary key |

We chose integrity: the database guarantees every bookmark points at something real.

## Data Flow

**`PUT /me/progress/topics/android-room {"completed": true, "occurredAt": "…"}`**
```
route → ProgressService.set_topic
  snapshot (in memory): does android-room exist?            404 if not
  accept_history_time: > 30 days old → 422; future → now
  user_settings.time_zone                                    for local_date
  INSERT topic_progress … ON CONFLICT DO NOTHING RETURNING
     new row  → state = ours; TOPIC_COMPLETED event if completed
     existing → SELECT … FOR UPDATE
                  occurredAt <= changed_at → stale, keep the current state
                  else → apply; an event only if the state really changed
  COMMIT → 200 {topicId, isCompleted, completedAt, changedAt}
```

**`GET /me/roadmaps/android`**
```
login check (1 query) → snapshot "newest release?" (1 query, catalog from memory)
→ UNION ALL of my completions + my bookmarks (1 query)
→ Python: dictionaries → per-topic flags, per-section counts, percent rounded down
```

## Important Files

| File | Role |
| --- | --- |
| `app/models/learning.py` | The six personal tables, FK policies, the partial index |
| `app/domain/client_time.py` | Clamp the future, refuse the far past |
| `app/services/progress_service.py` | LWW topic progress, batch, challenges, events |
| `app/services/note_service.py` | Notes: LWW, tombstones, cursor pagination |
| `app/services/bookmark_service.py` | Set semantics |
| `app/services/learner_view_service.py` | Catalog + my state in a fixed number of queries |
| `app/services/catalog_import.py` | The history guard |
| `app/core/middleware.py` | `private, no-store` for personal paths |
| `app/api/routes/learning.py`, `bookmarks.py`, `notes.py` | The endpoints |
| `scripts/seed_demo_data.py` | The demo learner's streak and data |

## Important Classes

- `TopicProgress`, `LearningEvent`, `TopicBookmark`, `ResourceBookmark`, `Note`, `ChallengeAttempt` (models); `ChallengeStatus`, `LearningEventKind` (enums).
- `ProgressService` (`set_topic`, `set_topics`, `set_challenge`, `get_all`), `BookmarkService`, `NoteService`, `LearnerViewService`.
- `OccurredAtTooOldError` (422 `OCCURRED_AT_TOO_OLD`).
- Schemas: `TopicProgressUpdate`, `TopicProgressBatch`, `TopicProgressResponse`, `ChallengeAttemptUpdate`, `NoteWrite`, `NoteResponse`, `NotePage`, `MyRoadmapSummary`, `MyRoadmapDetail`.

## Interview Notes

- **"Two offline phones change the same item. Who wins?"** Last write wins by the client's timestamp, stored per row. The server keeps the newest and answers stale writes with the current state, so the losing phone corrects itself. A delete is a write too (a tombstone).
- **"Why not just trust the server's receive time?"** Offline changes arrive late and out of order; receive order isn't the order things happened. But the client clock is untrusted, so we clamp the future and bound the past.
- **"How do you make 'create' retry-safe?"** The client generates the id (UUID) and the request is a PUT. A retried POST would create duplicates.
- **"What's the race in 'select, then insert or update'?"** Two requests both see "no row" and both insert. `INSERT … ON CONFLICT DO NOTHING` + `SELECT … FOR UPDATE` removes it.
- **"How do you prevent deadlocks?"** Take locks in one global order (sorted ids). Two transactions can then never wait on each other in a cycle.
- **"Why an event log next to the state table?"** State can't answer questions about the past (streaks, "what did I do last week"), and overwriting a timestamp loses history.
- **"Offset vs cursor pagination?"** OFFSET scans and discards rows and skips or repeats items when the list changes; a keyset cursor continues after a known row using the index.
- **"What's N+1 and how did you measure it?"** One query per item in a list. We count SQL statements in tests: the per-viewer roadmap is 3 queries regardless of progress size.
- **"Which personal responses can be cached?"** None by shared caches: `Cache-Control: private, no-store`.

## Learning Checklist

- [ ] I can explain why an uncompleted topic keeps its row.
- [ ] I can trace a stale write: what the server stores, what it answers, how the app reacts.
- [ ] I can explain `INSERT … ON CONFLICT DO NOTHING RETURNING` followed by `FOR UPDATE`, and the race it prevents.
- [ ] I can explain why sorting the batch prevents deadlocks.
- [ ] I can say why `local_date` is computed at write time, and with which time zone.
- [ ] I can list the trade-offs of polymorphic vs per-type bookmark tables.
- [ ] I can write a keyset-pagination query and the index that serves it.
- [ ] I can count the queries of `/me/roadmaps/{id}` and explain why they don't grow.

## Future Improvements

- Phase 3 reads `learning_events` for streaks, goal progress and analytics, and seeds the demo learner's goals.
- `GET /me/progress?since=` (changes since a time) once the apps' sync needs to be smaller than the full state.
- A purge job for note tombstones older than N months (they only need to outlive the slowest offline phone).
- Phase 4 retirement replaces the importer's refusal.
- Phase 8 partitions `learning_events` by month.
