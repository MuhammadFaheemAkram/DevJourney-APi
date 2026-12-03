"""
GET /me/reminders and POST /me/reminders/test (Phase 7).

The app's Settings screen shows, under each switch, WHEN the next reminder
comes and what happened to the last one:

    Daily reminder    09:00   next: tomorrow 09:00   last: skipped (you'd already learned)
    Streak alert      20:00   next: today 20:00
    Weekly summary    Mon 08:00

and warns when no device can receive pushes ("Notifications are off on
all your devices").
"""

from pydantic import Field

from app.models import ReminderKind, ReminderOutcome
from app.schemas.common import CamelModel, UtcDateTime
from app.schemas.settings import ClockTime


class ReminderResponse(CamelModel):
    kind: ReminderKind
    enabled: bool
    local_time: ClockTime = Field(description="When it fires on the learner's own clock (HH:MM).")
    weekday: int | None = Field(description="1 = Monday (ISO) for the weekly summary; null = every day.")
    next_at: UtcDateTime | None = Field(description="The next moment it's due (null when off).")
    last_sent_at: UtcDateTime | None
    last_outcome: ReminderOutcome | None = Field(description="What happened the last time it was due: SENT, or why not.")
    last_outcome_at: UtcDateTime | None


class RemindersResponse(CamelModel):
    time_zone: str
    devices_with_push: int = Field(description="0 = no device can receive reminders (notifications off, or not registered).")
    reminders: list[ReminderResponse]


class TestPushResponse(CamelModel):
    devices: int
    sent: int
    failed: int
    removed_tokens: int = Field(description="Dead tokens found and removed (an uninstalled app).")
