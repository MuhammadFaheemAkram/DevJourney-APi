"""
GET / PATCH /settings (under /api/v1): the learner's account settings
(time zone, daily reminder, selected roadmap). The theme is NOT here: it's
per device and stays on the phone (app/models/user_settings.py).
"""

from fastapi import APIRouter

from app.api.deps import SettingsServiceDep
from app.schemas import SettingsResponse, SettingsUpdate

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("", response_model=SettingsResponse)
async def read_settings(service: SettingsServiceDep):
    return await service.get()


@router.patch("", response_model=SettingsResponse)
async def update_settings(body: SettingsUpdate, service: SettingsServiceDep):
    """
    Send only what changed, e.g. `{"timeZone": "Asia/Karachi"}`,
    `{"reminderEnabled": true, "reminderTime": "20:30"}` or `{"selectedRoadmapId": null}`.

    **422** unknown time zone, a time that isn't HH:MM, null for a field that
    always has a value, or `BUSINESS_RULE` for an unknown roadmap.
    """
    return await service.update(body)
