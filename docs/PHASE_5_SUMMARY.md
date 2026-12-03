# Phase 5 Summary: The Learning Graph and Spaced Review

## Phase Goal

Turn five separate topic lists into **one learning graph**:
- a topic can need other topics first, **across roadmaps** ("Vector Search needs Python Syntax");
- a cycle ("A needs B needs A") is impossible: refused in the files, in the CMS and in the database;
- each roadmap has a **path**: every topic after its prerequisites, otherwise the editors' order;
- each learner sees every topic as **DONE / READY / LOCKED**, and *why* it's locked;
- `GET /me/next` answers "what should I learn next?", with reasons;
- completed topics come back for a **spaced review** after 1, 3, 7 and 21 days.

## What Was Implemented

**Tables** (migration `5e622b8abe2a`):
- `topic_prerequisites (topic_id, prerequisite_id, position)`: the graph's edges. Composite primary key (no duplicate edge), `CHECK (topic_id <> prerequisite_id)` (no self-loop), an index on `prerequisite_id` for "what does this unlock?".
- `topic_reviews (user_id, topic_id)`: one spaced-review schedule per learner and topic: `step` (0–3, `CHECK`), `due_on` (a calendar day; NULL = graduated), `reviewed_count`, `last_result`, `last_reviewed_at`, `graduated_at`. A **partial index** on `(user_id, due_on) WHERE due_on IS NOT NULL` serves "what's due?".
- `learning_event_kind` gains `TOPIC_REVIEWED` (`ALTER TYPE … ADD VALUE`), and the event table's `CHECK` accepts it.
- **Backfill:** every topic already completed gets a review due the day after its completion, on the learner's calendar (`completed_at AT TIME ZONE <zone>`). The demo learner got 8.

**Content:** 62 prerequisite edges on 54 topics, in the YAML files (`prerequisites: [ai-rag-chunking, ai-vector-search]`), 8 per topic at most. Cross-roadmap examples: Vector Search needs Python Syntax; Vector Indexing and Sharding need PostgreSQL Indexing.

**Endpoints** (under `/api/v1`, login required):

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/me/roadmaps/{id}/path` | The roadmap in path order; each topic DONE / READY / LOCKED + `lockedBy` (id, title, roadmap) |
| GET | `/me/next?limit=5` | READY topics only, ranked, with `score`, `reasons` and `unlocksCount`; plus `reviewsDue` |
| GET | `/me/reviews/due` | Reviews due today or earlier, most overdue first, with `overdueDays` and `nextIntervalDays` |
| POST | `/me/reviews/{topicId}` | `{result: REMEMBERED \| FORGOT, occurredAt}` → the new schedule |

**Changed responses:**
- Catalog topics carry `prerequisiteIds`; `GET /topics/{id}` adds `prerequisites` and `unlocks` (id, title, roadmapId), and its previous/next now follow the **path**.
- `GET /me/roadmaps/{id}`: every topic adds `state` and `lockedBy` (ids).
- `GET /me/dashboard`: `recommendedTopic` is the first **READY** topic of the active roadmap's path (never a locked one); new `reviewsDue`.
- `GET /me/analytics`: each day and the totals add `topicsReviewed`; a review-only day is a learning day.
- `CATALOG_FORMAT` = 2: every catalog ETag is now `"catalog-rN-f2"`, so an app holding a format-1 copy downloads the new shape instead of getting a 304.

**The CMS (Phase 4) knows the graph:**
- Saving a topic checks its prerequisites against the whole draft: an unknown id → 422 `BUSINESS_RULE`; a save that would close a loop → 422 `PREREQUISITE_CYCLE` with the loop spelled out (`ai-prompt-basics -> ai-prompt-evals -> ai-prompt-fewshot -> ai-prompt-basics`).
- Deleting a topic that others need → 409 `HAS_DEPENDENTS` (the JSONB containment query `data->'prerequisites' @> '["ai-agents-tools"]'`).
- The review diff shows `prerequisites` before/after like any field; the publish re-syncs the edges and stamps `changed_in_release` on the topics whose list changed, so the delta carries them.

**Practical additions (not in the plan):**
- **Soft locks.** LOCKED is advice ("Finish Coroutines first"), never a refusal: you may already know Kotlin from elsewhere, and an offline app must not have its writes bounce.
- **The same cycle, the same message.** A reported cycle always starts at its alphabetically first topic, whatever order the graph was read in (a Hypothesis test checks it).
- **A bug found in the live check:** the CLI compared the draft with the hash *stored* on release 3. That hash was computed before topics had a `prerequisites` field, so it could never match again, and `import_content` refused with "the draft has unpublished edits". The check now hashes the live catalog, both sides in today's format (plus a regression test).
- **`daily_activity` counts reviews separately** and gives them no minutes: a 5-minute review isn't the 50-minute topic again.

### Measured

| Request | SQL statements | Per topic? |
| --- | --- | --- |
| `GET /me/roadmaps/{id}/path` | 3 (login, release, my topic state) | no |
| `GET /me/roadmaps/{id}` | 3 (unchanged: states come from the snapshot) | no |
| `GET /me/next` | 6 (+2 once there are goals) | no: the same count before and after completing topics (tested) |
| `GET /me/reviews/due` | 4 | no |
| `POST /me/reviews/{id}` | 6 | – |
| `GET /me/dashboard` | 10 (12 with goals; was 9/11) | no |

Live, on release 4: the importer stamped exactly the 54 topics that gained prerequisites; the demo learner's Android path showed 8 DONE / 8 READY / 3 LOCKED, `/me/next` ranked StateFlow first (ACTIVE_ROADMAP + NEXT_IN_PATH + FITS_GOAL), and 7 reviews were due.

## Backend Concepts Demonstrated

- **A graph in a relational database:** an edge table with a composite key, a self-loop `CHECK`, and an index for each direction of travel.
- **Kahn's algorithm** (topological sort): repeatedly take a topic whose prerequisites are all placed. If some never become free, they form a cycle. O(topics + edges), no recursion.
- **A stable topological sort:** Kahn with a **heap** keyed by file position. The result is the valid order closest to the editors' order (proved by brute force in the tests).
- **Recursive CTEs** with PostgreSQL's `CYCLE … SET is_cycle USING path` clause: the database walks the graph itself, as a second, independent check at publish.
- **Defense in depth:** the same rule (no cycles) is checked by Pydantic in the content check, by Python in the CMS, and by SQL at publish.
- **Property-based testing** (Hypothesis): rules checked on hundreds of random graphs, with failures shrunk to the smallest example.
- **Derived state, not stored state:** DONE/READY/LOCKED is computed per request from the snapshot + my completions. Nothing to keep in sync when the graph or progress changes.
- **Explainable ranking:** integer points + a list of reasons, instead of an opaque score.
- **Spaced repetition** with a fixed ladder, on the learner's calendar, idempotent under retries.
- **Enum migrations:** `ALTER TYPE … ADD VALUE` can't run inside a transaction block that later uses the value, so it runs first, in Alembic's `autocommit_block()`.
- **Format versioning in cache keys:** a response shape change bumps the ETag even when the data's release didn't change.

## Data Flow

**Publishing prerequisites** (files or CMS):
```
YAML / draft JSONB
  └─ Pydantic TopicFields: max 8, no duplicates, not itself
  └─ cross_check / DraftService: unknown ids, find_cycle()  ──► 422 with the loop
