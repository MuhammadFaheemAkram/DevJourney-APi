"""Request / response shapes (Pydantic). Import them from here: `from app.schemas import MeResponse`."""

from app.schemas.auth import RefreshRequest, TokenResponse, UserRegister
from app.schemas.catalog import (
    CatalogChangesResponse,
    CatalogResponse,
    ChallengeResponse,
    ResourceResponse,
    RoadmapDetail,
    RoadmapSummary,
    SectionResponse,
    TopicDetail,
    TopicResponse,
)
from app.schemas.device import DeviceRegister, DeviceResponse
from app.schemas.health import HealthResponse, ReadyResponse
from app.schemas.me import MeResponse, MeUpdate
from app.schemas.settings import SettingsResponse, SettingsUpdate

__all__ = [
    "CatalogChangesResponse",
    "CatalogResponse",
    "ChallengeResponse",
    "DeviceRegister",
    "DeviceResponse",
    "HealthResponse",
    "MeResponse",
    "MeUpdate",
    "ReadyResponse",
    "RefreshRequest",
    "ResourceResponse",
    "RoadmapDetail",
    "RoadmapSummary",
    "SectionResponse",
    "SettingsResponse",
    "SettingsUpdate",
    "TokenResponse",
    "TopicDetail",
    "TopicResponse",
    "UserRegister",
]
