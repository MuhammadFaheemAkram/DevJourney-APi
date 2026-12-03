"""
REMINDERS, THE WORKER SIDE (Phase 7).

    schedule_reminders()                    cron, every minute: claims what's due, queues one job each
    send_reminder(user_id, kind, due_at)    one learner, one reminder: check the rules, push
    prune_stale_devices()                   cron, nightly: forget devices not seen for 60 days

TWO STEPS, ON PURPOSE
At 09:00 in a big time zone, thousands of reminders are due in the same
minute. The cron job does only the cheap part, for all of them:

    1. CLAIM   SELECT ... WHERE next_fire_at <= now ... FOR UPDATE SKIP LOCKED   (an index range scan)
    2. ADVANCE next_fire_at = the next wall-clock occurrence, pending_due_at = the due moment
    3. COMMIT, then QUEUE send_reminder(...) for each

and the expensive part (the streak, the next topic, FCM) runs as separate
jobs, spread over every worker process and its concurrent job slots.

SKIP LOCKED lets two worker processes run the cron at the same moment
without claiming the same rows (arq's cron lock already prevents that; this
is the belt to its braces). Committing BEFORE queueing means a crash can
lose a reminder but never send one twice.

WHAT IF A JOB IS LOST? (Redis restarted, the worker was killed)
pending_due_at stays set. Each minute the same cron looks at reminders
"on their way" for more than RESCUE_AFTER and queues them AGAIN (the job id
is the same, so a job that is merely slow isn't doubled). After
REMINDER_MAX_LATENESS_MINUTES the reminder is dropped (SKIPPED_LATE): a
09:00 "time to learn" at 15:00 is noise.

AT MOST ONCE
send_reminder locks the schedule row, checks that it is still the
reminder it was queued for (pending_due_at == due_at), records the outcome,
COMMITS, and only then calls FCM. A crash after the commit loses one
reminder; a crash before it lets the rescue send it. No path sends twice.
"""

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import delete, select, text, update

from app.core import clock
from app.core.config import settings
from app.core.push import get_sender
from app.domain.periods import local_today
from app.domain.reminders import (
    NUDGES,
    NextTopic,
    ReminderFacts,
    daily_message,
    decide,
    digest_message,
    next_fire_at,
    streak_message,
)
from app.models import Device, ReminderKind, ReminderOutcome, ReminderSchedule, User, UserSettings
from app.services.activity import Streak, distinct_totals, learning_streak
from app.services.push_delivery import deliver, push_tokens
from app.services.recommendation_service import RecommendationService

logger = logging.getLogger(__name__)

CLAIM_BATCH = 1000
RESCUE_AFTER = timedelta(minutes=3)

CLAIM_SQL = text(
    """
    SELECT s.user_id, s.kind, s.next_fire_at, us.time_zone, us.reminder_time
    FROM reminder_schedules s
    JOIN user_settings us ON us.user_id = s.user_id
    WHERE s.next_fire_at <= :now
    ORDER BY s.next_fire_at
    LIMIT :limit
    FOR UPDATE OF s SKIP LOCKED
    """
)


def job_id(user_id: uuid.UUID | str, kind: str, due_at: datetime) -> str:
    """One id per (learner, reminder, due moment): queueing it twice runs it once."""
    return f"reminder:{user_id}:{kind}:{int(due_at.timestamp())}"


async def _queue(ctx: dict, user_id, kind: str, due_at: datetime) -> None:
    await ctx["redis"].enqueue_job(
        "send_reminder", str(user_id), str(kind), due_at.isoformat(), _job_id=job_id(user_id, kind, due_at)
    )


# ------------------------------------------------------------------ the cron


