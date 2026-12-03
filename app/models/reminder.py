"""
The `reminder_schedules` table (Phase 7): WHEN each learner's next reminder is due.

    user_id, kind       one row per ENABLED reminder (DAILY, STREAK, WEEKLY_DIGEST);
                        turning a reminder off deletes its row
    next_fire_at        the next moment it is due, in UTC
    pending_due_at      set while a reminder is "on its way" (claimed by the
                        scheduler, its job not finished yet); NULL otherwise
    last_sent_at        the last time a push really went out
    last_outcome(_at)   what happened the last time it was due (SENT, or why not)

WHY STORE next_fire_at AT ALL? ("just check everyone's settings every minute")
"Whose reminder is due now?" over a million learners would mean converting
every learner's wall-clock time to UTC every minute. With the answer stored
as a UTC instant, it's ONE index range scan:

    WHERE next_fire_at <= now()      (ix_reminder_schedules_next_fire_at)

that reads only the rows that are due. Each time a reminder fires, its
next moment is computed again FROM THE WALL CLOCK ("09:00 in Europe/Berlin
on the next day"), never as "+24 hours": that's what keeps it at 09:00
across daylight-saving changes (app/domain/reminders.py).

A ROW ONLY WHILE ENABLED: most learners never turn the daily reminder on,
so they have no DAILY row at all, and the index stays small.

Android analogy: the server-side version of AlarmManager: "wake me at this
instant", recomputed after each alarm.
"""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import ReminderKind, ReminderOutcome


class ReminderSchedule(Base):
    __tablename__ = "reminder_schedules"
    __table_args__ = (
        Index("ix_reminder_schedules_next_fire_at", "next_fire_at"),
        # The rescue step (every minute) looks for reminders stuck "on their
        # way". Almost none are, so a PARTIAL index holds only those few rows:
        # the check costs nothing whatever the table's size.
        Index(
            "ix_reminder_schedules_pending",
            "pending_due_at",
            postgresql_where=text("pending_due_at IS NOT NULL"),
        ),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[ReminderKind] = mapped_column(Enum(ReminderKind, name="reminder_kind"), primary_key=True)

    next_fire_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    pending_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_outcome: Mapped[ReminderOutcome | None] = mapped_column(Enum(ReminderOutcome, name="reminder_outcome"))
    last_outcome_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
