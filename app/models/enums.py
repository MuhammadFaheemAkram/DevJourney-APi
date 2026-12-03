"""
Enums shared by the models, the schemas and the content files.

StrEnum: each member IS a string ("BEGINNER"), so it serializes to JSON and
compares with plain strings without any conversion.

ON THE WIRE: UPPER_CASE, as in every earlier project. The Android app
already uses these exact names (Difficulty.BEGINNER). The iOS app stored
lower-case raw values ("beginner"); its 8A phase maps them.

Kotlin analogy: `enum class Difficulty { BEGINNER, INTERMEDIATE, ADVANCED }`.
"""

from enum import StrEnum


class RoadmapCategory(StrEnum):
    """
    What kind of learning track a roadmap is (the filter chips on the
    Roadmaps screen). The apps turn the code into a label ("Mobile",
    "AI Engineering") in the user's language.

    Before the merge, Android sent free text ("Android", "AI Engineering")
    and iOS other free text ("Mobile", "AI"). Free text in a filter is a bug
    waiting to happen ("AI" vs "AI Engineering" = two chips), so it's an
    enum now.
    """

    MOBILE = "MOBILE"
    BACKEND = "BACKEND"
    AI = "AI"
    SYSTEM_DESIGN = "SYSTEM_DESIGN"


class Difficulty(StrEnum):
    BEGINNER = "BEGINNER"
    INTERMEDIATE = "INTERMEDIATE"
    ADVANCED = "ADVANCED"


class ResourceType(StrEnum):
    """Android's list (TOOL included; the iOS app adds it in its 8A phase)."""

    ARTICLE = "ARTICLE"
    VIDEO = "VIDEO"
    DOCUMENTATION = "DOCUMENTATION"
    COURSE = "COURSE"
    TOOL = "TOOL"


class ChallengeStatus(StrEnum):
    """
    A learner's attempt at a challenge (Android's three states; iOS only had
    a Bool, which becomes NOT_STARTED / COMPLETED in its 8A phase).
    """

    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class LearningEventKind(StrEnum):
    """
    What happened, in the append-only history (app/models/learning.py).
    Only CHANGES are recorded: completing an already-completed topic again
    writes nothing.
    """

    TOPIC_COMPLETED = "TOPIC_COMPLETED"
    TOPIC_UNCOMPLETED = "TOPIC_UNCOMPLETED"
    CHALLENGE_COMPLETED = "CHALLENGE_COMPLETED"
    CHALLENGE_REOPENED = "CHALLENGE_REOPENED"
    # Phase 5: a spaced review of a completed topic. Counts as a learning
    # day (streaks), never as a completion (goals, "topics done").
    TOPIC_REVIEWED = "TOPIC_REVIEWED"


class GoalPeriod(StrEnum):
    """
    How often a goal starts over, on the LEARNER's calendar (their time zone):
    DAILY = every midnight, WEEKLY = every Monday (ISO weeks), MONTHLY = the 1st.
    Both apps already had these three (Android called it "cadence").
    """

    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class GoalMode(StrEnum):
    """
    WHAT a goal counts (app/models/goal.py):
      MANUAL      the learner sets the count (the apps' only kind today)
      TOPICS      topics completed in the period   } counted automatically
      CHALLENGES  challenges completed             } from the learning
      MINUTES     estimated minutes of the topics  } history (Phase 2)
    """

    MANUAL = "MANUAL"
    TOPICS = "TOPICS"
    CHALLENGES = "CHALLENGES"
    MINUTES = "MINUTES"


class TopicState(StrEnum):
    """
    Where a topic stands for ONE learner (Phase 5, app/domain/graph.py):
      DONE    completed
      READY   not done, and every prerequisite is done: start here
      LOCKED  at least one prerequisite isn't done yet (`lockedBy` says which)
    A SOFT lock: completing a locked topic is still allowed (you may have
    learned the basics somewhere else). It guides, it doesn't block.
    """

    DONE = "DONE"
    READY = "READY"
    LOCKED = "LOCKED"


class ReviewResult(StrEnum):
    """How a spaced review went (Phase 5): REMEMBERED moves to a longer interval, FORGOT starts over."""

    REMEMBERED = "REMEMBERED"
    FORGOT = "FORGOT"


