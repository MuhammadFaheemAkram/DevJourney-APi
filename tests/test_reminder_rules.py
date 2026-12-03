"""
Phase 7: the pure part of reminders (app/domain/reminders.py). No database.

    next_fire_at   wall-clock times across time zones and DST changes (+ Hypothesis)
    decide         every reason a reminder is skipped
    *_message      the texts
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.reminders import (
    NextTopic,
    ReminderFacts,
    daily_message,
    decide,
    digest_message,
    local_time_for,
    next_fire_at,
    streak_message,
)
from app.models import ReminderKind, ReminderOutcome

DAILY = ReminderKind.DAILY
STREAK = ReminderKind.STREAK
DIGEST = ReminderKind.WEEKLY_DIGEST
NINE = time(9, 0)
QUIET = timedelta(hours=2)


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


# ------------------------------------------------------------- when


def test_daily_is_the_next_local_time_after_now():
    # 12:00 UTC = 17:00 in Karachi: today's 09:00 has passed -> tomorrow 09:00 PKT = 04:00 UTC.
    assert next_fire_at(DAILY, "Asia/Karachi", NINE, after=utc("2026-12-03T12:00:00Z")) == utc("2026-12-04T04:00:00Z")
    # 02:00 UTC = 07:00 in Karachi: today's 09:00 is still ahead.
    assert next_fire_at(DAILY, "Asia/Karachi", NINE, after=utc("2026-12-03T02:00:00Z")) == utc("2026-12-03T04:00:00Z")


def test_exactly_at_the_due_moment_means_the_next_day():
    # "After" is strict: the reminder that is due NOW is not due again.
    due = utc("2026-12-04T04:00:00Z")
    assert next_fire_at(DAILY, "Asia/Karachi", NINE, after=due) == utc("2026-12-05T04:00:00Z")


def test_streak_alert_is_20_00_and_digest_is_monday_08_00():
    after = utc("2026-12-03T12:00:00Z")  # Thursday
    assert next_fire_at(STREAK, "Asia/Karachi", NINE, after=after) == utc("2026-12-03T15:00:00Z")  # today 20:00 PKT
    assert next_fire_at(DIGEST, "Asia/Karachi", NINE, after=after) == utc("2026-12-07T03:00:00Z")  # Mon 08:00 PKT


def test_a_day_with_a_dst_change_keeps_the_wall_clock_time():
    # Berlin moves to summer time on Sunday 2027-03-28 (02:00 -> 03:00): that day has 23 hours.
    saturday = next_fire_at(DAILY, "Europe/Berlin", NINE, after=utc("2027-03-27T00:00:00Z"))
    sunday = next_fire_at(DAILY, "Europe/Berlin", NINE, after=saturday)
    assert saturday == utc("2027-03-27T08:00:00Z")  # 09:00 CET (UTC+1)
    assert sunday == utc("2027-03-28T07:00:00Z")  # 09:00 CEST (UTC+2)
    assert sunday - saturday == timedelta(hours=23)  # "+24 hours" would have said 10:00


def test_a_time_that_does_not_exist_fires_after_the_jump_on_that_day():
    # 02:30 doesn't exist in Berlin on 2027-03-28: it fires at 03:30 local, the same day.
    due = next_fire_at(DAILY, "Europe/Berlin", time(2, 30), after=utc("2027-03-27T12:00:00Z"))
    local = due.astimezone(ZoneInfo("Europe/Berlin"))
    assert local.date() == date(2027, 3, 28)
    assert (local.hour, local.minute) == (3, 30)


def test_a_time_that_happens_twice_fires_once():
    # Berlin goes back on 2027-10-31: 02:30 happens at 00:30 UTC (CEST) AND 01:30 UTC (CET).
    first = next_fire_at(DAILY, "Europe/Berlin", time(2, 30), after=utc("2027-10-30T12:00:00Z"))
    assert first == utc("2027-10-31T00:30:00Z")  # the first one
    # From there, the next is TOMORROW, never the second 02:30 an hour later.
    assert next_fire_at(DAILY, "Europe/Berlin", time(2, 30), after=first) == utc("2027-11-01T01:30:00Z")


ZONES = ["UTC", "Asia/Karachi", "Europe/Berlin", "America/New_York", "Australia/Lord_Howe", "Asia/Kathmandu",
         "America/St_Johns", "Pacific/Chatham", "America/Santiago"]


@settings(max_examples=400, deadline=None)
@given(
    kind=st.sampled_from(list(ReminderKind)),
    zone=st.sampled_from(ZONES),
    clock_time=st.times().map(lambda value: value.replace(second=0, microsecond=0)),
    after=st.datetimes(min_value=datetime(2026, 1, 1), max_value=datetime(2031, 1, 1)).map(lambda value: value.replace(tzinfo=UTC)),
)
def test_next_fire_at_properties(kind, zone, clock_time, after):
    due = next_fire_at(kind, zone, clock_time, after=after)
    local = due.astimezone(ZoneInfo(zone))

    # 1. Always in the future, and soon: within 2 days, or 8 for the weekly one.
    assert due > after
    assert due - after <= timedelta(days=8 if kind == DIGEST else 2)
    # 2. It's the requested wall-clock time; or, when that time doesn't exist
    #    that day (a DST gap), it's shifted forward by the gap (at most 1 hour;
    #    Lord Howe's gap is 30 minutes).
    wanted = local_time_for(kind, clock_time)
    planned = datetime.combine(local.date(), wanted)
    shift = local.replace(tzinfo=None) - planned
    assert timedelta(0) <= shift <= timedelta(hours=1)
    # 3. The weekly one is always on a Monday (in the learner's zone).
    if kind == DIGEST:
        assert local.weekday() == 0
    # 4. Nothing was skipped: asking again from just before it gives the same moment.
    assert next_fire_at(kind, zone, clock_time, after=due - timedelta(microseconds=1)) == due


# ------------------------------------------------------------- whether

NOW = utc("2026-12-03T15:00:00Z")  # 20:00 in Karachi


def facts(**changes) -> ReminderFacts:
    values = {
        "kind": DAILY,
        "now": NOW,
        "time_zone": "Asia/Karachi",
        "has_device": True,
        "learned_today": False,
        "streak_current": 3,
        "last_learning_date": date(2026, 12, 2),
        "last_sent_at": None,
        "other_nudge_sent_at": None,
    }
    values.update(changes)
    return ReminderFacts(**values)


def test_a_daily_reminder_goes_out_when_nothing_was_learned_today():
    assert decide(facts(), QUIET) is None


def test_no_device_comes_first():
    assert decide(facts(has_device=False, learned_today=True), QUIET) == ReminderOutcome.SKIPPED_NO_DEVICE


def test_learned_today_skips_the_daily_reminder():
    assert decide(facts(learned_today=True), QUIET) == ReminderOutcome.SKIPPED_LEARNED_TODAY


def test_streak_alert_only_when_the_streak_is_at_risk():
    assert decide(facts(kind=STREAK), QUIET) is None
    assert decide(facts(kind=STREAK, streak_current=0), QUIET) == ReminderOutcome.SKIPPED_NOT_AT_RISK
    assert decide(facts(kind=STREAK, learned_today=True), QUIET) == ReminderOutcome.SKIPPED_NOT_AT_RISK


def test_once_a_day_on_the_learners_calendar():
    # Sent at 09:00 Karachi today -> not again today, even at another time.
    this_morning = utc("2026-12-03T04:00:00Z")
    assert decide(facts(last_sent_at=this_morning), QUIET) == ReminderOutcome.SKIPPED_ALREADY_SENT
    # Sent yesterday evening (23:30 Karachi = 18:30 UTC): today is a new day.
    assert decide(facts(last_sent_at=utc("2026-12-02T18:30:00Z")), QUIET) is None


def test_the_quiet_gap_between_the_two_nudges():
    an_hour_ago = NOW - timedelta(hours=1)
    assert decide(facts(kind=STREAK, other_nudge_sent_at=an_hour_ago), QUIET) == ReminderOutcome.SKIPPED_QUIET
    assert decide(facts(kind=STREAK, other_nudge_sent_at=NOW - timedelta(hours=3)), QUIET) is None


def test_the_digest_ignores_the_quiet_gap_but_not_inactivity():
    digest = facts(kind=DIGEST, other_nudge_sent_at=NOW - timedelta(minutes=5))
    assert decide(digest, QUIET) is None
    assert decide(facts(kind=DIGEST, last_learning_date=None), QUIET) == ReminderOutcome.SKIPPED_INACTIVE
    assert decide(facts(kind=DIGEST, last_learning_date=date(2026, 11, 18)), QUIET) == ReminderOutcome.SKIPPED_INACTIVE
    assert decide(facts(kind=DIGEST, last_learning_date=date(2026, 11, 20)), QUIET) is None
    last_week = NOW - timedelta(days=7)
    assert decide(facts(kind=DIGEST, last_sent_at=last_week), QUIET) is None
    assert decide(facts(kind=DIGEST, last_sent_at=NOW - timedelta(days=2)), QUIET) == ReminderOutcome.SKIPPED_ALREADY_SENT


# ------------------------------------------------------------- what

ROOM = NextTopic(id="android-room", title="Room", minutes=40)


def test_daily_texts():
    assert daily_message(5, ROOM, 0) == ("Keep your 5-day streak going", "Next up: Room · 40 min")
    assert daily_message(0, ROOM, 2) == ("Ready for today's topic?", "Next up: Room · 40 min · 2 reviews due")
    assert daily_message(0, None, 1)[1] == "1 topic ready for a quick review"
    assert "Pick your next roadmap" in daily_message(0, None, 0)[1]


def test_streak_texts_prefer_a_quick_review():
    assert streak_message(4, ROOM, 0) == ("Your 4-day streak ends at midnight", "One topic keeps it alive: Room (40 min)")
    assert streak_message(4, ROOM, 3)[1] == "A quick review keeps it: 3 topics due."


def test_digest_texts():
    assert digest_message(4, 95, 3, 5, ROOM) == (
        "Your week in DevJourney",
        "Last week: 4 topics · 95 min · 3 learning days · 5-day streak",
    )
    assert digest_message(1, 20, 1, 0, None)[1] == "Last week: 1 topic · 20 min · 1 learning day"
    assert digest_message(0, 0, 0, 0, ROOM)[1] == "Last week was quiet. Room is a good restart (40 min)."