publish_content (one transaction, under the advisory lock)
  └─ upsert topics …
  └─ _sync_prerequisites: compare old vs new edge lists per topic
       └─ DELETE + INSERT the edges
       └─ CYCLE_SQL (recursive CTE) ──► ContentError → ROLLBACK, release unchanged
       └─ UPDATE topics SET changed_in_release = N WHERE id IN (topics whose list changed)
COMMIT → next request builds snapshot N: edges, dependents, path, path_rank (once per release)
```

**`GET /me/next`:**
```
snapshot (memory) ─┐
my completed ids ──┼─► topic_states(path, prerequisites, done) ─► READY topics only
settings, goals ───┘        │
                            └─► + points: active roadmap 40 / other started 15,
                                first READY in its path 25, unlocks 5 each (max 15),
                                fits an open goal 10
                            └─► stable sort by score (ties keep path order) ─► top N + reviewsDue
```

**A spaced review:**
```
PUT /me/progress/topics/android-room {completed: true}   → topic_reviews: step 0, due tomorrow
GET /me/reviews/due                                     → [android-room, overdue 0]
POST /me/reviews/android-room {REMEMBERED, occurredAt}
  └─ lock the row (FOR UPDATE) → replay? return as is
  └─ due on or before the learner's day of occurredAt? else 422 REVIEW_NOT_DUE
  └─ step 0→1 (due +3), 1→2 (+7), 2→3 (+21), 3→graduated; FORGOT → step 0 (+1)
  └─ + learning_events TOPIC_REVIEWED (keeps the streak)  → COMMIT
