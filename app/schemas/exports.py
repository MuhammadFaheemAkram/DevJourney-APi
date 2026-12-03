"""
Data exports ("download my data", Phase 7) and account deletion.

    POST /me/exports          -> 202 + ExportResponse (PENDING)
    GET  /me/exports/{id}     -> ExportResponse; when READY it carries a download link
    GET  /exports/{id}/download?expires=...&signature=...   -> the ZIP (no login: the link IS the key)
    POST /me/deletion         -> 202: the account is gone for you now; the data follows in the background
"""

import uuid

from pydantic import Field

from app.models import ExportStatus
from app.schemas.common import CamelModel, UtcDateTime
from app.schemas.learning import StrictModel


class ExportResponse(CamelModel):
    id: uuid.UUID
    status: ExportStatus
    created_at: UtcDateTime
    finished_at: UtcDateTime | None
    expires_at: UtcDateTime | None = Field(description="The file is deleted after this (READY only).")
    size_bytes: int | None
    notes_count: int | None
    download_url: str | None = Field(
        description="READY only. Works WITHOUT a login header (hand it to the system downloader or share sheet), "
        "for a few minutes: ask GET /me/exports/{id} again for a fresh one."
    )
    download_url_expires_at: UtcDateTime | None
    error: str | None


class DeletionRequest(StrictModel):
    """Your password, typed again: deleting an account can't be undone."""

    password: str = Field(min_length=1, max_length=128)


class DeletionResponse(CamelModel):
    status: str = Field(examples=["DELETING"])
    message: str
