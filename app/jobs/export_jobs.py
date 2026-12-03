"""
"DOWNLOAD MY DATA", THE WORKER SIDE (Phase 7).

    build_export(export_id)   queued by POST /me/exports (and by the sweeper)
    sweep_exports()           cron, every 2 minutes: lost jobs are queued again,
                              crashed ones retried (3 attempts), then FAILED
    cleanup_exports()         cron, hourly: files older than a day are deleted (EXPIRED)

WHAT'S IN THE ZIP (devjourney-export-2026-12-03.zip)
    README.txt              what each file is
    account.json            profile and settings
    progress.json           completed topics
    history.json            every learning event (what you did, when): streaks come from it
    challenges.json         challenge attempts and your solution notes
    bookmarks.json          bookmarked topics and resources
    goals.json              your goals
    reviews.json            spaced review state
    notes/<date>-<title>-<id>.md   one Markdown file per note, with its details
                                   in a YAML header: opens in Obsidian, Notion, any editor

JSON for machines (moving to another app), Markdown for people: notes
are what a learner WROTE, so they should open as text, not as JSON strings.

NEVER A HALF FILE
The ZIP is written to "<id>.zip.part" and renamed to "<id>.zip" only when
complete. A rename within one directory is ATOMIC: a download sees either
no file or the whole file. A crash leaves only a .part (cleaned up later).

NOTES ARE READ IN PAGES (keyset, 500 at a time) and written to the ZIP as
they come, so a learner with 20,000 notes doesn't need them all in memory.
Writing and compressing is CPU work: it runs in a thread (asyncio.to_thread),
so the worker's other jobs keep running meanwhile.
"""

import asyncio
import json
import logging
import os
import re
import unicodedata
import uuid
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

import yaml
from sqlalchemy import select, text, update

from app.core import clock
from app.core.config import settings
from app.models import DataExport, ExportStatus, Note, User, UserSettings
from app.services.export_service import build_job_id, export_path

logger = logging.getLogger(__name__)

NOTES_PAGE = 500
MAX_ATTEMPTS = 3
LOST_AFTER = timedelta(minutes=2)  # PENDING this long: the job was lost, queue it again
CRASHED_AFTER = timedelta(minutes=15)  # RUNNING this long: the worker died mid-way
FORGET_AFTER = timedelta(days=30)  # finished rows are kept this long (the app's list)
FAILED_MESSAGE = "Something went wrong while building your export. Please try again."

README = """DevJourney data export
======================

Created: {created} (UTC)
Account: {email}

account.json      your profile and settings
progress.json     topics you completed
history.json      every learning event (completed, uncompleted, reviewed...), oldest first
challenges.json   challenge attempts and your solution notes
bookmarks.json    bookmarked topics and resources
goals.json        your goals
reviews.json      spaced review state per topic
notes/            {notes} note(s), one Markdown file each

Dates and times are ISO 8601 in UTC ("2026-12-03T09:15:00Z"); "localDate"
is the day on your own calendar.
"""

# Each JSON file: one query, rows become objects (column names in camelCase).
TABLES = {
    "progress.json": """
        SELECT tp.topic_id, t.title AS topic_title, tp.completed_at
        FROM topic_progress tp LEFT JOIN topics t ON t.id = tp.topic_id
        WHERE tp.user_id = :user_id AND tp.completed_at IS NOT NULL
        ORDER BY tp.completed_at""",
    "history.json": """
        SELECT kind, topic_id, challenge_id, occurred_at, local_date
        FROM learning_events WHERE user_id = :user_id ORDER BY id""",
    "challenges.json": """
        SELECT ca.challenge_id, c.title AS challenge_title, ca.status, ca.solution_notes, ca.completed_at, ca.changed_at
        FROM challenge_attempts ca LEFT JOIN challenges c ON c.id = ca.challenge_id
        WHERE ca.user_id = :user_id ORDER BY ca.changed_at""",
    "bookmarks.json": """
        SELECT 'TOPIC' AS kind, b.topic_id AS item_id, t.title, b.created_at
        FROM topic_bookmarks b LEFT JOIN topics t ON t.id = b.topic_id WHERE b.user_id = :user_id
        UNION ALL
        SELECT 'RESOURCE', b.resource_id, r.title, b.created_at
        FROM resource_bookmarks b LEFT JOIN resources r ON r.id = b.resource_id WHERE b.user_id = :user_id
        ORDER BY created_at""",
    "goals.json": """
        SELECT id, title, period, mode, target_count, created_at, updated_at
        FROM goals WHERE user_id = :user_id AND deleted_at IS NULL ORDER BY created_at""",
    "reviews.json": """
        SELECT r.topic_id, t.title AS topic_title, r.step, r.due_on, r.reviewed_count, r.last_reviewed_at,
               r.last_result, r.graduated_at
        FROM topic_reviews r LEFT JOIN topics t ON t.id = r.topic_id
        WHERE r.user_id = :user_id ORDER BY r.created_at""",
}


