"""
REMINDERS, THE PURE PART (Phase 7): WHEN each reminder is due, WHETHER it
should go out, and WHAT it says. No database, no clock: every input is a
parameter, so the tests can try any time zone, any DST change, any day.

    next_fire_at(kind, "Europe/Berlin", time(9, 0), after=<instant>)  -> the next 09:00 in Berlin, as UTC
    decide(facts)                                                    -> None (send it) or why not
    daily_message(...), streak_message(...), digest_message(...)     -> (title, body)

THE THREE REMINDERS
                    when (learner's own clock)   sent only if ...
    DAILY           reminder_time (they choose)  they haven't learned today
    STREAK          20:00                        their streak would END tonight
                                                 (alive thanks to yesterday, nothing today)
    WEEKLY_DIGEST   Monday 08:00                 they learned in the last 14 days

WALL-CLOCK TIME, NOT "EVERY 24 HOURS"
"09:00 every day" is a time on the learner's clock. Twice a year that clock
jumps: in Berlin, the day of the spring change has only 23 hours. A schedule
of "previous + 24 h" would fire at 10:00 from then on. So the next moment is
always computed FROM THE CLOCK TIME: "the next date whose 09:00 in
Europe/Berlin is after now", converted to UTC. Moving to another time zone
(PATCH /settings) recomputes it the same way.

THE TWO TRAPS OF A DST CHANGE (zoneinfo, PEP 495):
  - a time that DOESN'T EXIST: 02:30 on the spring-forward night (clocks jump
    02:00 -> 03:00). Python reads it with the offset from BEFORE the jump, so
    it lands at 03:30 local: the reminder comes half an hour "late", once,
    and it doesn't skip the day. (What iOS and Android alarms do too.)
  - a time that happens TWICE: 02:30 on the fall-back night. `fold=0` picks
    the FIRST one; the second never fires (the next one must be after now,
    and it's the same date).

NOT TOO MANY PUSHES (people turn off notifications that nag)
  - each kind at most once a day (the digest: once a week), even if the
    learner moves the reminder time to later on the same day;
  - DAILY and STREAK are both "nudges": none goes out less than the QUIET GAP
    (2 hours) after the other. A daily reminder at 19:00 makes the 20:00
    streak alert unnecessary;
  - the digest is information, not a nudge: it has its own Android channel
    (the user can mute it alone) and ignores the quiet gap.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from app.models.enums import ReminderKind, ReminderOutcome

STREAK_TIME = time(20, 0)
DIGEST_TIME = time(8, 0)
DIGEST_WEEKDAY = 0  # Monday (date.weekday())
INACTIVE_AFTER_DAYS = 14  # no digest when nothing was learned for this long
DIGEST_MIN_DAYS_APART = 6  # "once a week", with a day of slack for time zone changes

NUDGES = (ReminderKind.DAILY, ReminderKind.STREAK)


def local_time_for(kind: ReminderKind, reminder_time: time) -> time:
    """The clock time a reminder fires at (only DAILY's is the learner's choice)."""
    if kind == ReminderKind.DAILY:
        return reminder_time
    if kind == ReminderKind.STREAK:
        return STREAK_TIME
    return DIGEST_TIME


def next_fire_at(kind: ReminderKind, time_zone: str, reminder_time: time, after: datetime) -> datetime:
    """
    The first moment AFTER `after` (strictly) when this reminder is due, in UTC.

    Walks forward day by day on the learner's calendar (at most 8 days: the
    digest waits for a Monday) and returns the first candidate in the future.
    """
    zone = ZoneInfo(time_zone)
    clock_time = local_time_for(kind, reminder_time)
    day = after.astimezone(zone).date()
    for _ in range(9):
        if kind != ReminderKind.WEEKLY_DIGEST or day.weekday() == DIGEST_WEEKDAY:
            # combine() with tzinfo: a WALL-CLOCK time in that zone (fold=0, see above).
            candidate = datetime.combine(day, clock_time, tzinfo=zone).astimezone(UTC)
            if candidate > after:
                return candidate
        day = day + timedelta(days=1)
    raise AssertionError("unreachable: a week always has a Monday")


@dataclass(frozen=True)
class ReminderFacts:
    """Everything decide() needs, gathered by the job (app/jobs/reminder_jobs.py)."""

    kind: ReminderKind
    now: datetime  # UTC
    time_zone: str
    has_device: bool  # a device with a push token
    learned_today: bool
    streak_current: int
    last_learning_date: date | None
    last_sent_at: datetime | None  # THIS kind's last push
    other_nudge_sent_at: datetime | None  # the other nudge's last push (DAILY <-> STREAK)


def decide(facts: ReminderFacts, quiet_gap: timedelta) -> ReminderOutcome | None:
    """None = send it. Otherwise: the reason it's skipped (shown in GET /me/reminders)."""
    if not facts.has_device:
        return ReminderOutcome.SKIPPED_NO_DEVICE

    zone = ZoneInfo(facts.time_zone)
    today = facts.now.astimezone(zone).date()

    if facts.kind == ReminderKind.WEEKLY_DIGEST:
        if facts.last_learning_date is None or facts.last_learning_date < today - timedelta(days=INACTIVE_AFTER_DAYS):
            return ReminderOutcome.SKIPPED_INACTIVE
        if facts.last_sent_at is not None and facts.now - facts.last_sent_at < timedelta(days=DIGEST_MIN_DAYS_APART):
            return ReminderOutcome.SKIPPED_ALREADY_SENT
        return None

    # The two nudges.
    if facts.kind == ReminderKind.DAILY and facts.learned_today:
        return ReminderOutcome.SKIPPED_LEARNED_TODAY
    if facts.kind == ReminderKind.STREAK and (facts.streak_current == 0 or facts.learned_today):
        return ReminderOutcome.SKIPPED_NOT_AT_RISK
    if facts.last_sent_at is not None and facts.last_sent_at.astimezone(zone).date() == today:
        return ReminderOutcome.SKIPPED_ALREADY_SENT
    if facts.other_nudge_sent_at is not None and facts.now - facts.other_nudge_sent_at < quiet_gap:
        return ReminderOutcome.SKIPPED_QUIET
    return None


