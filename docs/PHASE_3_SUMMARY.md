# Phase 3 Summary: Goals, Streaks, Dashboard and Analytics

## Phase Goal

Turn the Phase 2 history into the numbers learners see: **goals** that start over every day, week or month on their own calendar and move by themselves; a **streak** that survives un-completing; a **live dashboard** (Android's was hard-coded); and **analytics** for a chart. All of it in a fixed number of queries.

## What Was Implemented

**Tables** (migration `397a8d9d1a4a`):
- `goals`: client UUID, title, `period` (DAILY / WEEKLY / MONTHLY), `mode` (MANUAL / TOPICS / CHALLENGES / MINUTES), `target_count` 1–10,000, last write wins by `updated_at`, tombstone;
- `goal_period_counts`: a MANUAL goal's count per `(goal, period, period_start)`, last write wins by `changed_at`.

**Endpoints** (under `/api/v1/me`, login required):

| Method | Path | What it does |
| --- | --- | --- |
| GET | `/goals` | My live goals, each with its **current period's** count, start and last day |
| PUT | `/goals/{id}` | Create or update (last write wins) |
| DELETE | `/goals/{id}?occurredAt=` | Soft delete |
| PUT | `/goals/{id}/progress` | MANUAL goals: `{count, occurredAt}` (absolute, capped at the target) |
| GET | `/dashboard` | Streak, today's count, overall completion, active roadmap + next topic, 3 recent notes, 3 open challenges, goals done |
| GET | `/analytics?range=` | `WEEK`, `MONTH`, `LAST_7_DAYS`, `LAST_30_DAYS`: one entry per day (zeros included) + totals + streak + goals |

**Code:**
- `app/domain/periods.py`: half-open period math on the learner's calendar (ISO weeks);
- `app/services/activity.py`: the streak (gaps and islands in SQL), completions per window, per-day activity with `generate_series`;
- `GoalService`, `InsightsService`.

**Demo learner:** 4 goals.
- "1 topic a day" (done today, automatically).
- "5 hours this week" (180 of 300 minutes, counted from the streak).
- "2 challenges this month" (0).
- "Read docs 3 times a week" (manual, 1).

The dashboard shows the 7-day streak, Android active at 42%, and `android-stateflow` as the next topic.

**Tests:** 143 (30 new): `test_goals.py`, `test_insights.py`.

**Measured query counts:** dashboard 11, analytics 10, goals 5. They stay the same with more progress or more goals (tested).

**Improvements beyond the plan:**
- **Automatic goal modes.** TOPICS, CHALLENGES and MINUTES goals count from the history with no extra call from the app. Both apps only had manual counters.
- **`atRisk` on the streak** ("alive thanks to yesterday, nothing yet today"), ready for Phase 7's evening reminder.
- **Longest streak.**
- **Calendar and rolling ranges** side by side, with the difference explained in the schema.
- **Not built:** the plan's "Redis read cache only if measurements ask for it". The measurements don't ask (fixed, small query counts), so there is no cache.

## Backend Concepts Demonstrated

1. **Lazy rollover.** Nothing resets at midnight. The current period is computed from "now" in the learner's time zone on every read; a manual goal's count is stored per period, so a new period has no row (= 0); automatic goals store no count at all. No cron job, no missed runs, no 24 midnights a day.
2. **Half-open ranges `[start, end)`.** `start <= day < end`, consecutive periods touch without overlapping, and month lengths never matter. People see the inclusive last day; the code never does "+1 day" arithmetic.
3. **The learner's calendar.** "Today" = `utc_now()` in their IANA zone; events carry `local_date` from Phase 2. At 02:30 in Karachi it's tomorrow for them.
4. **Gaps and islands.** `local_date - ROW_NUMBER()` is constant across consecutive days, so `GROUP BY` that value gives each streak run in one query.
5. **Today's grace.** A streak that reached yesterday is still alive today. Android showed 0 every morning.
6. **History vs state, applied.** A completion counts on its day even if the topic was later uncompleted (you did study it). Un-complete + re-complete no longer breaks a streak. Each topic counts once per window.
7. **Idempotent counters.** Manual progress is an absolute count per period (`PUT {count}`), never "+1", so outbox retries can't double count. `occurredAt` chooses the period, so a tap at 23:50 that syncs after midnight counts for its own day.
8. **`period` in the key.** Changing a goal from DAILY to WEEKLY can't reuse Monday's daily count as the week's.
9. **`generate_series` + LEFT JOIN + COALESCE.** A chart needs empty days too; SQL makes the list of days and keeps the ones with no learning as 0.
10. **COUNT(CASE …)** to count two kinds of rows in one pass.
11. **Fixed query counts for lists.** Goals: all goals, all manual counts, all completions since the earliest period start, then Python assigns them (3 queries for 1 goal or 100).
12. **Product rules in one place.** The "active roadmap" rule (selected → furthest along → first unfinished) is shared by both apps instead of living twice in Kotlin and Swift.

## Data Flow

**`GET /me/goals`**
```
settings.time_zone → today (the learner's date)
SELECT live goals                                         (1)
period_bounds(goal.period, today) for each → [start, end)
MANUAL:    SELECT goal_period_counts for those goals       (1)   no row = 0 = the rollover
AUTOMATIC: SELECT DISTINCT completions since the earliest start, joined to topics for minutes (1)
Python: per goal, filter to its [start, end), count each topic once → currentCount, isCompleted, percent
```

**The streak**
```
learning_events (TOPIC_COMPLETED / CHALLENGE_COMPLETED) → DISTINCT local_date ≤ today
→ local_date - ROW_NUMBER() = island → GROUP BY island → runs (first, last, length)
current = newest run's length if it ends today or yesterday; longest = max length
```

## Important Files

| File | Role |
| --- | --- |
| `app/models/goal.py` | `goals`, `goal_period_counts`, why there's no reset job |
| `app/domain/periods.py` | `local_today`, `period_bounds` (half-open, ISO weeks) |
| `app/services/activity.py` | Streak SQL, completions, per-day activity |
| `app/services/goal_service.py` | Goals CRUD, manual counts, `goal_responses` |
| `app/services/insights_service.py` | Dashboard rules, analytics ranges |
| `app/schemas/insights.py` | Goal, streak, dashboard, analytics shapes |
| `app/api/routes/goals.py`, `insights.py` | The endpoints |
| `tests/test_goals.py`, `tests/test_insights.py` | 30 tests |

## Important Classes

- `Goal`, `GoalPeriodCount`; enums `GoalPeriod`, `GoalMode`.
- `Streak` (with `at_risk`), `Completion`, `DayActivity` (dataclasses in `activity.py`).
- `GoalService` (`list`, `put`, `delete`, `set_progress`, `summary`) and the shared `goal_responses()`.
- `InsightsService` (`dashboard`, `analytics`), `choose_active_roadmap()`, `range_bounds()`.
- Schemas: `GoalWrite`, `GoalProgressWrite`, `GoalResponse`, `StreakResponse`, `DashboardResponse`, `AnalyticsRange`, `AnalyticsResponse`.

## Interview Notes

- **"How do you reset daily goals at midnight for users in every time zone?"** You don't. Store counts per period and compute the current period from now in the user's zone when reading. A new period simply has no data. No job, no missed runs, and history stays.
- **"How do you compute a streak in SQL?"** Gaps and islands: distinct days, subtract `ROW_NUMBER()`, group by the result. One query regardless of history length.
- **"Which day does an event belong to?"** The user's local calendar day at that moment, stored at write time, so later time-zone changes don't move the past.
- **"Why `[start, end)`?"** No overlap between consecutive periods, simple membership checks, and no month-length logic.
- **"How do you make a counter safe to retry?"** Send the absolute value for a specific period, not a delta.
- **"How do you return a continuous series with gaps filled?"** `generate_series` for the days, LEFT JOIN the aggregates, COALESCE to 0.
- **"Calendar vs rolling windows?"** "This week" starts Monday and fills up; "last 7 days" always has 7 days. Goals are calendar-based; trend charts are often rolling.

## Learning Checklist

- [ ] I can explain lazy rollover and why there's no midnight job.
- [ ] I can compute `period_bounds` for a Sunday, a Monday and December by hand.
- [ ] I can explain the gaps-and-islands trick with a 5-row example.
- [ ] I can say why un-completing a topic doesn't break the streak but does lower the current percentage.
- [ ] I can explain why manual progress is `{count}` and not `{delta}`.
- [ ] I can explain why `period` is part of `goal_period_counts`' key.
- [ ] I can write a `generate_series` query that fills empty days with 0.
- [ ] I can state the active-roadmap rule and the recommended-topic rule.

## Future Improvements

- A "first day of week" setting (Sunday for US users).
- **Goal history** ("you hit this goal 5 weeks in a row") from `goal_period_counts` and past windows.
- The streak query scans the learner's whole history. Fine at thousands of events; Phase 8's partitions and a "streak so far" cache would bound it for very old accounts.
- Phase 5 makes the recommended topic prerequisite-aware and adds spaced review to the dashboard.
- Phase 7 uses `atRisk` for the "streak at risk" evening reminder.
