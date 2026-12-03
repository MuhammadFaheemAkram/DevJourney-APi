"""
Phase 7: reminders end to end, against the test database.

The scheduler (schedule_reminders) and the per-learner job (send_reminder)
are called directly, with the frozen clock moved to the moment a reminder is
due; pushes land in the fake FCM (push_sender). Sara is in Karachi (UTC+5,
no DST) unless a test says otherwise; the tests start on Thursday
2026-12-03 at 12:00:30 UTC = 17:00 in Karachi.
"""

import asyncio
import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.jobs.reminder_jobs import CLAIM_SQL, prune_stale_devices, schedule_reminders, send_reminder
from app.models import Device, ReminderKind, ReminderOutcome, ReminderSchedule, Topic, User, UserSettings
from app.services.reminder_service import sync_reminder_schedules
from tests.conftest import API, TestSessionLocal

KARACHI = "Asia/Karachi"


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


async def schedule(kind: ReminderKind, email: str = "sara@example.com") -> ReminderSchedule | None:
    async with TestSessionLocal() as session:
        return await session.scalar(
            select(ReminderSchedule)
            .join(User, User.id == ReminderSchedule.user_id)
            .where(User.email == email, ReminderSchedule.kind == kind)
        )


async def set_up(client, time_zone=KARACHI, daily_at: str | None = None, token: str | None = "fcm-registration-token-sara-phone", **switches):
    """Settings (+ the daily reminder at `daily_at`) and one Android phone with a push token."""
    body = {"timeZone": time_zone}
    if daily_at is not None:
        body["reminderEnabled"] = True
        body["reminderTime"] = daily_at
    body.update(switches)
    assert (await client.patch(f"{API}/settings", json=body)).status_code == 200
    if token is not None:
        await add_device(client, token)


async def add_device(client, token: str) -> None:
    response = await client.put(f"{API}/me/devices/{uuid.uuid4()}", json={"platform": "ANDROID", "pushToken": token})
    assert response.status_code == 200, response.text


async def topic_ids(count: int) -> list[str]:
    async with TestSessionLocal() as session:
        return list(await session.scalars(select(Topic.id).order_by(Topic.sort_order, Topic.id).limit(count)))


async def complete(client, topic_id: str, at: str) -> None:
    response = await client.put(f"{API}/me/progress/topics/{topic_id}", json={"completed": True, "occurredAt": at})
    assert response.status_code == 200, response.text


async def fire(recorded_jobs, frozen_clock, at: str) -> list[str]:
    """The minute `at` comes: the cron claims what's due, then the queued jobs run."""
    frozen_clock.set(at)
    await schedule_reminders(recorded_jobs.context())
    return await recorded_jobs.run_all()


# ------------------------------------------------------------- schedules


async def test_sign_up_turns_on_the_streak_alert_and_the_weekly_summary(client):
    response = await client.post(
        f"{API}/auth/register", json={"email": "new@example.com", "name": "New", "password": "a-long-password-1"}
    )
    assert response.status_code == 201, response.text
    assert await schedule(ReminderKind.DAILY, "new@example.com") is None  # opt-in
    streak = await schedule(ReminderKind.STREAK, "new@example.com")
    digest = await schedule(ReminderKind.WEEKLY_DIGEST, "new@example.com")
    assert streak.next_fire_at == utc("2026-12-03T20:00:00Z")  # 20:00 UTC (the default zone) today
    assert digest.next_fire_at == utc("2026-12-07T08:00:00Z")  # next Monday 08:00


