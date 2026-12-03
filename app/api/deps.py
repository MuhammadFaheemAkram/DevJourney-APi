"""
FastAPI dependencies (dependency injection), carried over from ConnectHub.

    Authorization: Bearer <token>
        -> get_current_user()   401 no/bad token · 403 disabled account

    X-Installation-ID: <uuid>
        -> InstallationId       which app installation is calling (login only)

The CATALOG endpoints need no token at all: the catalog is public content,
the same for everyone (and that's what lets a CDN cache it).

ASYNC: every dependency here is `async def`. A plain `def` dependency would
be sent to the thread pool on every request, a hop we don't need.

Android analogy: Hilt. A route asks for `SettingsServiceDep` and FastAPI builds
the chain (database session -> current user -> service) for each request.
FastAPI caches a dependency WITHIN one request: get_current_user and the
service share the same database session.
"""

import uuid
from typing import Annotated

from fastapi import Depends, Header
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.exceptions import ForbiddenError, UnauthorizedError
from app.core.security import InvalidTokenError, decode_access_token
from app.models import User, UserRole
from app.repositories import UserRepository
from app.services import (
    AdminService,
    DraftService,
    ExportService,
    ReminderService,
    ReviewService,
    AuthService,
    BookmarkService,
    CatalogService,
    DeviceService,
    GoalService,
    InsightsService,
    LearnerViewService,
    MeService,
    NoteService,
    ProgressService,
    RecommendationService,
    SearchService,
    SettingsService,
    SpacedReviewService,
)
from app.services.auth_service import refuse_disabled

# "An AsyncSession, created by get_db()".
DbSession = Annotated[AsyncSession, Depends(get_db)]

# Reads "Authorization: Bearer <token>". tokenUrl adds Swagger's "Authorize"
# button. auto_error=False: we raise OUR 401 (the one error shape).
oauth2_scheme = OAuth2PasswordBearer(tokenUrl=f"{settings.api_v1_prefix}/auth/login", auto_error=False)

INVALID_TOKEN_MESSAGE = "Invalid or expired token. Please log in again."


async def get_current_user(
    db: DbSession,
    token: Annotated[str | None, Depends(oauth2_scheme)],
) -> User:
    """The bearer token -> the logged-in User (loaded fresh on every request)."""
    if token is None:
        raise UnauthorizedError("Not authenticated. Log in and send 'Authorization: Bearer <token>'.")

    try:
        user_id = decode_access_token(token)  # microseconds of CPU: fine on the loop
    except InvalidTokenError:
        raise UnauthorizedError(INVALID_TOKEN_MESSAGE)

    user = await UserRepository(db).get_by_id(user_id)
    if user is None:
        raise UnauthorizedError(INVALID_TOKEN_MESSAGE)
    refuse_disabled(user)
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


# ROLES (Phase 4): LEARNER < EDITOR < ADMIN. Each role can do everything the
# ones before it can. Checked on the server for every request: hiding a
# button in an admin screen is not security.
ROLE_RANK = {UserRole.LEARNER: 0, UserRole.EDITOR: 1, UserRole.ADMIN: 2}


def require_role(minimum: UserRole):
    """A dependency factory: Depends(require_role(UserRole.EDITOR)) -> 403 for learners."""

    async def check(user: CurrentUser) -> User:
        if ROLE_RANK[user.role] < ROLE_RANK[minimum]:
            raise ForbiddenError(f"This needs the {minimum.value} role.")
        return user

    return check


EditorUser = Annotated[User, Depends(require_role(UserRole.EDITOR))]
AdminUser = Annotated[User, Depends(require_role(UserRole.ADMIN))]


async def get_installation_id(
    x_installation_id: Annotated[
        uuid.UUID | None,
        Header(
            alias="X-Installation-ID",
            description="The app installation's id (a UUID the app generates once and keeps). "
            "Sent at login so logging out can stop this device's reminders.",
        ),
    ] = None,
) -> uuid.UUID | None:
    """Missing = an unknown client (Swagger, curl): the session isn't tied to a device."""
    return x_installation_id


InstallationId = Annotated[uuid.UUID | None, Depends(get_installation_id)]


# ------------------------------------------------------------------ services


async def get_auth_service(db: DbSession) -> AuthService:
    return AuthService(db)