PUT … {completed: false}                                → the review row is deleted
```

## Important Files

| File | What's in it |
| --- | --- |
| `app/domain/graph.py` | `find_cycle`, `topological_order`, `topic_states`: pure, no database |
| `app/domain/content.py` | `prerequisites` on topics; unknown ids and cycles in `cross_check` |
| `app/services/catalog_import.py` | `_sync_prerequisites`, `CYCLE_SQL` / `sql_cycle` |
| `app/services/catalog_service.py` | The snapshot's graph: `prerequisites`, `dependents`, `path`, `path_by_roadmap`, `path_rank` |
| `app/services/draft_service.py` | CMS checks: `PREREQUISITE_CYCLE`, `HAS_DEPENDENTS`; the draft-vs-live fix |
| `app/services/recommendation_service.py` | `/me/roadmaps/{id}/path` and `/me/next` (the scoring rules) |
| `app/services/spaced_review_service.py` | The review ladder, due list, `schedule_first_review` / `cancel_reviews` |
| `app/services/progress_service.py` | Completing schedules a review; uncompleting cancels it |
| `app/services/activity.py` | `LEARNING_KINDS`: reviews count for streaks and learning days, not completions |
| `app/services/learner_view_service.py` | `state` / `lockedBy` on `/me/roadmaps/{id}`; `first_ready_in_path` |
| `app/api/routes/graph.py` | The four new routes |
| `app/schemas/graph.py` | Path, recommendation and review shapes |
| `alembic/versions/…_5e622b8abe2a_add_learning_graph_and_spaced_review.py` | Tables, enum value, CHECK, backfill |
| `tests/test_graph.py` | Hypothesis property tests (10) |
| `tests/test_learning_graph.py` | API, CMS, publish and review tests (22) |

## Important Classes

| Class / function | Role |
| --- | --- |
| `TopicPrerequisite` | One edge: `topic_id` needs `prerequisite_id` |
| `TopicReview` | One learner's review schedule for one topic |
| `TopicState`, `ReviewResult` | DONE / READY / LOCKED; REMEMBERED / FORGOT |
| `CycleError` | Raised by `topological_order`; carries the loop |
| `TopicStatus` | `state` + `locked_by` (direct prerequisites not done) |
| `RecommendationService` | `path()`, `next()` |
| `SpacedReviewService` | `due()`, `review()` |
| `RecommendationReason` | ACTIVE_ROADMAP, NEXT_IN_PATH, STARTED_ROADMAP, UNLOCKS_TOPICS, FITS_GOAL |
| `PrerequisiteCycleError`, `HasDependentsError`, `ReviewNotDueError` | 422 / 409 / 422 with their codes |

## Interview Notes

- **"How do you detect a cycle in a dependency graph?"** Kahn's algorithm: count each node's unmet dependencies, repeatedly remove nodes at zero. Anything left over is in or behind a cycle; follow unmet edges among the leftovers until a node repeats. Or DFS with three colours. Kahn has no recursion, so a 10,000-long chain can't overflow the stack.
- **"Why check it in three places?"** Each layer guards a different door: the files (`--check` in CI), the CMS (instant feedback while editing), the database at publish (anything that bypassed both, e.g. a manual `INSERT`). The database check is the one that can't be skipped.
- **"Why compute LOCKED per request instead of storing it?"** It depends on two things that change independently (the graph per release, progress per learner). Storing it means updating many rows on every publish and every completion. Computing it is a few microseconds over data already in memory.
- **"Why is the lock soft?"** Hard locks punish people who learned elsewhere and break offline-first apps (a queued write would bounce). The server advises; the product decides.
- **"How would you make recommendations better?"** Keep the reasons and the scoring function's shape; learn the weights from what learners actually pick (an A/B test or a bandit). Explainability first.
- **"Spaced repetition algorithm?"** A fixed ladder (1, 3, 7, 21 days) is easy to reason about and test. SM-2 / FSRS adapt the interval per item from answer quality; worth it for flashcards, overkill for "did you remember this topic?".
- **"How do you add an enum value in PostgreSQL with Alembic?"** `ALTER TYPE … ADD VALUE` in an `autocommit_block()`, FIRST in the upgrade (the block commits everything before it). The new value can't be used in the same transaction.

## Learning Checklist

- [ ] I can run Kahn's algorithm by hand on a 5-node graph and point at the cycle when it gets stuck.
- [ ] I can explain why a heap (not a queue) keeps the editors' order where possible.
- [ ] I can read the `CYCLE … SET is_cycle USING path` clause and say what each part does.
- [ ] I know why `ai-rag-pipeline`'s previous topic is Vector Search, not Chunking.
- [ ] I can say why `lockedBy` lists only *direct* prerequisites.
- [ ] I can compute `/me/next`'s score for Kotlin Null Safety for a new learner (70) and explain each reason.
- [ ] I can walk a topic through the review ladder and say what a retried POST returns.
- [ ] I know why a review keeps the streak but adds no minutes or goal progress.
- [ ] I can explain why the CATALOG_FORMAT bump was needed.
- [ ] I can explain the stored-hash bug the live check found, and why hashing the live catalog fixes it for good.
- [ ] I can write a Hypothesis property for a new rule.

## Future Improvements

- **Adaptive intervals** (SM-2 / FSRS) once reviews have a quality grade (e.g. "hard / good / easy").
- **Review reminders** through Phase 7's push ("3 reviews due"), at the learner's reminder time.
- **Hard locks per roadmap** as an editor option, for curricula that really require order.
- **The whole lock chain** (`lockedBy` → its own `lockedBy` …) in one response, for a "path to unlock" screen.
- **Recommendation weights from data**, not hand-picked; log which recommendation the learner opened.
- **Retired topics' review rows** are skipped, not deleted; a periodic cleanup (or a publish hook) could remove them.
- **A graph view in the CMS:** the edges are already in the diff; a visual editor would make big changes easier to review.