async def test_settings_move_the_schedule_and_the_overview_shows_it(user_client):
    await set_up(user_client, daily_at="09:00", token=None)
    response = await user_client.get(f"{API}/me/reminders")
    assert response.status_code == 200
    body = response.json()
    assert body["timeZone"] == KARACHI
    assert body["devicesWithPush"] == 0
    by_kind = {item["kind"]: item for item in body["reminders"]}
    # It's 17:00 in Karachi: 09:00 is tomorrow = 04:00 UTC.
    assert by_kind["DAILY"] == {
        "kind": "DAILY",
        "enabled": True,
        "localTime": "09:00",
        "weekday": None,
        "nextAt": "2026-12-04T04:00:00.000Z",
        "lastSentAt": None,
        "lastOutcome": None,
        "lastOutcomeAt": None,
    }
    assert by_kind["STREAK"]["nextAt"] == "2026-12-03T15:00:00.000Z"  # 20:00 Karachi, today
    assert by_kind["WEEKLY_DIGEST"]["localTime"] == "08:00"
    assert by_kind["WEEKLY_DIGEST"]["weekday"] == 1

    # A later time today moves it to today.
    await user_client.patch(f"{API}/settings", json={"reminderTime": "21:30"})
    assert (await schedule(ReminderKind.DAILY)).next_fire_at == utc("2026-12-03T16:30:00Z")

    # Off -> no row, and the overview says so.
    await user_client.patch(f"{API}/settings", json={"reminderEnabled": False, "streakReminderEnabled": False})
    assert await schedule(ReminderKind.DAILY) is None
    assert await schedule(ReminderKind.STREAK) is None
    by_kind = {item["kind"]: item for item in (await user_client.get(f"{API}/me/reminders")).json()["reminders"]}
    assert by_kind["DAILY"]["enabled"] is False and by_kind["DAILY"]["nextAt"] is None


async def test_null_is_refused_for_the_new_switches(user_client):
    response = await user_client.patch(f"{API}/settings", json={"weeklyDigestEnabled": None})
    assert response.status_code == 422


# ------------------------------------------------------------- sending


