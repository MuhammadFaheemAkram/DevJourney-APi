"""GET /me and PATCH /me: the logged-in learner's own account."""

import uuid

from pydantic import ConfigDict

from app.schemas.auth import DisplayName
from app.schemas.common import CamelModel, UtcDateTime


class MeResponse(CamelModel):
    """Your account. `email` is private: it only ever appears here."""

    id: uuid.UUID
    email: str
    name: str
    created_at: UtcDateTime


class MeUpdate(CamelModel):
    """PATCH /me: change your display name. (Email and password changes are not in this project.)"""

    model_config = ConfigDict(extra="forbid")

    name: DisplayName
