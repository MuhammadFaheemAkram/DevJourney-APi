"""
The `user_settings` table: ONE row per user, created with the account.

    time_zone           IANA name ("Asia/Karachi"). The server needs it to
                        answer "did you learn TODAY?": streaks (Phase 3),
                        daily/weekly goal periods (Phase 3) and reminder
                        times (Phase 7) all depend on the learner's calendar,
                        not on UTC. The apps send the phone's zone after login
                        and whenever it changes (travel).
    reminder_enabled    the daily learning reminder on/off (both apps have it)
    reminder_time       WHEN, as a WALL-CLOCK time in the learner's zone
                        ("09:00"), not an instant: "9 in the morning" must stay
                        9 in the morning after a DST change or a flight.
    selected_roadmap_id the roadmap the learner is following (Android already
                        had this setting; the apps preselect the platform
                        roadmap: Android -> "android", iOS -> "ios")

WHAT IS NOT HERE (and why)
  - theme (system/light/dark) and dynamic color: a choice per DEVICE (dark
    phone, light tablet), so they stay in DataStore / UserDefaults, as in
    ConnectHub, Momentum and Evently;
  - "first launch done": that's about this installation's onboarding screen,
    also a device fact.
Rule of thumb: if it should follow you to a NEW phone, it's an account
setting (server); if it describes THIS phone, it's a device setting.

The primary key IS the user id: one row per user, enforced for free.
"""

import uuid
from datetime import time
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, ForeignKey, String, Time
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin

if TYPE_CHECKING:
    from app.models.user import User

DEFAULT_TIME_ZONE = "UTC"
DEFAULT_REMINDER_TIME = time(9, 0)  # both apps default to 09:00


class UserSettings(TimestampMixin, Base):
    __tablename__ = "user_settings"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)

    time_zone: Mapped[str] = mapped_column(String(64), default=DEFAULT_TIME_ZONE, server_default=DEFAULT_TIME_ZONE)

    reminder_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # TIME WITHOUT TIME ZONE on purpose: a time of day on the learner's own clock.
    reminder_time: Mapped[time] = mapped_column(Time(), default=DEFAULT_REMINDER_TIME, server_default="09:00")

    # ON DELETE SET NULL: if a roadmap is ever removed from the catalog, the
    # setting just goes back to "none" instead of blocking the removal.
    selected_roadmap_id: Mapped[str | None] = mapped_column(ForeignKey("roadmaps.id", ondelete="SET NULL"))

    user: Mapped["User"] = relationship(back_populates="settings", lazy="raise")
