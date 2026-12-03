# Phase 7 Summary: Reminders, Push, Data Export and Account Deletion

## Phase Goal

Give DevJourney its first **background work**: things no request can do by itself.
- **Reminders that think:**
  - a daily reminder at *your* time, but only if you haven't learned yet today;
  - a "streak at risk" alert in the evening, only when the streak would really end;
  - a weekly summary on Monday morning.
- **Real push notifications (FCM)**, sent by the server, with the dead-token handling from ConnectHub.
- **Correct across time zones and daylight saving:** 09:00 stays 09:00.
- **"Download my data":** a ZIP with JSON for machines and your notes as Markdown, behind a short-lived signed link.
- **Account deletion:** gone for you at once, data removed in the background, nobody else's data touched.
- **Measured** at 100,000 learners, not guessed.

## What Was Implemented

**Infrastructure (new in DevJourney):**
- **Redis + arq:** the job queue, as in Momentum and ConnectHub. Redis database 4; the tests use 13.
- **A worker process:** `arq app.jobs.worker.WorkerSettings`, running next to the API.
- **`firebase-admin`:** `app/core/push.py` is ported from ConnectHub. `PUSH_PROVIDER=log` is the default; `fcm` needs `FIREBASE_CREDENTIALS_FILE`.
- **The API never needs the worker or Redis to answer.** Every job's work is also a row (a schedule, an export, a deletion request) that a sweeper picks up later.

**Database** (migration `d17b25181f7f`):
- **`reminder_schedules (user_id, kind)`:** one row per *enabled* reminder.
  - `next_fire_at` (UTC), with an index;
  - `pending_due_at` (set while a reminder is on its way), with a *partial* index;
  - `last_sent_at`, `last_outcome`, `last_outcome_at`.
- **`user_settings.streak_reminder_enabled`, `weekly_digest_enabled`:** both default to **on**. The daily reminder stays opt-in.
- **`data_exports`:** PENDING → RUNNING → READY → EXPIRED, or FAILED.
  - A partial unique index allows one export in flight per learner.
  - An index on (user, created_at) serves "my exports" and the daily limit.
- **`users.deletion_requested_at`.**
- **Backfill:** existing learners get their schedule rows in SQL. The first moment is tomorrow at their local time, or next Monday for the summary. That way a migration run at 09:00:30 can't fire anything late.

**The three reminders** (`app/domain/reminders.py`, pure):

