"""
Reminders (Phase 7, under /api/v1, login required):

    GET  /me/reminders        when each reminder fires next, and what happened last time
    POST /me/reminders/test   send a test notification to all my devices, now

The switches and the daily time live in the settings (PATCH /settings:
reminderEnabled, reminderTime, streakReminderEnabled, weeklyDigestEnabled,
timeZone); the server moves the schedule whenever they change.
"""

from fastapi import APIRouter

from app.api.deps import ReminderServiceDep
from app.api.openapi_errors import errors
from app.schemas.reminders import RemindersResponse, TestPushResponse

router = APIRouter(prefix="/me/reminders", tags=["Reminders"])


@router.get("", response_model=RemindersResponse)
async def read_reminders(service: ReminderServiceDep):
    """
    The three reminders with their next moment (UTC) and last outcome.
    `devicesWithPush: 0` means none of your devices can receive them:
    show a hint to allow notifications.
    """
    return await service.overview()


@router.post("/test", response_model=TestPushResponse, responses=errors(429))
async def send_test_push(service: ReminderServiceDep):
    """
    Sends "Notifications work" to every device of yours with a push token,
    right away. **422 NO_PUSH_DEVICE** when there is none; **429** after a
    few tries a minute.
    """
    return await service.test_push()