async def test_the_daily_reminder_goes_out_on_time(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")  # 13:00 UTC

    frozen_clock.set("2026-12-03T12:59:00Z")
    await schedule_reminders(recorded_jobs.context())
    assert recorded_jobs.names() == []  # not yet

    frozen_clock.set("2026-12-03T13:00:04Z")
    result = await schedule_reminders(recorded_jobs.context())
    assert result.startswith("1 due")
    assert recorded_jobs.names() == ["send_reminder"]
    row = await schedule(ReminderKind.DAILY)
    assert row.pending_due_at == utc("2026-12-03T13:00:00Z")  # on its way
    assert row.next_fire_at == utc("2026-12-04T13:00:00Z")  # already moved to tomorrow

    await recorded_jobs.run_all()
    [message] = push_sender.sent
    assert message.token == "fcm-registration-token-sara-phone"
    assert message.title == "Ready for today's topic?"
    assert message.body.startswith("Next up: ")
    assert message.data["type"] == "REMINDER" and message.data["kind"] == "DAILY"
    assert message.data["topicId"]  # the app opens it on tap
    assert message.channel_id == "reminders" and message.collapse_key == "reminder"
    row = await schedule(ReminderKind.DAILY)
    assert row.pending_due_at is None
    assert row.last_outcome == ReminderOutcome.SENT
    assert row.last_sent_at == utc("2026-12-03T13:00:04Z")

    # The next minute: nothing new is due.
    frozen_clock.set("2026-12-03T13:01:00Z")
    await schedule_reminders(recorded_jobs.context())
    assert recorded_jobs.names() == []


async def test_no_daily_reminder_after_learning_today(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    [topic] = await topic_ids(1)
    await complete(user_client, topic, "2026-12-03T10:00:00Z")
    await fire(recorded_jobs, frozen_clock, "2026-12-03T13:00:03Z")
    assert push_sender.sent == []
    assert (await schedule(ReminderKind.DAILY)).last_outcome == ReminderOutcome.SKIPPED_LEARNED_TODAY


async def test_the_streak_alert_only_when_the_streak_would_end(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client)
    # Nothing learned yet: no streak to lose.
    await fire(recorded_jobs, frozen_clock, "2026-12-03T15:00:02Z")
    assert push_sender.sent == []
    assert (await schedule(ReminderKind.STREAK)).last_outcome == ReminderOutcome.SKIPPED_NOT_AT_RISK

    # Learned on Thursday (Karachi), nothing on Friday: Friday 20:00 is the alert.
    [topic] = await topic_ids(1)
    await complete(user_client, topic, "2026-12-03T16:00:00Z")
    await fire(recorded_jobs, frozen_clock, "2026-12-04T15:00:02Z")
    [message] = push_sender.sent
    assert message.title == "Your 1-day streak ends at midnight"
    assert (await schedule(ReminderKind.STREAK)).last_outcome == ReminderOutcome.SENT


async def test_the_quiet_gap_between_daily_and_streak(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="19:00")  # an hour before the streak alert
    [topic] = await topic_ids(1)
    await complete(user_client, topic, "2026-12-02T10:00:00Z")  # yesterday: the streak is at risk today

    await fire(recorded_jobs, frozen_clock, "2026-12-03T14:00:02Z")  # 19:00 Karachi
    await fire(recorded_jobs, frozen_clock, "2026-12-03T15:00:02Z")  # 20:00 Karachi
    assert push_sender.titles() == ["Keep your 1-day streak going"]
    assert (await schedule(ReminderKind.STREAK)).last_outcome == ReminderOutcome.SKIPPED_QUIET


async def test_once_a_day_even_when_the_time_moves_later(user_client, published, recorded_jobs, frozen_clock, push_sender):
    frozen_clock.set("2026-12-03T02:00:00Z")  # 07:00 Karachi
    await set_up(user_client, daily_at="09:00", streakReminderEnabled=False)
    await fire(recorded_jobs, frozen_clock, "2026-12-03T04:00:01Z")  # 09:00: sent
    frozen_clock.set("2026-12-03T05:00:00Z")
    await user_client.patch(f"{API}/settings", json={"reminderTime": "14:00"})
    await fire(recorded_jobs, frozen_clock, "2026-12-03T09:00:01Z")  # 14:00 the same day
    assert len(push_sender.sent) == 1
    assert (await schedule(ReminderKind.DAILY)).last_outcome == ReminderOutcome.SKIPPED_ALREADY_SENT


async def test_no_device_no_push(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00", token=None)
    await fire(recorded_jobs, frozen_clock, "2026-12-03T13:00:01Z")
    assert push_sender.sent == []
    assert (await schedule(ReminderKind.DAILY)).last_outcome == ReminderOutcome.SKIPPED_NO_DEVICE


async def test_a_dead_token_is_removed_and_the_other_phone_still_gets_it(
    user_client, published, recorded_jobs, frozen_clock, push_sender
):
    await set_up(user_client, daily_at="18:00", token="fcm-registration-token-old-phone")
    await add_device(user_client, "fcm-registration-token-new-phone")
    push_sender.dead_tokens.add("fcm-registration-token-old-phone")  # that app was uninstalled

    await fire(recorded_jobs, frozen_clock, "2026-12-03T13:00:01Z")
    assert [message.token for message in push_sender.sent] == ["fcm-registration-token-new-phone"]
    async with TestSessionLocal() as session:
        tokens = set(await session.scalars(select(Device.push_token)))
    assert tokens == {None, "fcm-registration-token-new-phone"}  # the row stays, its dead token is gone
    assert (await schedule(ReminderKind.DAILY)).last_outcome == ReminderOutcome.SENT


async def test_fcm_down_is_retried_once_then_failed(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    push_sender.temporarily_down = True
    await fire(recorded_jobs, frozen_clock, "2026-12-03T13:00:01Z")
    assert push_sender.calls == 2  # the first try + one retry
    assert (await schedule(ReminderKind.DAILY)).last_outcome == ReminderOutcome.FAILED


# ------------------------------------------------------------- failures of the machinery


async def test_a_lost_job_is_queued_again(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    frozen_clock.set("2026-12-03T13:00:01Z")
    await schedule_reminders(recorded_jobs.context())
    recorded_jobs.forget()  # Redis restarted: the queued job is gone

    frozen_clock.set("2026-12-03T13:02:00Z")  # too early to call it lost
    assert (await schedule_reminders(recorded_jobs.context())).endswith("0 re-queued, 0 late")
    frozen_clock.set("2026-12-03T13:04:00Z")
    assert "1 re-queued" in await schedule_reminders(recorded_jobs.context())
    await recorded_jobs.run_all()
    assert len(push_sender.sent) == 1


async def test_a_reminder_too_late_is_dropped(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    frozen_clock.set("2026-12-03T13:00:01Z")
    await schedule_reminders(recorded_jobs.context())
    recorded_jobs.forget()

    frozen_clock.set("2026-12-03T13:31:00Z")  # the worker was down for half an hour
    assert (await schedule_reminders(recorded_jobs.context())).endswith("1 late")
    assert recorded_jobs.names() == []
    row = await schedule(ReminderKind.DAILY)
    assert row.last_outcome == ReminderOutcome.SKIPPED_LATE and row.pending_due_at is None
    assert push_sender.sent == []


async def test_after_hours_of_downtime_old_reminders_are_skipped_not_queued(
    user_client, published, recorded_jobs, frozen_clock, push_sender
):
    await set_up(user_client, daily_at="18:00", streakReminderEnabled=False)
    frozen_clock.set("2026-12-03T16:00:00Z")  # 21:00 Karachi: the worker comes back 3 hours late
    assert await schedule_reminders(recorded_jobs.context()) == "0 due, 0 re-queued, 1 late"
    assert recorded_jobs.names() == []
    row = await schedule(ReminderKind.DAILY)
    assert row.last_outcome == ReminderOutcome.SKIPPED_LATE
    assert row.next_fire_at == utc("2026-12-04T13:00:00Z")  # tomorrow, as usual


async def test_a_job_runs_at_most_once(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    frozen_clock.set("2026-12-03T13:00:01Z")
    await schedule_reminders(recorded_jobs.context())
    [(_, args, _)] = recorded_jobs.jobs
    first = await send_reminder(recorded_jobs.context(), *args)
    second = await send_reminder(recorded_jobs.context(), *args)  # a duplicate delivery of the same job
    assert first.startswith("SENT") and second == "stale"
    assert len(push_sender.sent) == 1


async def test_turning_a_reminder_off_stops_one_already_on_its_way(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    frozen_clock.set("2026-12-03T13:00:01Z")
    await schedule_reminders(recorded_jobs.context())
    await user_client.patch(f"{API}/settings", json={"reminderEnabled": False})
    assert await recorded_jobs.run_all() == ["stale"]
    assert push_sender.sent == []


async def test_a_second_scheduler_skips_the_rows_the_first_one_holds(client, recorded_jobs, frozen_clock):
    """
    SKIP LOCKED, made deterministic: a first "worker" (a session of the test)
    claims 15 of the 40 due rows and keeps its transaction OPEN; the cron must
    take the other 25 at once, neither waiting for the 15 (plain FOR UPDATE
    would wait: the timeout fails the test) nor claiming them twice (no lock
    at all would claim all 40).
    (A first version simply ran two crons with asyncio.gather. It passed even
    with the locks REMOVED: the first cron committed before the second one
    even started reading. A race test must force the overlap.)
    """
    async with TestSessionLocal() as session:
        for number in range(40):
            user = User(email=f"learner{number}@example.com", name="Learner", hashed_password="x")
            session.add(user)
            await session.flush()
            row = UserSettings(
                user_id=user.id,
                time_zone=KARACHI,
                reminder_enabled=True,
                streak_reminder_enabled=False,
                weekly_digest_enabled=False,
            )
            session.add(row)
            await session.flush()
            await sync_reminder_schedules(session, row, utc("2026-12-03T12:00:00Z"))
        await session.commit()

    frozen_clock.set("2026-12-04T04:00:01Z")  # 09:00 Karachi: 40 daily reminders due at once
    async with TestSessionLocal() as first_worker:
        held = list(await first_worker.execute(CLAIM_SQL, {"now": frozen_clock.now(), "limit": 15}))
        assert len(held) == 15
        result = await asyncio.wait_for(schedule_reminders(recorded_jobs.context()), timeout=5)
        await first_worker.rollback()
    assert result.startswith("25 due")
    held_ids = set()
    for row in held:
        held_ids.add(str(row.user_id))
    for _, args, _ in recorded_jobs.jobs:
        assert args[0] not in held_ids


async def test_dst_end_to_end_in_berlin(user_client, recorded_jobs, frozen_clock):
    await set_up(user_client, time_zone="Europe/Berlin", daily_at="09:00", token=None)
    frozen_clock.set("2027-03-27T08:00:01Z")  # Saturday 09:00 CET
    # (the schedule was set in December; move it to this week first)
    await user_client.patch(f"{API}/settings", json={"reminderTime": "09:00"})
    frozen_clock.set("2027-03-27T08:00:02Z")
    await schedule_reminders(recorded_jobs.context())
    # Sunday is the 23-hour day: 09:00 CEST is 07:00 UTC.
    assert (await schedule(ReminderKind.DAILY)).next_fire_at == utc("2027-03-28T07:00:00Z")


async def test_the_weekly_summary(user_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client)
    first, second = await topic_ids(2)
    await complete(user_client, first, "2026-12-01T10:00:00Z")  # Tuesday
    await complete(user_client, second, "2026-12-02T10:00:00Z")  # Wednesday
    await fire(recorded_jobs, frozen_clock, "2026-12-07T03:00:02Z")  # Monday 08:00 Karachi
    digests = []
    for message in push_sender.sent:
        if message.data["kind"] == "WEEKLY_DIGEST":
            digests.append(message)
    [digest] = digests
    assert digest.title == "Your week in DevJourney"
    assert digest.body.startswith("Last week: 2 topics · ")
    assert "2 learning days" in digest.body
    assert digest.channel_id == "digest"


# ------------------------------------------------------------- the test button, devices


async def test_the_test_notification(user_client, push_sender, frozen_clock):
    response = await user_client.post(f"{API}/me/reminders/test")
    assert response.status_code == 422
    assert response.json()["code"] == "NO_PUSH_DEVICE"

    await add_device(user_client, "fcm-registration-token-sara-phone")
    response = await user_client.post(f"{API}/me/reminders/test")
    assert response.status_code == 200
    assert response.json() == {"devices": 1, "sent": 1, "failed": 0, "removedTokens": 0}
    assert push_sender.titles()[-1] == "Notifications work"

    await user_client.post(f"{API}/me/reminders/test")
    response = await user_client.post(f"{API}/me/reminders/test")  # the 4th this minute (the 1st counted too)
    assert response.status_code == 429


async def test_stale_devices_are_forgotten(user_client, recorded_jobs, frozen_clock):
    frozen_clock.set("2026-10-01T12:00:00Z")
    await add_device(user_client, "fcm-registration-token-drawer-tablet")
    frozen_clock.set("2026-12-03T12:00:00Z")
    await add_device(user_client, "fcm-registration-token-sara-phone")
    assert await prune_stale_devices(recorded_jobs.context()) == "1 stale device(s) removed"
    async with TestSessionLocal() as session:
        assert list(await session.scalars(select(Device.push_token))) == ["fcm-registration-token-sara-phone"]


async def test_another_learners_reminders_are_not_mine(user_client, other_client, published, recorded_jobs, frozen_clock, push_sender):
    await set_up(user_client, daily_at="18:00")
    await set_up(other_client, daily_at="18:00", token="fcm-registration-token-omar-phone")
    await fire(recorded_jobs, frozen_clock, "2026-12-03T13:00:01Z")
    tokens = sorted(message.token for message in push_sender.sent)
    assert tokens == ["fcm-registration-token-omar-phone", "fcm-registration-token-sara-phone"]
