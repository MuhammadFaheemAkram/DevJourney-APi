"""
The learner's own account and settings:

    MeService        GET /me, PATCH /me (display name)
    SettingsService  GET /settings, PATCH /settings
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import BusinessRuleError
from app.models import Roadmap, User, UserSettings
from app.schemas import MeUpdate, SettingsUpdate


class MeService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user = user

    async def update(self, data: MeUpdate) -> User:
        self.user.name = data.name
        await self.db.commit()
        return self.user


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

        await self.db.commit()
        return row
