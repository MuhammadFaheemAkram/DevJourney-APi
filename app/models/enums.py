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


class Platform(StrEnum):
    """Which app an installation is (app/models/device.py)."""

    ANDROID = "ANDROID"
    IOS = "IOS"
