"""
The `users` table: one row per learner account.

    email     private: only the owner sees it (GET /me)
    name      "Sara Ahmed", shown in the app's header
    hashed_password   NEVER the password itself, only its Argon2 hash

Both apps had no accounts at all: every bit of progress lived on the phone,
with no owner. With a server, each learner's progress, notes and goals
belong to a user (Phase 2), so they follow the person to a new phone and
across Android and iOS.

Phase 4 adds a role (learner / editor / admin) for the content tools.
"""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, Enum, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from app.models.enums import UserRole

if TYPE_CHECKING:
    from app.models.user_settings import UserSettings


class User(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "users"

    # Stored lower-case (the schema normalizes it), so UNIQUE is enough to stop
    # "Ali@x.com" and "ali@x.com" from both registering. 320 = max email length.
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(50))
    hashed_password: Mapped[str] = mapped_column(String(255))

    # Phase 4: LEARNER / EDITOR / ADMIN (app/models/enums.py). Everyone signs
    # up as a LEARNER; only an admin (or the scripts/set_role.py command for
    # the very first admin) can promote someone.
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role"), default=UserRole.LEARNER, server_default=UserRole.LEARNER.value
    )

    # A disabled account can't use the API (403), but its data is kept.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Phase 7: the learner asked to delete the account (POST /me/deletion).
    # From that moment it behaves as if it were already gone (logins fail,
    # tokens stop working, no pushes); a background job removes the data
    # (app/jobs/account_jobs.py) and finally this row.
    deletion_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # One-to-one. lazy="raise": async code must load it on purpose
    # (selectinload / a separate query), never by accident.
    settings: Mapped["UserSettings"] = relationship(back_populates="user", lazy="raise")

    @property
    def is_active(self) -> bool:
        return self.disabled_at is None and self.deletion_requested_at is None

    @property
    def is_being_deleted(self) -> bool:
        return self.deletion_requested_at is not None

    def __repr__(self) -> str:
        return f"<User {self.email}>"