| Kind | When (learner's clock) | Sent only if | Android channel |
| --- | --- | --- | --- |
| DAILY | `reminderTime` | nothing learned today | `reminders` |
| STREAK | 20:00 | the streak is alive thanks to yesterday, and nothing yet today | `reminders` |
| WEEKLY_DIGEST | Monday 08:00 | something learned in the last 14 days | `digest` |

Plus:
- **Each kind at most once** per day (the digest once a week), even if the time is moved later the same day.
- **A 2-hour quiet gap** between the two nudges (DAILY and STREAK). The digest ignores it, because it's information, not a nudge.
- **Both nudges share a collapse key:** an unread 09:00 reminder is *replaced* by the 20:00 alert, not stacked under it.
- **The texts use the learner's own state:**
  - "Keep your 5-day streak going · Next up: Room · 40 min · 2 reviews due"
  - "Your 4-day streak ends at midnight · A quick review keeps it: 3 topics due."
  - "Last week: 4 topics · 95 min · 3 learning days · 5-day streak"
- **The push data carries `topicId`,** so tapping opens that topic.

**Jobs** (`app/jobs/`):

| Job | When | What |
| --- | --- | --- |
| `schedule_reminders` | every minute, :00 | rescue stuck reminders → claim due rows (`FOR UPDATE SKIP LOCKED`) → advance `next_fire_at` from the wall clock → commit → queue `send_reminder` per learner |
| `send_reminder` | queued | lock the row, check it's still the same reminder, gather facts, decide, record the outcome, commit, then build the text and push |
| `prune_stale_devices` | nightly | devices not seen for 60 days |
| `build_export` | queued | claim (PENDING → RUNNING), write `<id>.zip.part`, rename atomically, READY |
| `sweep_exports` | every 2 min | re-queue lost exports, retry crashed ones (3 attempts), else FAILED |
| `cleanup_exports` | hourly | delete files after a day (EXPIRED), forget rows after 30 days, remove stray `.part` files |
| `delete_account` | queued | export files → learning events and notes in batches of 5,000 → the user row (CASCADE) |
| `sweep_deletions` | every 5 min | re-queue deletions still waiting after 10 minutes |

**Endpoints** (under `/api/v1`):

| Method | Path | What |
| --- | --- | --- |
| GET | `/me/reminders` | The three reminders, each with `localTime`, `weekday`, `nextAt`, last outcome; `devicesWithPush` |
| POST | `/me/reminders/test` | "Notifications work" to every device of mine, now (422 `NO_PUSH_DEVICE`, 3 a minute) |
| PATCH | `/settings` | + `streakReminderEnabled`, `weeklyDigestEnabled`; any change of time, zone or switch moves the schedule in the same transaction |
| POST | `/me/exports` | 202 + `Location`; returns the export already in flight; 3 a day (429 + `Retry-After`) |
| GET | `/me/exports`, `/me/exports/{id}` | Status; when READY, a **fresh** download link each time (15 minutes) |
| GET | `/exports/{id}/download?expires=&signature=` | The ZIP. **No login:** the HMAC-signed link is the permission. 403 tampered, 410 expired |
| POST | `/me/deletion` | `{password}` → 202. 422 `WRONG_PASSWORD`, 409 `STAFF_ACCOUNT` |

**Account deletion, step by step:**
- **The request** checks the password, marks the user, revokes every refresh token, deletes the devices and the schedules, commits, and queues the job.
- **From that moment:**
  - the access token still in the app gets 401 "This account has been deleted.";
  - refresh and login get 401;
  - no push can reach a phone.
- **The job** removes the data.
- **The email can register again** once the job is done.

**Also fixed (a Phase 6 gap):** `/search` answers include the learner's own notes but weren't `Cache-Control: private, no-store`. A shared cache could have kept one learner's note titles. `/search` and `/exports` are now in the middleware's private prefixes, with a test.

**Scripts:**
- `scripts/check_fcm.py` (from ConnectHub): a dry run checks the key and project; `--token` sends a real push.
- `scripts/measure_reminders.py`: everything below, on the **test** database and Redis db 13.
- The seed gives new accounts their schedules, and the demo learner's daily reminder is on.

**Tests:** 304 (+54):
- `test_reminder_rules.py`: DST cases, plus a Hypothesis property test over 9 unusual zones;
- `test_reminders.py`: the scheduler, every rule, dead tokens, FCM down, rescue, lateness, at most once, SKIP LOCKED, Berlin DST end to end, the weekly summary;
- `test_exports.py`;
- `test_account_deletion.py`.
- **Sabotage checks:** 9, all caught. Each one breaks one guarantee and confirms its test fails.

## Measured

`scripts/measure_reminders.py`, on 100,000 learners in 10 time zones (40% in Karachi, all with a 09:00 daily reminder for the half that turned it on). That makes 249,722 schedule rows. The Mac is an M-series laptop with local PostgreSQL 18 and Redis 8.

| What | Result |
| --- | --- |
| An idle minute (nothing due) | **1.5 ms** |
| The claim query (1,000 of 27,189 due rows) | **1.9 ms**: an index range scan on `next_fire_at`, then the settings by primary key (Memoize). Only due rows are read |
| **The 09:00 spike:** 27,189 due in one minute (20,000 Karachi dailies + Los Angeles' 20:00 streak alerts) | **7.1 s** to claim, advance and queue all of them (3,830/s). Of that, **5.5 s is arq's one-by-one enqueues** (a Redis transaction per job), 0.02 s computing next times, ~1.5 s the database |
| `send_reminder`, per learner | **3.0 ms** median, 4.8 ms p95, **13 SQL statements** |
| The spike's sending, one worker (10 slots) | ~27,189 × 3 ms / 10 ≈ **8 s** |
| Export: 20,000 notes + 3,000 events | **2.7 s**, ZIP 9.1 MB (the notes' text alone is 11.6 MB) |
| Deleting that account (20,000 notes, 3,000 events) | **32 ms** |

**What the numbers say:**
- **The design scales the right way.** The cron's cost depends on how many reminders are *due*, not on how many learners exist: the idle minute costs 1.5 ms with 250,000 rows. The worst minute finishes in a seventh of the minute it has.
- **The next bottleneck is queueing, not the database.** At 100,000 dues in one minute, the enqueues alone would take ~20 s. The fix is in Future Improvements.
- **Deletion in batches isn't needed at this size.** 23,000 rows take 32 ms either way. The batches are cheap insurance for an account with millions of events, where one transaction would hold its locks and write its WAL in one burst. Kept, and said honestly.

**Live check** (API on 8008 + worker + Redis, `PUSH_PROVIDER=log`):
- **The worker sent a real daily reminder.** It was due 22:11:00 Karachi and sent at 22:11:00.7. The log shows "Ready for today's topic? | Next up: Null Safety · 30 min" with `topicId=android-kotlin-null-safety`.
- **The demo learner's reminder was correctly skipped** (`SKIPPED_LEARNED_TODAY`): the seed's streak includes today.
- **The test push** reached the registered device.
- **The export** was READY in about a second: a ZIP with all 8 files and 2 Markdown notes, served `private, no-store`. A tampered link got 403.
- **Deletion:** a wrong password got 422; then 202, the next request 401, and after the job the same email registered again (201).
- **Clean-up:** the throwaway accounts were deleted, and the demo learner's settings were restored.

**Firebase:** you chose a new DevJourney Firebase project. The code is ready; until the service-account key arrives, `PUSH_PROVIDER=log`. With the key: put it in `secrets/`, set `PUSH_PROVIDER=fcm` and `FIREBASE_CREDENTIALS_FILE`, then run `python -m scripts.check_fcm`.

## Backend Concepts Demonstrated

- **A scheduler as an index scan:** store "when is it due" as a UTC instant; each minute read only `next_fire_at <= now`.
- **Wall-clock recurrence, not intervals:**
  - the next time is computed from the clock time in the zone each time, never "+24 h";
  - DST gaps (a time that doesn't exist) and folds (a time that happens twice) are handled by `zoneinfo`'s PEP 495 rules.
- **Claim with `FOR UPDATE SKIP LOCKED`:** many workers share one table of work without double-claiming or waiting on each other.
- **Commit, then enqueue; commit, then push:**
  - a crash loses at most one reminder and never sends one twice (**at-most-once**);
  - the row, not the queue message, is the truth.
- **Idempotent job ids:** `reminder:<user>:<kind>:<due epoch>`, `export:<id>:<attempt>`, `delete-account:<id>`. Queueing twice runs once.
- **Rescue and lateness cutoff:** lost jobs are re-queued; anything more than 30 minutes late is dropped. A stale nudge is worse than none.
- **Rules as pure functions:** `decide(facts)` and the texts, tested without a database or a clock.
- **Notification hygiene:**
  - at most once per kind per day;
  - a quiet gap between nudges;
  - collapse keys replace instead of stacking;
  - separate channels the user can mute;
  - dead tokens removed as FCM reports them;
  - stale devices pruned.
- **Signed URLs** (HMAC over id + expiry, `compare_digest`): a link that works without a login header, for a short time, and can't be altered. The same idea as S3 presigned URLs.
- **Key derivation by label:** the signing key is HMAC(JWT secret, "export download links v1"), so a signature can't be replayed elsewhere.
- **Atomic file publication:** write `.part`, then `os.replace`. A reader sees no file or the whole file.
- **Streaming a big export:** keyset pages of notes, written to the ZIP in a thread (`asyncio.to_thread`) so the worker's other jobs keep running.
- **Partial unique index as a business rule:** one export in flight per learner, enforced by the database under concurrency.
- **202 Accepted + Location + polling:** the standard shape for long work behind an HTTP API.
- **Soft-delete-then-purge account deletion:** the account is invisible immediately, the data is removed asynchronously, and a sweeper retries.

## Data Flow

**A daily reminder (Sara, Karachi, 18:00):**
1. `PATCH /settings {"reminderEnabled": true, "reminderTime": "18:00"}` → `sync_reminder_schedules` → `next_fire_at = 13:00 UTC` (same transaction).
2. **13:00:00 UTC, `schedule_reminders`:**
   - rescue (nothing stuck);
   - `SELECT … WHERE next_fire_at <= now … FOR UPDATE SKIP LOCKED` finds Sara's row;
   - `UPDATE`: `pending_due_at = 13:00`, `next_fire_at = tomorrow 13:00`;
   - COMMIT;
   - `enqueue_job("send_reminder", sara, DAILY, 13:00, _job_id=…)`.
3. **`send_reminder`, step 1** (row locked):
   - `pending_due_at` still 13:00? Yes.
   - Facts: a device with a token, the streak (gaps-and-islands), learned today?, the other nudge's last send.
   - `decide()` returns None (send).
   - Record SENT and clear pending; COMMIT.
4. **Step 2:** `RecommendationService.next(limit=1)` for "Next up: …", then `deliver()`: FCM `send_each_async`. Dead tokens are cleared; a temporary failure is retried once.
5. **`GET /me/reminders`** shows `lastOutcome: SENT`, `nextAt: tomorrow 13:00Z`.

**An export:**
1. `POST /me/exports` → row PENDING (commit) → `enqueue("build_export", id, job_id="export:<id>:0")` → 202 + Location.
2. **The worker:**
   - `UPDATE … SET status = RUNNING WHERE status = PENDING RETURNING user_id` (only one wins);
   - the JSON files, then notes page by page into `<id>.zip.part`;
   - `os.replace` → `<id>.zip`;
   - READY, `expires_at = +24 h`.
3. `GET /me/exports/{id}` → READY + `downloadUrl` (HMAC, 15 minutes).
4. The phone hands the URL to the system downloader → `GET /exports/{id}/download?...` → signature, expiry, row and file are checked → `FileResponse` (`private, no-store`).
5. An hour after the day is over, `cleanup_exports` deletes the file → EXPIRED.

## Important Files

| File | Role |
| --- | --- |
| `app/domain/reminders.py` | When (DST-safe `next_fire_at`), whether (`decide`), what (the texts). Pure |
| `app/jobs/reminder_jobs.py` | The scheduler cron, `send_reminder`, stale-device pruning |
| `app/jobs/export_jobs.py` | Building the ZIP, the sweeper, the cleanup |
| `app/jobs/account_jobs.py` | Account deletion + its sweeper |
| `app/jobs/worker.py` | arq's WorkerSettings: functions, crons, startup (the push sender) |
| `app/core/queue.py` | `enqueue()` from the API, best effort |
| `app/core/push.py` | FCM / log senders, error classification (from ConnectHub) |
| `app/services/push_delivery.py` | One push to all of a learner's devices; dead tokens, one retry |
| `app/services/reminder_service.py` | `sync_reminder_schedules`, `/me/reminders`, the test push |
| `app/services/export_service.py` | Exports, signed links, `open_download` |
| `app/services/account_service.py` | + `request_deletion` |
| `app/models/reminder.py`, `app/models/data_export.py` | The two new tables |
| `alembic/versions/2026_12_03_2155-d17b25181f7f_…py` | The migration + SQL backfill |
| `scripts/measure_reminders.py`, `scripts/check_fcm.py` | Measurement; FCM check |

## Important Classes

- **`ReminderSchedule`:** one enabled reminder: next moment, pending moment, last outcome.
- **`ReminderFacts`** and **`decide()`:** the rule inputs and the decision (None = send).
- **`NextTopic`:** what the texts mention.
- **`Delivery`:** the result of pushing to one learner's devices (devices, sent, failed, removed tokens).
- **`ReminderService`, `ExportService`:** the request side.
- **`DataExport`:** an export's life cycle.
- **`PushMessage`, `PushResult`, `FcmPushSender`, `LogPushSender`:** from ConnectHub.
- **Tests:**
  - `RecordedJobs`: what was queued, with arq-like job-id dedupe; `run_all()` runs it;
  - `FakePushSender`: records; can play dead tokens or FCM down.

## Interview Notes

**"How would you send a daily reminder at each user's local 9 am?"**
- Store the *wall-clock* time and IANA zone, and a precomputed `next_fire_at` in UTC with an index.
- A cron every minute claims `next_fire_at <= now` with `FOR UPDATE SKIP LOCKED`, advances each row by recomputing from the wall clock (not +24 h: DST), commits, then fans out one job per user.
- Cost follows the work due, not the user count: 1.5 ms idle at 250k rows.

**"What happens on the DST night?"**
- A non-existent time (02:30 when clocks jump) fires at 03:30 that day.
- A repeated one fires once: the first occurrence, `fold=0`.
- Tested by hand at both Berlin changes, and by a property test over unusual zones (30-minute and 45-minute offsets).

**"Exactly once?"**
- No: at most once, on purpose.
- The outcome is committed before the push. A crash after the commit loses one reminder; nothing can send it twice.
- For a nudge, a duplicate is worse than a miss. For money, you'd choose differently (an outbox + idempotency key at the receiver).

**"How do you avoid notification fatigue?"**
- Rules evaluated at send time, not schedule time ("already learned today").
- At most once per kind per day, a quiet gap, collapse keys, mutable channels.
- Drop late reminders instead of sending them.

**"Why does the export link work without a login?"**
- System download managers can't add an Authorization header.
- An HMAC over id + expiry makes the URL itself the short-lived permission. `compare_digest` avoids a timing leak.
- In S3, the same thing is a presigned URL.

**"How do you delete an account?"**
- Mark it, and make it invisible at once (tokens, devices, schedules).
- Purge asynchronously with an idempotent job, plus a sweeper.
- Files aren't rows: no cascade reaches them, so delete them explicitly.
- Keep shared history (the audit log) with the name removed: `ON DELETE SET NULL`.

**"How do you test a race?"**
- Force the overlap. Hold a lock in one session and run the code in another, or make the first check "miss" on purpose.
- Then break the protection and check the test fails. Our first two race tests passed even without their protections.

## Findings

1. **`rollback()` inside a job released the row lock.** The text for a reminder uses `CatalogService.snapshot()`, which ends its read-only transaction with `rollback()`. Called inside step 1, that would have released the `FOR UPDATE` lock and expired every loaded object. The weekly-summary test caught it (MissingGreenlet). Fix: step 1 decides and commits; the text is built after the commit.
2. **Two race tests didn't race.** Two crons via `asyncio.gather`, and two POSTs at once, both passed with `SKIP LOCKED` removed, and with the unique index removed. The first call committed before the second one started. Both were rewritten to force the overlap, and all 9 sabotage checks now fail as they should.
3. **Late reminders were queued just to be dropped.** After hours of downtime, the claim queued jobs that would only record "late". Now the claim records `SKIPPED_LATE` itself.
4. **The rescue ran after the claim,** so it re-queued rows claimed a moment earlier whose due time was a few minutes old. The job id made it harmless, but it was noise. The rescue now runs first.
5. **Phase 6's `/search` wasn't `private, no-store`.** Fixed, with a test.

## Learning Checklist

- [ ] Explain why `next_fire_at` is computed from the wall clock each time, and what "+24 hours" would do in March.
- [ ] Find the DST gap and fold cases in `test_reminder_rules.py`, and predict their answers before reading them.
- [ ] Explain each `ReminderOutcome` and which rule produces it.
- [ ] Explain `FOR UPDATE SKIP LOCKED`, and what plain `FOR UPDATE` would do in the held-rows test.
- [ ] Explain why the outcome is committed *before* the push, and what a crash at each step loses.
- [ ] Explain why the catalog read had to move after the commit (Finding 1).
- [ ] Follow a lost job from `forget()` to its rescue, and a 31-minute-late one to `SKIPPED_LATE`.
- [ ] Verify a download link by hand: compute the HMAC in Python, change `expires`, see the 403.
- [ ] Explain `.part` + `os.replace`.
- [ ] Explain why deletion uses 401 (not 403) for the old token, and 422 (not 401) for a wrong password.
- [ ] Read the claim plan in the measurement output: which index, how many rows read?

## Future Improvements

- **Faster fan-out at the spike:**
  - queue jobs with a Redis pipeline, or one job per 100 learners instead of one each;
  - at 100,000 dues in one minute, one-by-one enqueues alone would take ~20 s.
- **Spread the 09:00 wave:** a small random jitter (0–59 s) per learner, as large apps do, so FCM and the worker see a ramp, not a cliff.
- **Stop nudging people who never react:** after N ignored daily reminders, pause them and ask. That needs a "notification opened" signal from the apps.
- **Exports on object storage:** S3 or R2 with presigned URLs, when the API runs on more than one machine. Local files only work with one disk.
- **An email with the link** when an export is ready, for big exports that take minutes.
- **A grace period for deletion** ("cancel within 7 days"), if the product wants one; it needs a reactivation path.
- **iOS push:** needs an APNs key (a paid Apple account). Until then iOS keeps local notifications driven by `GET /me/reminders` (the ROADMAP's decision).
- **Per-learner choices:** the streak alert's time (fixed at 20:00 now) and the first day of the week (Monday).
