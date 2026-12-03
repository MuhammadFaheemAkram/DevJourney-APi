"""
The `data_exports` table (Phase 7): "download my data" requests.

    POST /me/exports  -> a PENDING row + a job
    the job           -> RUNNING, builds var/exports/<id>.zip, then READY (or FAILED)
    GET  /me/exports/{id}  -> when READY: a download link that works for 15 minutes
    an hourly cleanup -> the file is deleted after a day: EXPIRED

THE ROW IS THE TRUTH, THE QUEUE IS A HINT (as in Momentum and ConnectHub):
if Redis loses the job, the row still says PENDING, and the sweeper starts
it again. The file name is the row's id, never anything the user typed.

AT MOST ONE EXPORT IN FLIGHT PER LEARNER: a partial UNIQUE index on
user_id WHERE status is PENDING or RUNNING. Two taps on "Export" at the same
moment can't start two jobs: the second INSERT hits the index, and the
service answers with the export that's already running.
"""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Enum, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base
from app.models.enums import ExportStatus


class DataExport(Base):
    __tablename__ = "data_exports"
    __table_args__ = (
        Index(
            "uq_data_exports_one_in_flight",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('PENDING', 'RUNNING')"),
        ),
        # "my exports, newest first" and the daily limit (count of the last 24 hours)
        Index("ix_data_exports_user_created", "user_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    status: Mapped[ExportStatus] = mapped_column(
        Enum(ExportStatus, name="export_status"), default=ExportStatus.PENDING, server_default="PENDING"
    )
    # How many times a worker started it (a crashed run is retried a few times).
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # READY until then; the cleanup deletes the file after it.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    # What's inside, for the app's "Your export is ready (12 notes, 48 topics)".
    notes_count: Mapped[int | None] = mapped_column(Integer)
    # A short, user-safe reason when FAILED (the details are in the worker log).
    error: Mapped[str | None] = mapped_column(String(200))
