"""
"DOWNLOAD MY DATA" (Phase 7): the request side. The ZIP is built by a job
(app/jobs/export_jobs.py).

    ExportService.create()   POST /me/exports       202, PENDING (or the export already in flight)
    ExportService.get(id)    GET  /me/exports/{id}  status; READY -> a fresh download link
    ExportService.list()     GET  /me/exports       the last few
    open_download(...)       GET  /exports/{id}/download?expires=..&signature=..

A LINK THAT WORKS WITHOUT A LOGIN, FOR 15 MINUTES (a "signed URL")
The phone hands the download to the system (Android DownloadManager, the
iOS share sheet, a browser): those can't add our Authorization header. So
the link itself carries the permission:

    /api/v1/exports/<id>/download?expires=1764766800&signature=9f2c...

    signature = HMAC-SHA256(server key, "<id>.<expires>")

Only the server knows the key, so nobody can make a valid signature for
another export, or move `expires` later: changing ANY character breaks
the signature. It's the same idea as an S3 presigned URL (ConnectHub
Phase 6), and moving the files to S3 would swap this for exactly that.

The key is DERIVED from JWT_SECRET_KEY with a label (HMAC(secret, "export
download links v1")): one secret to manage, yet a download signature can
never be replayed as anything else. Rotating JWT_SECRET_KEY invalidates
open links too (fine: they live 15 minutes).

Why short? A link can leak (a screenshot, a proxy log, a shared chat). The
damage window is 15 minutes, and asking for a new one is free.
"""

import hashlib
import hmac
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.config import settings
from app.core.exceptions import ForbiddenError, GoneError, NotFoundError, RateLimitedError
from app.core import queue
from app.models import DataExport, ExportStatus, User
from app.schemas.exports import ExportResponse

IN_FLIGHT = (ExportStatus.PENDING, ExportStatus.RUNNING)
LIST_LIMIT = 10


def export_path(export_id: uuid.UUID) -> Path:
    """The file is named after the row's id, never after anything a user typed."""
    return settings.export_dir / f"{export_id}.zip"


def build_job_id(export: DataExport) -> str:
    # The attempt number in the id: a retry after a crash is a NEW job for arq
    # (the crashed one's id may still be remembered for an hour).
    return f"export:{export.id}:{export.attempts}"


# ------------------------------------------------------------- signed links


def _signing_key() -> bytes:
    return hmac.new(settings.jwt_secret_key.encode(), b"devjourney export download links v1", hashlib.sha256).digest()


def sign(export_id: uuid.UUID, expires: int) -> str:
    return hmac.new(_signing_key(), f"{export_id}.{expires}".encode(), hashlib.sha256).hexdigest()


def download_link(export_id: uuid.UUID, now: datetime) -> tuple[str, datetime]:
    """(the path with its signature, when it stops working)."""
    expires_at = now + timedelta(minutes=settings.export_link_minutes)
    expires = int(expires_at.timestamp())
    path = f"{settings.api_v1_prefix}/exports/{export_id}/download?expires={expires}&signature={sign(export_id, expires)}"
    return path, expires_at


def to_response(export: DataExport, base_url: str, now: datetime) -> ExportResponse:
    url = None
    url_expires_at = None
    if export.status == ExportStatus.READY:
        path, url_expires_at = download_link(export.id, now)
        # A link can't outlive the file it points to.
        if export.expires_at is not None and url_expires_at > export.expires_at:
            url_expires_at = export.expires_at
        url = base_url.rstrip("/") + path
    return ExportResponse(
        id=export.id,
        status=export.status,
        created_at=export.created_at,
        finished_at=export.finished_at,
        expires_at=export.expires_at,
        size_bytes=export.size_bytes,
        notes_count=export.notes_count,
        download_url=url,
        download_url_expires_at=url_expires_at,
        error=export.error,
    )


async def open_download(db: AsyncSession, export_id: uuid.UUID, expires: int, signature: str) -> tuple[Path, DataExport]:
    """
    Check a download link; returns the file to send.
    403: the signature is wrong (tampered, or made up). 410: the link or the file is too old.
    """
    # compare_digest takes the same time however many characters match: a
    # plain == would let an attacker find the signature byte by byte by timing.
    # Bytes, not str: compare_digest refuses str with non-ASCII characters
    # (a TypeError, i.e. a 500, for a made-up signature; found by fuzzing).
    if not hmac.compare_digest(sign(export_id, expires).encode(), signature.encode()):
        raise ForbiddenError("This download link isn't valid.")
    now = clock.utc_now()
    if now.timestamp() > expires:
        raise GoneError("This download link has expired. Open the export in the app to get a new one.")
    export = await db.get(DataExport, export_id)
    path = export_path(export_id)
    if export is None or export.status != ExportStatus.READY or not path.exists():
        raise GoneError("This export has been deleted. Start a new one in the app.")
    owner = await db.get(User, export.user_id)
    if owner is None or owner.is_being_deleted:
        raise GoneError("This export has been deleted. Start a new one in the app.")
    return path, export


class ExportService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id = user.id

    async def create(self) -> DataExport:
        """
        One export in flight per learner: asking again while one runs returns
        that one (a double tap, or the app retrying a lost response). At most
        EXPORTS_PER_DAY in a rolling 24 hours: each one reads all your data.
        """
        running = await self._in_flight()
        if running is not None:
            return running

        now = clock.utc_now()
        since = now - timedelta(hours=24)
        recent = list(
            await self.db.scalars(
                select(DataExport.created_at)
                .where(DataExport.user_id == self.user_id, DataExport.created_at > since)
                .order_by(DataExport.created_at)
            )
        )
        if len(recent) >= settings.exports_per_day:
            # Free again when the oldest of them is 24 hours old.
            retry_after = int((recent[0] + timedelta(hours=24) - now).total_seconds()) + 1
            raise RateLimitedError(
                f"You can export your data {settings.exports_per_day} times a day. Please try again later.",
                retry_after,
            )

        export = DataExport(user_id=self.user_id, status=ExportStatus.PENDING, created_at=now, attempts=0)
        self.db.add(export)
        try:
            await self.db.commit()
        except IntegrityError:
            # Two requests at the same moment: both found nothing in flight, the
            # partial unique index let only one INSERT in. Answer with that one.
            await self.db.rollback()
            running = await self._in_flight()
            if running is None:
                raise
            return running

        await queue.enqueue("build_export", str(export.id), job_id=build_job_id(export))
        return export

    async def get(self, export_id: uuid.UUID) -> DataExport:
        export = await self.db.get(DataExport, export_id)
        if export is None or export.user_id != self.user_id:
            raise NotFoundError("Export not found.")
        return export

    async def list(self) -> list[DataExport]:
        statement = (
            select(DataExport)
            .where(DataExport.user_id == self.user_id)
            .order_by(DataExport.created_at.desc())
            .limit(LIST_LIMIT)
        )
        return list(await self.db.scalars(statement))

    async def _in_flight(self) -> DataExport | None:
        statement = select(DataExport).where(DataExport.user_id == self.user_id, DataExport.status.in_(IN_FLIGHT))
        return await self.db.scalar(statement)