class UserRole(StrEnum):
    """
    Who may do what (Phase 4):
      LEARNER  the apps: their own progress, notes, goals (everyone starts here)
      EDITOR   + edits the catalog DRAFT and submits it for review
      ADMIN    + reviews, publishes releases, changes roles
    """

    LEARNER = "LEARNER"
    EDITOR = "EDITOR"
    ADMIN = "ADMIN"


class DraftKind(StrEnum):
    """The five kinds of catalog entity an editor can change (lower-case: they appear in URLs)."""

    ROADMAP = "roadmap"
    SECTION = "section"
    TOPIC = "topic"
    RESOURCE = "resource"
    CHALLENGE = "challenge"


class ReviewStatus(StrEnum):
    """
    A review is like a pull request for the whole draft:
      SUBMITTED -> APPROVED -> PUBLISHED
      SUBMITTED -> REJECTED
      any open review -> SUPERSEDED when a newer one is submitted
    """

    SUBMITTED = "SUBMITTED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    PUBLISHED = "PUBLISHED"
    SUPERSEDED = "SUPERSEDED"


class AuditAction(StrEnum):
    DRAFT_CREATED = "DRAFT_CREATED"
    DRAFT_UPDATED = "DRAFT_UPDATED"
    DRAFT_DELETED = "DRAFT_DELETED"
    REVIEW_SUBMITTED = "REVIEW_SUBMITTED"
    REVIEW_APPROVED = "REVIEW_APPROVED"
    REVIEW_REJECTED = "REVIEW_REJECTED"
    RELEASE_PUBLISHED = "RELEASE_PUBLISHED"
    ROLE_CHANGED = "ROLE_CHANGED"


class Platform(StrEnum):
    """Which app an installation is (app/models/device.py)."""

    ANDROID = "ANDROID"
    IOS = "IOS"


class SearchKind(StrEnum):
    """
    The five groups of the apps' Search screen (Phase 6).
    The four catalog kinds live in `search_documents` (rebuilt at publish);
    NOTE is searched in the learner's own `notes` table.
    """

    ROADMAP = "ROADMAP"
    TOPIC = "TOPIC"
    RESOURCE = "RESOURCE"
    CHALLENGE = "CHALLENGE"
    NOTE = "NOTE"


class ReminderKind(StrEnum):
    """
    Phase 7: the three reminders (app/domain/reminders.py has the rules).

        DAILY          at the learner's own time; skipped if they already learned today
        STREAK         20:00 their time, only when the streak would end at midnight
        WEEKLY_DIGEST  Monday 08:00 their time: last week in one line
    """

    DAILY = "DAILY"
    STREAK = "STREAK"
    WEEKLY_DIGEST = "WEEKLY_DIGEST"


class ReminderOutcome(StrEnum):
    """What happened the last time a reminder was due (GET /me/reminders shows it)."""

    SENT = "SENT"
    SKIPPED_LEARNED_TODAY = "SKIPPED_LEARNED_TODAY"  # the daily nudge isn't needed
    SKIPPED_NOT_AT_RISK = "SKIPPED_NOT_AT_RISK"  # no streak, or already learned today
    SKIPPED_ALREADY_SENT = "SKIPPED_ALREADY_SENT"  # this kind already went out today / this week
    SKIPPED_QUIET = "SKIPPED_QUIET"  # another nudge went out less than the quiet gap ago
    SKIPPED_INACTIVE = "SKIPPED_INACTIVE"  # nothing learned for weeks: no digest
    SKIPPED_NO_DEVICE = "SKIPPED_NO_DEVICE"  # no device with a push token
    SKIPPED_LATE = "SKIPPED_LATE"  # couldn't go out on time (worker or Redis was down)
    FAILED = "FAILED"  # FCM refused every device


class ExportStatus(StrEnum):
    """
    Phase 7: a "download my data" job.

        PENDING -> RUNNING -> READY -> EXPIRED (file deleted after a day)
                           -> FAILED
    """

    PENDING = "PENDING"
    RUNNING = "RUNNING"
    READY = "READY"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"
