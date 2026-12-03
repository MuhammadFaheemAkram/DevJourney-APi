"""
CONTENT AS CODE: reading and checking the catalog's YAML files.

    content/
      roadmaps/01-android.yaml        one file per roadmap: sections -> topics -> resources
      roadmaps/02-ios.yaml
      ...
      challenges.yaml                 the coding challenges

This module is PURE: files in, checked Python objects out. No database, no
HTTP. scripts/import_content.py takes the result and publishes it
(app/services/catalog_import.py).

WHY FILES IN GIT, NOT ONLY A DATABASE?
--------------------------------------
The catalog is EDITORIAL content: written by people, reviewed, and changed
rarely. Keeping it as text files in the repository gives us, for free:
  - review: a content change is a pull request ("fix typo in Room topic");
  - history: `git log content/` shows who changed what, and when;
  - one source for every environment: dev, test and production load the
    same files, so they never drift apart;
  - tests: tests/test_content.py checks every file on every test run.
Phase 4 adds editing through an admin API (a CMS): from then on the
DATABASE draft is where editing happens, and these files are the bootstrap
(scripts/import_content.py; see app/services/draft_service.py).

WHAT IS CHECKED (errors name the file, so an editor can fix them)
  - the shape: unknown keys, missing keys and wrong types are refused
    (extra="forbid" catches typos like `objective:` for `objectives:`);
  - ids: lower-case slugs, unique within their kind across ALL files;
  - texts: not blank, sensible lengths; 1-6 objectives, no duplicates;
  - links: https:// only (http would be blocked by Android's cleartext
    policy and iOS's ATS anyway);
  - references: a challenge's `topic` must exist;
  - prerequisites (Phase 5): each one an existing topic, not the topic
    itself, and no cycles (app/domain/graph.py).

THE CONTENT HASH
The importer publishes a new release only when the content CHANGED. It
compares a SHA-256 of the normalized content (the checked objects as JSON,
keys sorted), not of the raw files, so a comment or re-indented YAML is
"no change", while a fixed typo is a change.
"""

import hashlib
import json
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator, model_validator
from pydantic.alias_generators import to_camel

from app.domain.graph import find_cycle
from app.models.enums import Difficulty, ResourceType, RoadmapCategory

# A slug: lower-case letters and digits, words joined by single hyphens.
# "android-kotlin-null-safety" yes; "Android_Kotlin", "a--b", "-a" no.
SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"

Slug = Annotated[str, StringConstraints(pattern=SLUG_PATTERN, min_length=2, max_length=60)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=120)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=600)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=60)]
Objective = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=160)]


class ContentError(Exception):
    """The content files are invalid. `problems` lists every problem found (not just the first)."""

    def __init__(self, problems: list[str]):
        super().__init__(f"{len(problems)} content problem(s):\n  - " + "\n  - ".join(problems))
        self.problems = problems