def camel(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() for part in rest)


def json_value(value):
    """What json.dumps can't do by itself: dates, UUIDs, enums."""
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    return str(value)


def to_json(data) -> bytes:
    return json.dumps(data, default=json_value, ensure_ascii=False, indent=2).encode()


def slug(title: str) -> str:
    """'Room & Flow: tips!' -> 'room-flow-tips'. Safe in a file name on every OS."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    words = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")
    return words[:50].rstrip("-") or "note"


def note_markdown(note: Note) -> tuple[str, bytes]:
    """(path inside the ZIP, the file)."""
    header = {
        "title": note.title,
        "id": str(note.id),
        "topic": note.topic_id,
        "created": note.created_at.isoformat().replace("+00:00", "Z"),
        "updated": note.updated_at.isoformat().replace("+00:00", "Z"),
    }
    # safe_dump: quotes a title like "Room: tips" correctly (YAML has many special characters).
    front_matter = yaml.safe_dump(header, allow_unicode=True, sort_keys=False)
    name = f"notes/{note.updated_at.date().isoformat()}-{slug(note.title)}-{note.id.hex[:8]}.md"
    return name, f"---\n{front_matter}---\n\n{note.content}\n".encode()


# ------------------------------------------------------------------ the job


async def build_export(ctx: dict, export_id: str) -> str:
    sessions = ctx["sessions"]
    now = clock.utc_now()
    async with sessions() as db:
        # CLAIM: only a PENDING export can start, and only one worker wins it.
        user_id = await db.scalar(
            update(DataExport)
            .where(DataExport.id == uuid.UUID(export_id), DataExport.status == ExportStatus.PENDING)
            .values(status=ExportStatus.RUNNING, started_at=now, attempts=DataExport.attempts + 1)
            .returning(DataExport.user_id)
        )
        await db.commit()
        if user_id is None:
            return "not pending"

        path = export_path(uuid.UUID(export_id))
        partial = path.with_name(path.name + ".part")
        try:
            notes_count = await _write_zip(db, user_id, partial, now)
            os.replace(partial, path)  # atomic: the whole file appears at once
        except Exception:
            logger.exception("Export %s failed", export_id)
            partial.unlink(missing_ok=True)
            await db.rollback()
            await db.execute(
                update(DataExport)
                .where(DataExport.id == uuid.UUID(export_id))
                .values(status=ExportStatus.FAILED, finished_at=clock.utc_now(), error=FAILED_MESSAGE)
            )
            await db.commit()
            return "FAILED"

        finished = clock.utc_now()
        await db.execute(
            update(DataExport)
            .where(DataExport.id == uuid.UUID(export_id))
            .values(
                status=ExportStatus.READY,
                finished_at=finished,
                expires_at=finished + timedelta(hours=settings.export_keep_hours),
                size_bytes=path.stat().st_size,
                notes_count=notes_count,
            )
        )
        await db.commit()
    logger.info("Export %s ready: %s bytes, %s notes", export_id, path.stat().st_size, notes_count)
    return f"READY ({notes_count} notes)"


async def _write_zip(db, user_id: uuid.UUID, partial, now: datetime) -> int:
    settings.export_dir.mkdir(parents=True, exist_ok=True)
    user = await db.get_one(User, user_id)
    settings_row = await db.get_one(UserSettings, user_id)
    account = {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "createdAt": user.created_at,
        "settings": {
            "timeZone": settings_row.time_zone,
            "reminderEnabled": settings_row.reminder_enabled,
            "reminderTime": settings_row.reminder_time.strftime("%H:%M"),
            "streakReminderEnabled": settings_row.streak_reminder_enabled,
            "weeklyDigestEnabled": settings_row.weekly_digest_enabled,
            "selectedRoadmapId": settings_row.selected_roadmap_id,
        },
    }
    files = {"account.json": to_json(account)}
    for name, sql in TABLES.items():
        rows = []
        for row in await db.execute(text(sql), {"user_id": user_id}):
            item = {}
            for key, value in row._mapping.items():
                item[camel(key)] = value
            rows.append(item)
        files[name] = to_json(rows)

    archive = zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED)
    try:
        notes_count = 0
        last_id = None
        while True:
            statement = (
                select(Note)
                .where(Note.user_id == user_id, Note.deleted_at.is_(None))
                .order_by(Note.id)
                .limit(NOTES_PAGE)
            )
            if last_id is not None:
                statement = statement.where(Note.id > last_id)
            page = list(await db.scalars(statement))
            if not page:
                break
            entries = []
            for note in page:
                entries.append(note_markdown(note))
            await asyncio.to_thread(_write_entries, archive, entries)
            notes_count = notes_count + len(page)
            last_id = page[-1].id
            db.expunge_all()  # done with this page: let it be garbage-collected

        readme = README.format(created=now.strftime("%Y-%m-%d %H:%M"), email=account["email"], notes=notes_count)
        files["README.txt"] = readme.encode()
        await asyncio.to_thread(_write_entries, archive, list(files.items()))
    finally:
        archive.close()
    return notes_count


def _write_entries(archive: zipfile.ZipFile, entries: list[tuple[str, bytes]]) -> None:
    for name, data in entries:
        archive.writestr(name, data)


# ------------------------------------------------------------ housekeeping


async def sweep_exports(ctx: dict) -> str:
    """Every 2 minutes: re-queue lost jobs, retry crashed ones, give up after MAX_ATTEMPTS."""
    now = clock.utc_now()
    requeued = 0
    failed = 0
    async with ctx["sessions"]() as db:
        # A worker died in the middle (RUNNING for too long): back to PENDING, or FAILED.
        crashed = list(
            await db.scalars(
                select(DataExport).where(
                    DataExport.status == ExportStatus.RUNNING, DataExport.started_at < now - CRASHED_AFTER
                )
            )
        )
        to_queue = []
        for export in crashed:
            if export.attempts >= MAX_ATTEMPTS:
                export.status = ExportStatus.FAILED
                export.finished_at = now
                export.error = FAILED_MESSAGE
                failed = failed + 1
            else:
                export.status = ExportStatus.PENDING
                to_queue.append(export)
        # PENDING for too long: its job never started (Redis lost it, or the
        # enqueue failed). A job merely waiting in a busy queue keeps its id,
        # so queueing it again is ignored by arq.
        lost = await db.scalars(
            select(DataExport).where(
                DataExport.status == ExportStatus.PENDING, DataExport.created_at < now - LOST_AFTER
            )
        )
        for export in lost:
            if export not in to_queue:
                to_queue.append(export)
        await db.commit()

        for export in to_queue:
            await ctx["redis"].enqueue_job("build_export", str(export.id), _job_id=build_job_id(export))
            requeued = requeued + 1
    return f"{requeued} re-queued, {failed} failed"


async def cleanup_exports(ctx: dict) -> str:
    """Hourly: delete files past their day (EXPIRED), and forget rows older than a month."""
    now = clock.utc_now()
    async with ctx["sessions"]() as db:
        expired = list(
            await db.scalars(
                select(DataExport).where(DataExport.status == ExportStatus.READY, DataExport.expires_at < now)
            )
        )
        for export in expired:
            export_path(export.id).unlink(missing_ok=True)
            export.status = ExportStatus.EXPIRED
        old = list(
            await db.scalars(
                select(DataExport).where(
                    DataExport.status.in_((ExportStatus.EXPIRED, ExportStatus.FAILED)),
                    DataExport.created_at < now - FORGET_AFTER,
                )
            )
        )
        for export in old:
            await db.delete(export)
        await db.commit()
    # Leftovers of crashed runs (.part files nobody will finish).
    stray = 0
    if settings.export_dir.exists():
        for partial in settings.export_dir.glob("*.zip.part"):
            age = now.timestamp() - partial.stat().st_mtime
            if age > CRASHED_AFTER.total_seconds() * 2:
                partial.unlink(missing_ok=True)
                stray = stray + 1
    return f"{len(expired)} expired, {len(old)} forgotten, {stray} stray part file(s)"
