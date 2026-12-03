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


class Platform(StrEnum):
    """Which app an installation is (app/models/device.py)."""

    ANDROID = "ANDROID"
    IOS = "IOS"