async def schedule_reminders(ctx: dict) -> str:
    """Every minute: claim the due reminders, queue a job for each, rescue lost ones."""
    now = clock.utc_now()
    max_lateness = timedelta(minutes=settings.reminder_max_lateness_minutes)
    claimed = 0
    late = 0
    async with ctx["sessions"]() as db:
        # Rescue FIRST: it should only see reminders claimed in EARLIER minutes.
        # (Run after the claim, it re-queued rows claimed a moment ago whose due
        # time was a few minutes old: harmless thanks to the job id, but noise.)
        rescued, dropped = await _rescue(ctx, db, now)
        while True:
            rows = list(await db.execute(CLAIM_SQL, {"now": now, "limit": CLAIM_BATCH}))
            if not rows:
                break
            to_send = []
            changes = []
            for row in rows:
                change = {
                    "user_id": row.user_id,
                    "kind": row.kind,
                    "next_fire_at": next_fire_at(row.kind, row.time_zone, row.reminder_time, after=now),
                    "pending_due_at": None,
                    "last_outcome": None,
                    "last_outcome_at": None,
                }
                if now - row.next_fire_at > max_lateness:
                    # Due long ago (the worker was down): don't queue a job just
                    # to find out it's late. Move on to the next occurrence.
                    change["last_outcome"] = ReminderOutcome.SKIPPED_LATE
                    change["last_outcome_at"] = now
                    late = late + 1
                else:
                    change["pending_due_at"] = row.next_fire_at
                    to_send.append(row)
                changes.append(change)
            # ORM "bulk UPDATE by primary key": one executemany per batch. The
            # outcome columns of the rows that are queued must keep their
            # values, so those rows are updated without them.
            sent_changes = []
            late_changes = []
            for change in changes:
                if change["pending_due_at"] is None:
                    late_changes.append(change)
                else:
                    sent_changes.append(
                        {key: change[key] for key in ("user_id", "kind", "next_fire_at", "pending_due_at")}
                    )
            if sent_changes:
                await db.execute(update(ReminderSchedule), sent_changes)
            if late_changes:
                await db.execute(update(ReminderSchedule), late_changes)
            await db.commit()
            for row in to_send:
                await _queue(ctx, row.user_id, row.kind, row.next_fire_at)
            claimed = claimed + len(to_send)
            if len(rows) < CLAIM_BATCH:
                break
    late = late + dropped
    if claimed or rescued or late:
        logger.info("Reminders: %s due, %s re-queued, %s dropped as late", claimed, rescued, late)
    return f"{claimed} due, {rescued} re-queued, {late} late"


async def _rescue(ctx: dict, db, now: datetime) -> tuple[int, int]:
    """Reminders 'on their way' for too long: queue them again, or drop them when late."""
    max_lateness = timedelta(minutes=settings.reminder_max_lateness_minutes)
    stuck = list(
        await db.execute(
            select(ReminderSchedule.user_id, ReminderSchedule.kind, ReminderSchedule.pending_due_at).where(
                ReminderSchedule.pending_due_at.is_not(None),
                ReminderSchedule.pending_due_at < now - RESCUE_AFTER,
            )
        )
    )
    rescued = 0
    dropped = 0
    for user_id, kind, due_at in stuck:
        if now - due_at > max_lateness:
            await db.execute(
                update(ReminderSchedule)
                .where(
                    ReminderSchedule.user_id == user_id,
                    ReminderSchedule.kind == kind,
                    ReminderSchedule.pending_due_at == due_at,
                )
                .values(pending_due_at=None, last_outcome=ReminderOutcome.SKIPPED_LATE, last_outcome_at=now)
            )
            dropped = dropped + 1
        else:
            await _queue(ctx, user_id, kind, due_at)
            rescued = rescued + 1
    await db.commit()
    return rescued, dropped


# ---------------------------------------------------------- one reminder


async def send_reminder(ctx: dict, user_id: str, kind: str, due_at: str) -> str:
    learner_id = uuid.UUID(user_id)
    reminder_kind = ReminderKind(kind)
    due = datetime.fromisoformat(due_at)
    now = clock.utc_now()

    async with ctx["sessions"]() as db:
        # STEP 1, one short transaction with the schedule row LOCKED:
        # still the reminder we were queued for? Then decide and RECORD it.
        schedule = await db.scalar(
            select(ReminderSchedule)
            .where(ReminderSchedule.user_id == learner_id, ReminderSchedule.kind == reminder_kind)
            .with_for_update()
        )
        # Turned off meanwhile, moved to a new time, or already handled (a
        # re-queued copy of a job that did finish): nothing to do.
        if schedule is None or schedule.pending_due_at != due:
            return "stale"

        user = await db.get(User, learner_id)
        facts = None
        if now - due > timedelta(minutes=settings.reminder_max_lateness_minutes):
            outcome = ReminderOutcome.SKIPPED_LATE
        elif user is None or not user.is_active:
            outcome = ReminderOutcome.SKIPPED_NO_DEVICE
        else:
            facts = await _facts(db, learner_id, schedule, now)
            outcome = decide(facts.reminder, timedelta(minutes=settings.reminder_quiet_gap_minutes))

        schedule.pending_due_at = None
        schedule.last_outcome = outcome or ReminderOutcome.SENT
        schedule.last_outcome_at = now
        if outcome is None:
            schedule.last_sent_at = now
        await db.commit()  # BEFORE the push: at most once (module docstring)
        if outcome is not None:
            return str(outcome)

        # STEP 2, after the commit: the text, then FCM. Building the text
        # reads the catalog snapshot, whose service ends its read with
        # rollback(); inside step 1 that would have RELEASED the row lock
        # (and expired every loaded object). Found by the weekly-summary test.
        title, body, data, collapse_key, channel = await _message(db, user, learner_id, reminder_kind, facts)
        delivery = await deliver(
            db, ctx.get("push") or get_sender(), learner_id, title, body, data, collapse_key, channel
        )
        if delivery.sent == 0:
            await db.execute(
                update(ReminderSchedule)
                .where(ReminderSchedule.user_id == learner_id, ReminderSchedule.kind == reminder_kind)
                .values(last_outcome=ReminderOutcome.FAILED)
            )
            await db.commit()
            return "FAILED"
        return f"SENT to {delivery.sent} device(s)"


