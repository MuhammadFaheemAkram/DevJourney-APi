"""
GET / PATCH /settings: the learner's ACCOUNT settings
(what they are and why the theme isn't one: app/models/user_settings.py).
"""

from datetime import time
from typing import Annotated

from pydantic import ConfigDict, Field, PlainSerializer, StringConstraints, field_validator

from app.schemas.common import CamelModel, TimeZoneName


def _as_hh_mm(value: time) -> str:
    return value.strftime("%H:%M")


# "09:00": a wall-clock time on the learner's own clock (no date, no zone, no Z).
# Minutes only: a reminder at 09:00:37 means nothing to a person.
ClockTime = Annotated[time, PlainSerializer(_as_hh_mm, return_type=str)]

HH_MM = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]


class SettingsResponse(CamelModel):
    time_zone: str
    reminder_enabled: bool
    reminder_time: ClockTime = Field(examples=["09:00"])
    selected_roadmap_id: str | None
    # Phase 7 (GET /me/reminders shows when each one fires next).
    streak_reminder_enabled: bool
    weekly_digest_enabled: bool


class SettingsUpdate(CamelModel):
    """
    Send only what changed, e.g. {"reminderEnabled": true, "reminderTime": "20:30"}.

    NULL MEANS DIFFERENT THINGS PER FIELD
      - timeZone, reminderEnabled, reminderTime, streakReminderEnabled and
        weeklyDigestEnabled always have a value: null is refused (422), so a
        bug in an app can't erase them;
      - selectedRoadmapId CAN be null: {"selectedRoadmapId": null} = "no
        roadmap selected". To tell "sent as null" from "not sent", the
        service looks at which fields were SENT (model_fields_set).
    """

    model_config = ConfigDict(extra="forbid")

    # OPTIONAL BUT NEVER NULL (Phase 8): the type has no "| None", so the
    # schema says "boolean" (not "boolean or null"), and the default None
    # only means "not sent". Before, /openapi.json promised null was fine,
    # and Schemathesis showed the API refusing it.
    time_zone: TimeZoneName = Field(default=None, examples=["Asia/Karachi"])
    reminder_enabled: bool = Field(default=None)
    reminder_time: HH_MM = Field(default=None, examples=["20:30"])
    selected_roadmap_id: str | None = Field(default=None, max_length=60, examples=["android"])
    streak_reminder_enabled: bool = Field(default=None)
    weekly_digest_enabled: bool = Field(default=None)

    @field_validator(
        "time_zone", "reminder_enabled", "reminder_time", "streak_reminder_enabled", "weekly_digest_enabled", mode="before"
    )
    @classmethod
    def not_null_when_sent(cls, value):
        # Runs only for fields that were sent. Sent as null -> refuse, with
        # a clearer message than "Input should be a valid boolean".
        if value is None:
            raise ValueError("can't be null; leave the field out to keep its value")
        return value

    def parsed_reminder_time(self) -> time | None:
        if self.reminder_time is None:
            return None
        hours, minutes = self.reminder_time.split(":")
        return time(int(hours), int(minutes))
