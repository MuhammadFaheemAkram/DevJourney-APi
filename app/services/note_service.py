"""
NOTES: created on the phone (client UUID), last write wins by `updatedAt`,
soft-deleted with a tombstone, listed with KEYSET pagination.

    PUT    /me/notes/{id}     create or update
    DELETE /me/notes/{id}     ?occurredAt=  (soft delete)
    GET    /me/notes          ?topicId=&limit=&cursor=
    GET    /me/notes/{id}

LAST WRITE WINS, INCLUDING DELETES
A delete is a write too: it sets deleted_at AND updated_at to the delete's
time. So:
    edit at 10:00 arrives after a delete at 10:05  -> loses: stays deleted
    edit at 10:10 arrives after a delete at 10:05  -> wins: the note is back
That's why the row stays (a "tombstone") instead of being removed: without
it, the late 10:00 edit would find no row and create the note again.
(Android's Refresh re-seed brought deleted notes back for exactly this reason.)

KEYSET ("CURSOR") PAGINATION, NOT OFFSET
    ORDER BY updated_at DESC, id DESC
    page 2:  WHERE (updated_at, id) < (last row's updated_at, last row's id)
OFFSET 40 makes PostgreSQL read and throw away 40 rows, and if a note is
edited between two page loads, OFFSET skips or repeats one. A cursor says
"continue after THIS note": always one index range scan, never a repeat.
`id` breaks ties between notes with the same updated_at.
"""

import base64
import binascii
import uuid
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import BusinessRuleError, ConflictError, NotFoundError
from app.domain.client_time import clamp_to_now
from app.models import Note, User
from app.schemas.learning import NotePage, NoteResponse, NoteWrite
from app.services.catalog_service import CatalogService

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


def encode_cursor(note: Note) -> str:
    raw = f"{note.updated_at.isoformat()}|{note.id}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")


def decode_cursor(cursor: str) -> tuple[datetime, uuid.UUID]:
    """Opaque to the app: it only passes back what it got. Anything else -> 422."""
    try:
        raw = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
        updated_text, id_text = raw.split("|")
        updated_at = datetime.fromisoformat(updated_text)
        if updated_at.tzinfo is None:
            raise ValueError("naive")
        return updated_at, uuid.UUID(id_text)
    except (ValueError, UnicodeError, binascii.Error):
        raise BusinessRuleError("Invalid cursor.")


class NoteService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def put(self, note_id: uuid.UUID, data: NoteWrite) -> Note:
        if data.topic_id is not None:
            snapshot = await CatalogService(self.db).snapshot()
            if data.topic_id not in snapshot.topics_by_id:
                raise BusinessRuleError("Unknown topic.")

        now = clock.utc_now()
        updated_at = clamp_to_now(data.updated_at, now)
        created_at = updated_at
        if data.created_at is not None:
            # never after updated_at (the table's CHECK insists, and it would be nonsense)
            created_at = min(clamp_to_now(data.created_at, now), updated_at)

        # Same "insert, else lock" pattern as ProgressService (read its docstring).
        statement = (
            insert(Note)
            .values(
                id=note_id,
                user_id=self.user_id,
                topic_id=data.topic_id,
                title=data.title,
                content=data.content,
                created_at=created_at,
                updated_at=updated_at,
            )
            .on_conflict_do_nothing()
            .returning(Note)
        )
        row = (await self.db.scalars(statement)).first()
        if row is None:
            row = (
                await self.db.scalars(
                    select(Note).where(Note.id == note_id).with_for_update().execution_options(populate_existing=True)
                )
            ).one()
            if row.user_id != self.user_id:
                # A random UUID only collides on purpose. Don't touch someone else's note.
                raise ConflictError("This note id is already in use.")
            if updated_at > row.updated_at:
                row.title = data.title
                row.content = data.content
                row.topic_id = data.topic_id
                row.updated_at = updated_at
                row.deleted_at = None  # a newer edit wins over an older delete
            # else: stale. The server's newer version (maybe a tombstone) is the answer.
        await self.db.commit()
        return row

    async def delete(self, note_id: uuid.UUID, occurred_at: datetime | None) -> None:
        """Idempotent: an unknown id, someone else's note or a second delete are all a quiet 204."""
        now = clock.utc_now()
        deleted_at = now if occurred_at is None else clamp_to_now(occurred_at, now)
        row = (
            await self.db.scalars(
                select(Note).where(Note.id == note_id, Note.user_id == self.user_id).with_for_update()
            )
        ).first()
        if row is not None and row.deleted_at is None and deleted_at > row.updated_at:
            row.deleted_at = deleted_at
            row.updated_at = deleted_at
        await self.db.commit()

    async def get(self, note_id: uuid.UUID) -> Note:
        row = (
            await self.db.scalars(
                select(Note).where(Note.id == note_id, Note.user_id == self.user_id, Note.deleted_at.is_(None))
            )
        ).first()
        if row is None:
            raise NotFoundError("Note not found.")
        return row

    async def list(self, topic_id: str | None, limit: int, cursor: str | None) -> NotePage:
        query = select(Note).where(Note.user_id == self.user_id, Note.deleted_at.is_(None))
        if topic_id is not None:
            query = query.where(Note.topic_id == topic_id)
        if cursor is not None:
            after_updated_at, after_id = decode_cursor(cursor)
            # Row comparison: "comes after (updated_at, id) in DESC order".
            query = query.where(tuple_(Note.updated_at, Note.id) < tuple_(after_updated_at, after_id))
        # One extra row tells us whether there is a next page, without a COUNT(*).
        query = query.order_by(Note.updated_at.desc(), Note.id.desc()).limit(limit + 1)

        rows = list(await self.db.scalars(query))
        next_cursor = None
        if len(rows) > limit:
            rows = rows[:limit]
            next_cursor = encode_cursor(rows[-1])

        items = []
        for row in rows:
            items.append(NoteResponse.model_validate(row))
        return NotePage(items=items, next_cursor=next_cursor)
