"""
REMINDERS, THE REQUEST SIDE (Phase 7).

    sync_reminder_schedules(db, settings_row, now)   keeps reminder_schedules in step with the settings
    ReminderService.overview()                       GET  /me/reminders
    ReminderService.test_push()                      POST /me/reminders/test

THE SCHEDULE FOLLOWS THE SETTINGS
Whenever something that decides "when" changes (time zone, the daily time,
any of the three switches), the rows are rewritten in the SAME transaction
as the settings: a switch turned off deletes its row; a switch turned on,
or a new time or zone, sets next_fire_at from the wall clock again
(app/domain/reminders.py). Called by registration, PATCH /settings and the
demo seed. Nothing else ever moves next_fire_at, except the scheduler when
a reminder fires (app/jobs/reminder_jobs.py).

The sending itself happens in the worker (app/jobs/reminder_jobs.py).
"""

from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import BusinessRuleError
from app.core.push import get_sender
from app.core.rate_limit import Limit, RateLimiter
from app.domain.reminders import DIGEST_WEEKDAY, local_time_for, next_fire_at
from app.models import Device, ReminderKind, ReminderSchedule, User, UserSettings
from app.schemas.reminders import ReminderResponse, RemindersResponse, TestPushResponse
from app.services.push_delivery import deliver


class NoPushDeviceError(BusinessRuleError):
    code = "NO_PUSH_DEVICE"


def enabled_kinds(row: UserSettings) -> dict[ReminderKind, bool]:
    return {
        ReminderKind.DAILY: row.reminder_enabled,
        ReminderKind.STREAK: row.streak_reminder_enabled,
        ReminderKind.WEEKLY_DIGEST: row.weekly_digest_enabled,
    }


async def sync_reminder_schedules(db: AsyncSession, row: UserSettings, now: datetime) -> None:
    """Rewrite this learner's schedule rows from their settings (no commit)."""
    for kind, enabled in enabled_kinds(row).items():
        if not enabled:
            await db.execute(
                delete(ReminderSchedule).where(ReminderSchedule.user_id == row.user_id, ReminderSchedule.kind == kind)
            )
            continue
        due = next_fire_at(kind, row.time_zone, row.reminder_time, after=now)
        # Create or move. last_* stays (history); pending_due_at stays too: a
        # reminder already on its way finishes (its job checks its own due time).
        statement = (
            insert(ReminderSchedule)
            .values(user_id=row.user_id, kind=kind, next_fire_at=due)
            .on_conflict_do_update(index_elements=["user_id", "kind"], set_={"next_fire_at": due})
        )
        await db.execute(statement)


def test_push_limit() -> Limit:
    return Limit("test-push:user", settings.test_push_limit_per_user_per_minute)


class ReminderService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id = user.id

    async def overview(self) -> RemindersResponse:
        row = await self.db.get_one(UserSettings, self.user_id)
        schedules = {}
        for schedule in await self.db.scalars(
            select(ReminderSchedule).where(ReminderSchedule.user_id == self.user_id)
        ):
            schedules[schedule.kind] = schedule
        devices = await self.db.scalar(
            select(func.count()).where(Device.user_id == self.user_id, Device.push_token.is_not(None))
        )

        reminders = []
        for kind, enabled in enabled_kinds(row).items():
            schedule = schedules.get(kind)
            weekday = None
            if kind == ReminderKind.WEEKLY_DIGEST:
                weekday = DIGEST_WEEKDAY + 1  # ISO: Monday = 1
            reminders.append(
                ReminderResponse(
                    kind=kind,
                    enabled=enabled,
                    local_time=local_time_for(kind, row.reminder_time),
                    weekday=weekday,
                    next_at=schedule.next_fire_at if (enabled and schedule) else None,
                    last_sent_at=schedule.last_sent_at if schedule else None,
                    last_outcome=schedule.last_outcome if schedule else None,
                    last_outcome_at=schedule.last_outcome_at if schedule else None,
                )
            )
        return RemindersResponse(time_zone=row.time_zone, devices_with_push=devices, reminders=reminders)

    async def test_push(self) -> TestPushResponse:
        """
        "Send me a test notification": the quickest way for a learner (and
        for us, during development) to see that push works on THIS phone.
        Sent right away, inside the request: one FCM call takes ~100-300 ms.
        """
        await RateLimiter(self.db).hit(test_push_limit(), str(self.user_id))
        delivery = await deliver(
            self.db,
            get_sender(),
            self.user_id,
            title="Notifications work",
            body="Your DevJourney reminders will look like this.",
            data={"type": "TEST"},
            collapse_key="test",
        )
        if delivery.devices == 0:
            raise NoPushDeviceError(
                "No device can receive notifications: allow them in the app, then try again."
            )
        return TestPushResponse(
            devices=delivery.devices,
            sent=delivery.sent,
            failed=delivery.failed,
            removed_tokens=delivery.removed_tokens,
        )
