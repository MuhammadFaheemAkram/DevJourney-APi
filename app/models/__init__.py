"""
All models in one place. Importing this package registers every table on
Base.metadata, which Alembic and the tests need.
"""

from app.models.base import Base
from app.models.catalog import CatalogRelease, Challenge, Resource, Roadmap, Section, Topic, TopicPrerequisite
from app.models.cms import AuditLogEntry, ContentReview, DraftEntity, DraftWorkspace
from app.models.data_export import DataExport
from app.models.device import Device
from app.models.enums import (
    AuditAction,
    ChallengeStatus,
    Difficulty,
    DraftKind,
    ExportStatus,
    GoalMode,
    GoalPeriod,
    LearningEventKind,
    Platform,
    ReminderKind,
    ReminderOutcome,
    ResourceType,
    ReviewResult,
    ReviewStatus,
    RoadmapCategory,
    SearchKind,
    TopicState,
    UserRole,
)
from app.models.goal import Goal, GoalPeriodCount
from app.models.learning import (
    ChallengeAttempt,
    LearningEvent,
    Note,
    ResourceBookmark,
    TopicBookmark,
    TopicProgress,
    TopicReview,
)
from app.models.rate_limit import RateLimitCounter
from app.models.refresh_token import RefreshToken
from app.models.reminder import ReminderSchedule
from app.models.search import SearchDocument, SearchTerm
from app.models.user import User
from app.models.user_settings import UserSettings

__all__ = [
    "AuditAction",
    "AuditLogEntry",
    "Base",
    "CatalogRelease",
    "Challenge",
    "ChallengeAttempt",
    "ChallengeStatus",
    "ContentReview",
    "DataExport",
    "Device",
    "Difficulty",
    "DraftEntity",
    "DraftKind",
    "DraftWorkspace",
    "ExportStatus",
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
    "ReminderKind",
    "ReminderOutcome",
    "ReminderSchedule",
    "Resource",
    "ResourceBookmark",
    "ResourceType",
    "ReviewResult",
    "ReviewStatus",
    "Roadmap",
    "RoadmapCategory",
    "SearchDocument",
    "SearchKind",
    "SearchTerm",
    "Section",
    "Topic",
    "TopicBookmark",
    "TopicPrerequisite",
    "TopicProgress",
    "TopicReview",
    "TopicState",
    "User",
    "UserRole",
    "UserSettings",
]
