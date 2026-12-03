"""
The learner's own account and settings:

    MeService        GET /me, PATCH /me (display name), POST /me/deletion (Phase 7)
    SettingsService  GET /settings, PATCH /settings
"""

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.config import settings
from app.core.exceptions import BusinessRuleError, ConflictError
from app.core import queue
from app.core.rate_limit import Limit, RateLimiter
from app.core.security import verify_password
from app.models import Device, RefreshToken, ReminderSchedule, Roadmap, User, UserRole, UserSettings
from app.schemas import MeUpdate, SettingsUpdate
from app.services.reminder_service import sync_reminder_schedules


def deletion_job_id(user_id) -> str:
    return f"delete-account:{user_id}"

SCHEDULE_FIELDS = {
    "time_zone",
    "reminder_enabled",
    "reminder_time",
    "streak_reminder_enabled",
    "weekly_digest_enabled",
}


class WrongPasswordError(BusinessRuleError):
    code = "WRONG_PASSWORD"


class StaffAccountError(ConflictError):
    code = "STAFF_ACCOUNT"


def deletion_limit() -> Limit:
    # The password is checked here too: limit guesses like a login does.
    return Limit("deletion:user", settings.login_limit_per_email_per_minute)


class MeService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def update(self, data: MeUpdate) -> User:
        self.user.name = data.name
        await self.db.commit()
        return self.user

    async def request_deletion(self, password: str) -> None:
        """
        POST /me/deletion (Phase 7). The account is gone FOR ITS OWNER the
        moment this commits:
          - every session ends (refresh tokens revoked; an access token that
            is still valid gets 401 on its next request: get_current_user);
          - every device row goes: no reminder can reach a phone any more;
          - the reminder schedules go;
        then the data is removed by a job (app/jobs/account_jobs.py).

        WHY THE PASSWORD AGAIN? The app is logged in for 30 days. Someone
        holding an unlocked phone shouldn't be able to erase a year of
        learning with one tap. (A wrong password is 422, not 401: a 401
        would make the app think the SESSION ended and log out.)

        STAFF CAN'T (409): editors and admins are named in the content history
        (who approved which release). An admin first makes them a learner;
        their history stays, with the name removed.
        """
        await RateLimiter(self.db).hit(deletion_limit(), str(self.user.id))
        if not await verify_password(password, self.user.hashed_password):
            raise WrongPasswordError("That password isn't right.")
        if self.user.role != UserRole.LEARNER:
            raise StaffAccountError("Staff accounts are deleted by an admin: ask one to change your role first.")

        now = clock.utc_now()
        self.user.deletion_requested_at = now
        await self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == self.user.id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=now)
        )
        await self.db.execute(delete(Device).where(Device.user_id == self.user.id))
        await self.db.execute(delete(ReminderSchedule).where(ReminderSchedule.user_id == self.user.id))
        await self.db.commit()
        await queue.enqueue("delete_account", str(self.user.id), job_id=deletion_job_id(self.user.id))


class SettingsService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def get(self) -> UserSettings:
        # The row is created with the account (AuthService.register), so it exists.
        return await self.db.get_one(UserSettings, self.user.id)

    async def update(self, data: SettingsUpdate) -> UserSettings:
        """
        Only the fields that were SENT change (model_fields_set). That's how
        {"selectedRoadmapId": null} ("clear it") differs from {} ("keep it").
        """
        row = await self.get()
        sent = data.model_fields_set

        if "time_zone" in sent:
            row.time_zone = data.time_zone
        if "reminder_enabled" in sent:
            row.reminder_enabled = data.reminder_enabled
        if "reminder_time" in sent:
            row.reminder_time = data.parsed_reminder_time()
        if "selected_roadmap_id" in sent:
            roadmap_id = data.selected_roadmap_id
            # The foreign key would refuse an unknown roadmap too, but as a
            # generic 409; checking first gives the app a clear 422.
            if roadmap_id is not None and await self.db.get(Roadmap, roadmap_id) is None:
                raise BusinessRuleError("Unknown roadmap.")
            row.selected_roadmap_id = roadmap_id
        if "streak_reminder_enabled" in sent:
            row.streak_reminder_enabled = data.streak_reminder_enabled
        if "weekly_digest_enabled" in sent:
            row.weekly_digest_enabled = data.weekly_digest_enabled

        # Phase 7: anything that decides WHEN a reminder fires moves its
        # schedule, in the same transaction (app/services/reminder_service.py).
        if sent & SCHEDULE_FIELDS:
            await self.db.flush()
            await sync_reminder_schedules(self.db, row, clock.utc_now())

        await self.db.commit()
        return row