async def get_me_service(db: DbSession, user: CurrentUser) -> MeService:
    return MeService(db, user)


async def get_settings_service(db: DbSession, user: CurrentUser) -> SettingsService:
    return SettingsService(db, user)


async def get_device_service(db: DbSession, user: CurrentUser) -> DeviceService:
    return DeviceService(db, user)


async def get_catalog_service(db: DbSession) -> CatalogService:
    """No CurrentUser: the catalog is public."""
    return CatalogService(db)


async def get_progress_service(db: DbSession, user: CurrentUser) -> ProgressService:
    return ProgressService(db, user)


async def get_bookmark_service(db: DbSession, user: CurrentUser) -> BookmarkService:
    return BookmarkService(db, user)


async def get_note_service(db: DbSession, user: CurrentUser) -> NoteService:
    return NoteService(db, user)


async def get_learner_view_service(db: DbSession, user: CurrentUser) -> LearnerViewService:
    return LearnerViewService(db, user)


async def get_goal_service(db: DbSession, user: CurrentUser) -> GoalService:
    return GoalService(db, user)


async def get_insights_service(db: DbSession, user: CurrentUser) -> InsightsService:
    return InsightsService(db, user)


async def get_recommendation_service(db: DbSession, user: CurrentUser) -> RecommendationService:
    return RecommendationService(db, user)


async def get_spaced_review_service(db: DbSession, user: CurrentUser) -> SpacedReviewService:
    return SpacedReviewService(db, user)


async def get_search_service(db: DbSession, user: CurrentUser) -> SearchService:
    return SearchService(db, user)


async def get_reminder_service(db: DbSession, user: CurrentUser) -> ReminderService:
    return ReminderService(db, user)


async def get_export_service(db: DbSession, user: CurrentUser) -> ExportService:
    return ExportService(db, user)


AuthServiceDep = Annotated[AuthService, Depends(get_auth_service)]
MeServiceDep = Annotated[MeService, Depends(get_me_service)]
SettingsServiceDep = Annotated[SettingsService, Depends(get_settings_service)]
DeviceServiceDep = Annotated[DeviceService, Depends(get_device_service)]
CatalogServiceDep = Annotated[CatalogService, Depends(get_catalog_service)]
ProgressServiceDep = Annotated[ProgressService, Depends(get_progress_service)]
BookmarkServiceDep = Annotated[BookmarkService, Depends(get_bookmark_service)]
NoteServiceDep = Annotated[NoteService, Depends(get_note_service)]
LearnerViewServiceDep = Annotated[LearnerViewService, Depends(get_learner_view_service)]
GoalServiceDep = Annotated[GoalService, Depends(get_goal_service)]
InsightsServiceDep = Annotated[InsightsService, Depends(get_insights_service)]
RecommendationServiceDep = Annotated[RecommendationService, Depends(get_recommendation_service)]
SpacedReviewServiceDep = Annotated[SpacedReviewService, Depends(get_spaced_review_service)]
SearchServiceDep = Annotated[SearchService, Depends(get_search_service)]
ReminderServiceDep = Annotated[ReminderService, Depends(get_reminder_service)]
ExportServiceDep = Annotated[ExportService, Depends(get_export_service)]


# Phase 4: the CMS. The role check IS the dependency: a learner never even
# gets a service object.


async def get_draft_service(db: DbSession, user: EditorUser) -> DraftService:
    return DraftService(db, user)


async def get_editor_review_service(db: DbSession, user: EditorUser) -> ReviewService:
    """Submitting and reading reviews: editors and admins."""
    return ReviewService(db, user)


async def get_admin_review_service(db: DbSession, user: AdminUser) -> ReviewService:
    """Approving, rejecting, publishing: admins only."""
    return ReviewService(db, user)


async def get_admin_service(db: DbSession, user: AdminUser) -> AdminService:
    return AdminService(db, user)


DraftServiceDep = Annotated[DraftService, Depends(get_draft_service)]
EditorReviewServiceDep = Annotated[ReviewService, Depends(get_editor_review_service)]
AdminReviewServiceDep = Annotated[ReviewService, Depends(get_admin_review_service)]
AdminServiceDep = Annotated[AdminService, Depends(get_admin_service)]