class ContentModel(BaseModel):
    """camelCase keys in the files (estimatedMinutes), like the API; unknown keys refused."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True)


class ResourceContent(ContentModel):
    id: Slug
    title: Title
    type: ResourceType
    url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
    source: ShortText
    description: Description

    @field_validator("url")
    @classmethod
    def https_only(cls, value: str) -> str:
        if not value.startswith("https://") or len(value) <= len("https://"):
            raise ValueError("must be an https:// link")
        return value


# FIELDS vs CONTENT (Phase 4)
# Each kind has a "Fields" model (its own fields only) and a "Content" model
# (Fields + its children). The files and the full catalog use the Content
# models; the CMS validates ONE draft entity at a time with the Fields
# model (app/services/draft_service.py), then the whole draft with Content.


class TopicFields(ContentModel):
    id: Slug
    title: Title
    difficulty: Difficulty
    # 5 minutes to 10 hours. Small topics are the point: one sitting each.
    estimated_minutes: int = Field(ge=5, le=600)
    description: Description
    objectives: list[Objective] = Field(min_length=1, max_length=6)
    # Phase 5: topics to learn first, in any roadmap ("Vector indexing" needs
    # the Backend roadmap's "Indexing"). Optional: most first topics have none.
    prerequisites: list[Slug] = Field(default_factory=list, max_length=8)

    @field_validator("prerequisites")
    @classmethod
    def no_duplicate_prerequisites(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("lists a prerequisite twice")
        return value

    @model_validator(mode="after")
    def not_its_own_prerequisite(self):
        if self.id in self.prerequisites:
            raise ValueError(f"topic {self.id!r} can't be its own prerequisite")
        return self

    @field_validator("objectives")
    @classmethod
    def no_duplicate_objectives(cls, value: list[str]) -> list[str]:
        seen = set()
        for objective in value:
            key = objective.lower()
            if key in seen:
                raise ValueError(f"duplicate objective: {objective!r}")
            seen.add(key)
        return value


class TopicContent(TopicFields):
    resources: list[ResourceContent] = Field(default_factory=list)


class SectionFields(ContentModel):
    id: Slug
    title: Title


class SectionContent(SectionFields):
    topics: list[TopicContent] = Field(min_length=1)


class RoadmapFields(ContentModel):
    id: Slug
    title: Title
    category: RoadmapCategory
    description: Description


class RoadmapContent(RoadmapFields):
    sections: list[SectionContent] = Field(min_length=1)


class ChallengeFields(ContentModel):
    id: Slug
    title: Title
    difficulty: Difficulty
    description: Description


class ChallengeContent(ChallengeFields):
    # Optional: an algorithm classic ("Two Sum") belongs to no single topic.
    topic: Slug | None = None


class ChallengesFile(ContentModel):
    challenges: list[ChallengeContent]


class Content(ContentModel):
    """Everything in content/, checked. Lists are in display order."""

    roadmaps: list[RoadmapContent]
    challenges: list[ChallengeContent]

    def content_hash(self) -> str:
        """SHA-256 of the normalized content (see "THE CONTENT HASH" above)."""
        normalized = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(normalized.encode("utf-8")).hexdigest()

    def counts(self) -> dict[str, int]:
        sections = 0
        topics = 0
        resources = 0
        for roadmap in self.roadmaps:
            for section in roadmap.sections:
                sections = sections + 1
                for topic in section.topics:
                    topics = topics + 1
                    resources = resources + len(topic.resources)
        return {
            "roadmaps": len(self.roadmaps),
            "sections": sections,
            "topics": topics,
            "resources": resources,
            "challenges": len(self.challenges),
        }


# ------------------------------------------------------------------ loading


def _read_yaml(path: Path, problems: list[str]) -> object:
    try:
        # safe_load: plain YAML data only. yaml.load() could build ANY Python
        # object from tags like !!python/object, a code-execution hole.
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        problems.append(f"{path.name}: not valid YAML ({error})")
        return None


def _describe(path: Path, error: ValidationError) -> list[str]:
    """Pydantic errors -> "01-android.yaml: sections.0.topics.2.objectives: ..." lines."""
    lines = []
    for raw in error.errors():
        location_parts = []
        for part in raw["loc"]:
            location_parts.append(str(part))
        location = ".".join(location_parts) or "(file)"
        lines.append(f"{path.name}: {location}: {raw['msg']}")
    return lines


def load_content(directory: Path) -> Content:
    """
    Read and check every content file in `directory`. Raises ContentError
    with ALL problems found, so an editor fixes them in one go.
    """
    problems: list[str] = []

    roadmap_files = sorted((directory / "roadmaps").glob("*.yaml"))
    if not roadmap_files:
        problems.append(f"no roadmap files in {directory / 'roadmaps'}")

    roadmaps: list[RoadmapContent] = []
    for path in roadmap_files:  # sorted by name: "01-android" first = display order
        data = _read_yaml(path, problems)
        if data is None:
            continue
        try:
            roadmaps.append(RoadmapContent.model_validate(data))
        except ValidationError as error:
            problems.extend(_describe(path, error))

    challenges: list[ChallengeContent] = []
    challenges_path = directory / "challenges.yaml"
    if challenges_path.exists():
        data = _read_yaml(challenges_path, problems)
        if data is not None:
            try:
                challenges = list(ChallengesFile.model_validate(data).challenges)
            except ValidationError as error:
                problems.extend(_describe(challenges_path, error))

    if problems:
        raise ContentError(problems)

    content = Content(roadmaps=roadmaps, challenges=challenges)
    problems.extend(cross_check(content))
    if problems:
        raise ContentError(problems)
    return content


def cross_check(content: Content) -> list[str]:
    """The rules that span files: unique ids per kind, references, and an acyclic prerequisite graph."""
    problems: list[str] = []
    seen: dict[str, dict[str, str]] = {
        "roadmap": {},
        "section": {},
        "topic": {},
        "resource": {},
        "challenge": {},
    }

    def remember(kind: str, item_id: str, where: str) -> None:
        if item_id in seen[kind]:
            problems.append(f"duplicate {kind} id {item_id!r} (in {seen[kind][item_id]} and {where})")
        else:
            seen[kind][item_id] = where

    for roadmap in content.roadmaps:
        remember("roadmap", roadmap.id, f"roadmap {roadmap.id}")
        for section in roadmap.sections:
            remember("section", section.id, f"roadmap {roadmap.id}")
            for topic in section.topics:
                remember("topic", topic.id, f"roadmap {roadmap.id}")
                for resource in topic.resources:
                    remember("resource", resource.id, f"topic {topic.id}")

    for challenge in content.challenges:
        remember("challenge", challenge.id, "challenges.yaml")
        if challenge.topic is not None and challenge.topic not in seen["topic"]:
            problems.append(f"challenge {challenge.id!r} points at unknown topic {challenge.topic!r}")

    prerequisites: dict[str, list[str]] = {}
    for roadmap in content.roadmaps:
        for section in roadmap.sections:
            for topic in section.topics:
                known = []
                for prerequisite_id in topic.prerequisites:
                    if prerequisite_id in seen["topic"]:
                        known.append(prerequisite_id)
                    else:
                        problems.append(f"topic {topic.id!r} needs unknown topic {prerequisite_id!r}")
                prerequisites[topic.id] = known
    cycle = find_cycle(prerequisites)
    if cycle is not None:
        problems.append("prerequisites form a cycle (each needs the next): " + " -> ".join(cycle))

    return problems
