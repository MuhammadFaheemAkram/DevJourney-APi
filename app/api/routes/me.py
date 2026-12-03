"""
Your own account (under /api/v1, login required):

    GET    /me                            who am I?
    PATCH  /me                            change your display name
    GET    /me/devices                    the installations you're logged in on
    PUT    /me/devices/{installationId}   register / update this installation (+ push token)
    DELETE /me/devices/{installationId}   stop reminders to it (logout does this too)
    POST   /me/deletion                   delete my account (Phase 7; password required)

Your learning data has its own route files: learning.py (progress, challenges,
my roadmaps), bookmarks.py and notes.py, all under /me as well.
"""

import uuid

from fastapi import APIRouter, status

from app.api.deps import CurrentUser, DeviceServiceDep, MeServiceDep
from app.api.openapi_errors import errors
from app.schemas import DeviceRegister, DeviceResponse, MeResponse, MeUpdate
from app.schemas.exports import DeletionRequest, DeletionResponse

router = APIRouter(prefix="/me", tags=["Me"])


@router.get("", response_model=MeResponse)
async def read_me(user: CurrentUser):
    return user


@router.patch("", response_model=MeResponse)
async def update_me(body: MeUpdate, service: MeServiceDep):
    """`{"name": "Sara Ahmed"}`."""
    return await service.update(body)


@router.get("/devices", response_model=list[DeviceResponse])
async def list_devices(service: DeviceServiceDep):
    """Where you're logged in, most recently seen first."""
    return await service.list()


@router.put("/devices/{installation_id}", response_model=DeviceResponse)
async def register_device(installation_id: uuid.UUID, body: DeviceRegister, service: DeviceServiceDep):
    """
    Call after login, whenever FCM gives the app a new token, and on app start
    (at most daily). Idempotent: the same call twice leaves one row.
    A token already registered by ANOTHER installation moves here.
    """
    return await service.register(installation_id, body)


@router.delete("/devices/{installation_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_device(installation_id: uuid.UUID, service: DeviceServiceDep):
    """Stop reminders to that installation. Always 204 (also for ids that aren't yours)."""
    await service.remove(installation_id)


@router.post("/deletion", response_model=DeletionResponse, status_code=status.HTTP_202_ACCEPTED, responses=errors(409, 429))
async def delete_account(body: DeletionRequest, service: MeServiceDep):
    """
    `{"password": "..."}`. 202: from now on the account is gone for you (every
    session ends, no more reminders); the data is removed in the background
    within minutes. Want a copy first? POST /me/exports BEFORE this.

    **422 WRONG_PASSWORD** · **409 STAFF_ACCOUNT** (editors and admins) · **429** too many tries.
    """
    await service.request_deletion(body.password)
    return DeletionResponse(
        status="DELETING",
        message="Your account has been deleted. Your data will be removed within a few minutes.",
    )
