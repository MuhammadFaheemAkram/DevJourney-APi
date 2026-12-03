"""
"Download my data" (Phase 7):

    POST /me/exports                 start one (202); while one runs, the same one comes back
    GET  /me/exports                 the last 10, newest first
    GET  /me/exports/{id}            its status; when READY, a download link (15 minutes)
    GET  /exports/{id}/download      the ZIP. NO login: the signed link is the permission
                                     (app/services/export_service.py)
"""

import uuid

from fastapi import APIRouter, Query, Request, Response, status
from fastapi.responses import FileResponse

from app.api.deps import DbSession, ExportServiceDep
from app.api.openapi_errors import errors
from app.core import clock
from app.schemas.exports import ExportResponse
from app.services.export_service import open_download, to_response

router = APIRouter(tags=["Exports"])


@router.post("/me/exports", response_model=ExportResponse, status_code=status.HTTP_202_ACCEPTED, responses=errors(429))
async def start_export(request: Request, response: Response, service: ExportServiceDep):
    """
    202 Accepted: "I've started it" (not "it's done"). Poll the Location
    (GET /me/exports/{id}) every few seconds until READY or FAILED.
    **429** after a few exports a day (Retry-After says when).
    """
    export = await service.create()
    response.headers["Location"] = request.url_for("read_export", export_id=export.id).path
    return to_response(export, str(request.base_url), clock.utc_now())


@router.get("/me/exports", response_model=list[ExportResponse])
async def list_exports(request: Request, service: ExportServiceDep):
    now = clock.utc_now()
    responses = []
    for export in await service.list():
        responses.append(to_response(export, str(request.base_url), now))
    return responses


@router.get("/me/exports/{export_id}", response_model=ExportResponse)
async def read_export(export_id: uuid.UUID, request: Request, service: ExportServiceDep):
    """Each call makes a FRESH download link (the old ones keep working until they expire)."""
    export = await service.get(export_id)
    return to_response(export, str(request.base_url), clock.utc_now())


@router.get(
    "/exports/{export_id}/download",
    response_class=FileResponse,
    responses={200: {"content": {"application/zip": {}}, "description": "The ZIP."}, **errors(403, 410)},
)
async def download_export(
    export_id: uuid.UUID,
    db: DbSession,
    expires: int = Query(),
    # 64 lowercase hex digits, like sign() makes. Checked here, so the HMAC
    # comparison only ever sees ASCII (Phase 8: a non-ASCII signature was a 500).
    signature: str = Query(pattern="^[0-9a-f]{64}$"),
):
    """
    **403** the link was changed or made up · **410 GONE** the link (15
    minutes) or the file (a day) has expired: ask the app for a new one.
    """
    path, export = await open_download(db, export_id, expires, signature)
    filename = f"devjourney-export-{export.created_at.date().isoformat()}.zip"
    # no-store: a ZIP of someone's data must never sit in a shared cache.
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        headers={"Cache-Control": "private, no-store"},
    )
