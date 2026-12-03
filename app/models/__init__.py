"""
All models in one place. Importing this package registers every table on
Base.metadata, which Alembic and the tests need.
"""

from app.models.base import Base
from app.models.catalog import CatalogRelease, Challenge, Resource, Roadmap, Section, Topic
from app.models.cms import AuditLogEntry, ContentReview, DraftEntity, DraftWorkspace
from app.models.device import Device
from app.models.enums import (
    AuditAction,
    DraftKind,
    ReviewStatus,
    UserRole,
    ChallengeStatus,
    Difficulty,
    GoalMode,
    GoalPeriod,
    LearningEventKind,
    Platform,
    ResourceType,
    RoadmapCategory,
)
from app.models.goal import Goal, GoalPeriodCount
from app.models.learning import (
    ChallengeAttempt,
    LearningEvent,
    Note,
    ResourceBookmark,
    TopicBookmark,
    TopicProgress,
)
from app.models.rate_limit import RateLimitCounter
from app.models.refresh_token import RefreshToken
from app.models.user import User
from app.models.user_settings import UserSettings

__all__ = [
    "AuditAction",
    "AuditLogEntry",
    "ContentReview",
    "DraftEntity",
    "DraftKind",
    "DraftWorkspace",
    "ReviewStatus",
    "UserRole",
    "Base",
    "CatalogRelease",
    "Challenge",
    "ChallengeAttempt",
    "ChallengeStatus",
    "Device",
    "Difficulty",
    "Goal",
    "GoalMode",
    "GoalPeriod",
    "GoalPeriodCount",
    "LearningEvent",
    "LearningEventKind",
    "Note",
    "Platform",
    "RateLimitCounter",
    "RefreshToken",
    "Resource",
    "ResourceBookmark",
    "ResourceType",
    "Roadmap",
    "RoadmapCategory",
    "Section",
    "Topic",
    "TopicBookmark",
    "TopicProgress",
    "User",
    "UserSettings",
]
