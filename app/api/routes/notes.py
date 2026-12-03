"""
Your notes (under /api/v1, login required). The note id is the UUID the
app generated when you created the note.

    GET    /me/notes             ?topicId=&limit=&cursor=   newest first, a page at a time
    GET    /me/notes/{id}
    PUT    /me/notes/{id}        create or update (last write wins by updatedAt)
    DELETE /me/notes/{id}        ?occurredAt=   (when it was deleted on the phone)
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import NoteServiceDep
from app.schemas.common import ClientDateTime
from app.schemas.learning import NotePage, NoteResponse, NoteWrite
from app.services.note_service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

router = APIRouter(prefix="/me/notes", tags=["Notes"])


@router.get("", response_model=NotePage)
async def list_notes(
    service: NoteServiceDep,
    topic_id: Annotated[str | None, Query(alias="topicId", max_length=60)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
):
    """Your notes (not deleted ones), most recently updated first. **422** a cursor you didn't get from us."""
    return await service.list(topic_id, limit, cursor)


@router.get("/{note_id}", response_model=NoteResponse)
async def read_note(note_id: uuid.UUID, service: NoteServiceDep):
    """**404** unknown, deleted, or not yours."""
    return await service.get(note_id)


@router.put("/{note_id}", response_model=NoteResponse)
async def put_note(note_id: uuid.UUID, body: NoteWrite, service: NoteServiceDep):
    """
    Create or update. If the server has a NEWER version (by `updatedAt`),
    yours is ignored and the answer is the server's version, which may be
    deleted (`deletedAt` set): store what you get back.

    **409** the id belongs to another account · **422** unknown topic.
    """
    return await service.put(note_id, body)


@router.delete("/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_note(
    note_id: uuid.UUID,
    service: NoteServiceDep,
    occurred_at: Annotated[ClientDateTime | None, Query(alias="occurredAt")] = None,
):
    """Soft delete. Always 204. An edit made AFTER `occurredAt` (on another phone) still wins and restores it."""
    await service.delete(note_id, occurred_at)