# ------------------------------------------------------------------ the texts
# Short: a notification shows ~40 characters of title and ~100 of body before
# cutting. The numbers come first, because that's what people read.


def plural(count: int, word: str) -> str:
    """plural(1, "topic") -> "1 topic"; plural(3, "topic") -> "3 topics"."""
    if count == 1:
        return f"1 {word}"
    return f"{count} {word}s"


@dataclass(frozen=True)
class NextTopic:
    id: str
    title: str
    minutes: int


def daily_message(streak: int, next_topic: NextTopic | None, reviews_due: int) -> tuple[str, str]:
    if streak > 0:
        title = f"Keep your {streak}-day streak going"
    else:
        title = "Ready for today's topic?"
    if next_topic is not None:
        body = f"Next up: {next_topic.title} · {next_topic.minutes} min"
        if reviews_due > 0:
            body = body + f" · {plural(reviews_due, 'review')} due"
    elif reviews_due > 0:
        body = f"{plural(reviews_due, 'topic')} ready for a quick review"
    else:
        body = "You finished everything you started. Pick your next roadmap!"
    return title, body


def streak_message(streak: int, next_topic: NextTopic | None, reviews_due: int) -> tuple[str, str]:
    title = f"Your {streak}-day streak ends at midnight"
    if reviews_due > 0:
        # A review is the quickest way to keep a streak (it counts as learning).
        body = f"A quick review keeps it: {plural(reviews_due, 'topic')} due."
    elif next_topic is not None:
        body = f"One topic keeps it alive: {next_topic.title} ({next_topic.minutes} min)"
    else:
        body = "Any topic or review today keeps it alive."
    return title, body


def digest_message(
    topics: int, minutes: int, learning_days: int, streak: int, next_topic: NextTopic | None
) -> tuple[str, str]:
    title = "Your week in DevJourney"
    if learning_days == 0:
        body = "Last week was quiet."
        if next_topic is not None:
            body = body + f" {next_topic.title} is a good restart ({next_topic.minutes} min)."
        return title, body
    parts = [plural(topics, "topic"), f"{minutes} min", plural(learning_days, "learning day")]
    if streak > 0:
        parts.append(f"{streak}-day streak")
    return title, "Last week: " + " · ".join(parts)