class Facts:
    """What step 1 learned, kept for step 2's text."""

    def __init__(self, reminder: ReminderFacts, streak: Streak, today):
        self.reminder = reminder
        self.streak = streak
        self.today = today


async def _facts(db, learner_id: uuid.UUID, schedule: ReminderSchedule, now: datetime) -> Facts:
    """Fresh facts for the rules (app/domain/reminders.py): plain reads, no commit, no rollback."""
    settings_row = await db.get_one(UserSettings, learner_id)
    today = local_today(now, settings_row.time_zone)
    streak = await learning_streak(db, learner_id, today)

    other_sent_at = None
    if schedule.kind in NUDGES:
        other_kind = ReminderKind.STREAK if schedule.kind == ReminderKind.DAILY else ReminderKind.DAILY
        other_sent_at = await db.scalar(
            select(ReminderSchedule.last_sent_at).where(
                ReminderSchedule.user_id == learner_id, ReminderSchedule.kind == other_kind
            )
        )

    reminder = ReminderFacts(
        kind=schedule.kind,
        now=now,
        time_zone=settings_row.time_zone,
        has_device=len(await push_tokens(db, learner_id)) > 0,
        learned_today=streak.learned_today,
        streak_current=streak.current,
        last_learning_date=streak.last_learning_date,
        last_sent_at=schedule.last_sent_at,
        other_nudge_sent_at=other_sent_at,
    )
    return Facts(reminder, streak, today)


async def _message(db, user: User, learner_id: uuid.UUID, kind: ReminderKind, facts: Facts):
    """(title, body, data, collapse key, Android channel). May end the session's transaction."""
    streak = facts.streak
    today = facts.today
    # Built while `user` is still loaded: RecommendationService reads user.id now.
    recommendations = await RecommendationService(db, user).next(limit=1)
    next_topic = None
    if recommendations.items:
        topic = recommendations.items[0].topic
        next_topic = NextTopic(id=topic.id, title=topic.title, minutes=topic.estimated_minutes)

    data = {"type": "REMINDER", "kind": str(kind)}
    if next_topic is not None:
        data["topicId"] = next_topic.id  # the app opens this topic when the notification is tapped

    if kind == ReminderKind.DAILY:
        title, body = daily_message(streak.current, next_topic, recommendations.reviews_due)
        # Same collapse key for both nudges: the 20:00 streak alert REPLACES
        # an unread 09:00 reminder instead of stacking under it.
        return title, body, data, "reminder", "reminders"
    if kind == ReminderKind.STREAK:
        title, body = streak_message(streak.current, next_topic, recommendations.reviews_due)
        return title, body, data, "reminder", "reminders"

    # WEEKLY_DIGEST: last week, Monday to Sunday, on the learner's calendar.
    this_monday = today - timedelta(days=today.weekday())
    totals = await distinct_totals(db, learner_id, this_monday - timedelta(days=7), this_monday)
    title, body = digest_message(
        totals.topics_completed, totals.minutes, totals.learning_days, streak.current, next_topic
    )
    return title, body, data, "digest", "digest"


# ------------------------------------------------------------ housekeeping


async def prune_stale_devices(ctx: dict) -> str:
    """
    Nightly: devices not seen for DEVICE_STALE_DAYS are deleted. The app
    checks in (PUT /me/devices/...) on every start, so 60 days of silence
    means it was uninstalled, or the phone is in a drawer. Its token is almost
    certainly dead; FCM itself drops tokens of devices offline for 270 days.
    """
    cutoff = clock.utc_now() - timedelta(days=settings.device_stale_days)
    async with ctx["sessions"]() as db:
        result = await db.execute(delete(Device).where(Device.last_seen_at < cutoff))
        await db.commit()
    if result.rowcount:
        logger.info("Pruned %s stale device(s)", result.rowcount)
    return f"{result.rowcount} stale device(s) removed"
