"""
The content files (content/) and their checker (app/domain/content.py).

Two kinds of tests:
  - the REAL files are valid, and the merge kept what the apps had;
  - the checker catches each kind of editor mistake, and reports ALL of
    them at once (built from small files in a temporary folder).
No database here: content checking is pure Python.
"""

import textwrap
from pathlib import Path

import pytest

from app.domain.content import ContentError, load_content
from tests.conftest import CONTENT_DIR, real_content

# Every topic / resource / challenge id from the iOS app's learning_seed.json.
# The merge keeps them, so the iOS app's 8A mapping stays small.
IOS_TOPIC_IDS = [
    "ios-swift-optionals", "ios-swift-value-types", "ios-swift-protocols",
    "ios-swiftui-views", "ios-swiftui-state", "ios-swiftui-navigation",
    "ios-concurrency-async", "ios-concurrency-actors", "ios-concurrency-taskgroup",
    "ios-combine-publishers", "ios-combine-operators", "ios-swiftdata-models",
    "ios-swiftdata-queries", "ios-testing-basics", "ios-testing-fakes",
    "ios-dist-signing", "ios-dist-testflight",
    "be-python-syntax", "be-python-venv", "be-fastapi-routing", "be-fastapi-di",
    "be-pg-schema", "be-pg-indexing", "be-docker-images", "be-docker-compose",
    "ai-prompt-basics", "ai-prompt-fewshot", "ai-rag-chunking", "ai-rag-pipeline",
    "ai-vector-search", "ai-vector-indexing", "ai-agents-tools", "ai-agents-memory",
    "sd-scale-horizontal", "sd-scale-sharding", "sd-cache-strategies", "sd-cache-eviction",
    "sd-queues-brokers", "sd-queues-delivery", "sd-lb-layers", "sd-lb-health",
]  # fmt: skip
IOS_RESOURCE_IDS = [
    "res-swift-tour", "res-swiftui-tutorials", "res-concurrency-book", "res-swiftdata-wwdc",
    "res-testing-docs", "res-fastapi-docs", "res-postgres-index", "res-rag-primer",
    "res-system-design-primer", "res-caching-patterns",
]  # fmt: skip
IOS_CHALLENGE_IDS = [
    "ch-two-sum", "ch-reverse-string", "ch-fizzbuzz", "ch-valid-parens",
    "ch-merge-intervals", "ch-group-anagrams", "ch-lru-cache", "ch-level-order",
]  # fmt: skip


def all_ids(content):
    topics = set()
    resources = set()
    for roadmap in content.roadmaps:
        for section in roadmap.sections:
            for topic in section.topics:
                topics.add(topic.id)
                for resource in topic.resources:
                    resources.add(resource.id)
    challenges = set()
    for challenge in content.challenges:
        challenges.add(challenge.id)
    return topics, resources, challenges


# ------------------------------------------------------------- the real files


def test_the_real_content_is_valid():
    content = load_content(CONTENT_DIR)
    assert content.counts() == {"roadmaps": 5, "sections": 27, "topics": 67, "resources": 24, "challenges": 12}


def test_five_roadmaps_in_order():
    roadmap_ids = []
    for roadmap in real_content().roadmaps:
        roadmap_ids.append(roadmap.id)
    assert roadmap_ids == ["android", "ios", "backend", "ai", "system-design"]


def test_the_ios_apps_ids_survive_the_merge():
    topics, resources, challenges = all_ids(real_content())
    for topic_id in IOS_TOPIC_IDS:
        assert topic_id in topics, topic_id
    for resource_id in IOS_RESOURCE_IDS:
        assert resource_id in resources, resource_id
    for challenge_id in IOS_CHALLENGE_IDS:
        assert challenge_id in challenges, challenge_id


def test_every_topic_has_objectives_and_every_link_is_https():
    for roadmap in real_content().roadmaps:
        for section in roadmap.sections:
            for topic in section.topics:
                assert len(topic.objectives) >= 1, topic.id
                for resource in topic.resources:
                    assert resource.url.startswith("https://"), resource.id


# ------------------------------------------------------------ the checker


ROADMAP = """
id: demo
title: Demo Roadmap
category: BACKEND
description: "A roadmap used by the tests."
sections:
  - id: demo-basics
    title: Basics
    topics:
      - id: demo-one
        title: Topic One
        difficulty: BEGINNER
        estimatedMinutes: 30
        description: "The first topic of the demo roadmap."
        objectives: ["Learn the first thing"]
        resources:
          - id: res-demo
            title: Demo docs
            type: DOCUMENTATION
            url: "https://example.com/docs"
            source: Example
            description: "Documentation for the demo."
"""

CHALLENGES = """
challenges:
  - id: ch-demo
    title: Demo challenge
    difficulty: BEGINNER
    topic: demo-one
    description: "A challenge linked to the first topic."
"""


def write_content(folder: Path, roadmaps: dict[str, str], challenges: str | None = CHALLENGES) -> Path:
    (folder / "roadmaps").mkdir(parents=True)
    for name, text in roadmaps.items():
        (folder / "roadmaps" / name).write_text(textwrap.dedent(text), encoding="utf-8")
    if challenges is not None:
        (folder / "challenges.yaml").write_text(textwrap.dedent(challenges), encoding="utf-8")
    return folder


def problems_for(folder: Path) -> list[str]:
    with pytest.raises(ContentError) as caught:
        load_content(folder)
    return caught.value.problems


def test_a_small_valid_folder_loads(tmp_path):
    content = load_content(write_content(tmp_path, {"01-demo.yaml": ROADMAP}))
    assert content.counts() == {"roadmaps": 1, "sections": 1, "topics": 1, "resources": 1, "challenges": 1}
    # camelCase in the file, snake_case in Python.
    assert content.roadmaps[0].sections[0].topics[0].estimated_minutes == 30


def test_a_typo_in_a_key_is_caught(tmp_path):
    broken = ROADMAP.replace("objectives:", "objective:")
    problems = problems_for(write_content(tmp_path, {"01-demo.yaml": broken}))
    joined = "\n".join(problems)
    assert "01-demo.yaml" in joined  # the file is named, so the editor can find it
    assert "objective" in joined


def test_bad_values_are_caught(tmp_path):
    broken = (
        ROADMAP.replace("https://example.com/docs", "http://example.com/docs")
        .replace("difficulty: BEGINNER", "difficulty: EASY")
        .replace("id: demo-one", "id: Demo_One")
    )
    problems = problems_for(write_content(tmp_path, {"01-demo.yaml": broken}))
    # All three problems at once, not one per run.
    assert len(problems) == 3, problems


def test_duplicate_ids_across_files_are_caught(tmp_path):
    second = ROADMAP.replace("id: demo\n", "id: demo-two\n").replace("id: demo-basics", "id: demo-more").replace(
        "id: res-demo", "id: res-demo-two"
    )
    problems = problems_for(write_content(tmp_path, {"01-demo.yaml": ROADMAP, "02-demo.yaml": second}))
    assert len(problems) == 1
    assert "duplicate topic id 'demo-one'" in problems[0]


def test_a_challenge_pointing_at_an_unknown_topic_is_caught(tmp_path):
    problems = problems_for(
        write_content(tmp_path, {"01-demo.yaml": ROADMAP}, challenges=CHALLENGES.replace("topic: demo-one", "topic: demo-nine"))
    )
    assert problems == ["challenge 'ch-demo' points at unknown topic 'demo-nine'"]


def test_duplicate_objectives_and_too_many_are_caught(tmp_path):
    seven = '["a1x", "a2x", "a3x", "a4x", "a5x", "a6x", "a7x"]'
    broken = ROADMAP.replace('["Learn the first thing"]', seven)
    assert len(problems_for(write_content(tmp_path / "many", {"01-demo.yaml": broken}))) == 1
    twice = ROADMAP.replace('["Learn the first thing"]', '["Learn it", "learn it"]')
    assert "duplicate objective" in problems_for(write_content(tmp_path / "twice", {"01-demo.yaml": twice}))[0]


def test_invalid_yaml_is_reported_not_crashed(tmp_path):
    problems = problems_for(write_content(tmp_path, {"01-demo.yaml": "id: [unclosed"}))
    assert "not valid YAML" in problems[0]


# --------------------------------------------------------- the content hash


def test_the_hash_ignores_formatting_but_not_text(tmp_path):
    original = load_content(write_content(tmp_path / "a", {"01-demo.yaml": ROADMAP}))
    reformatted = load_content(
        write_content(tmp_path / "b", {"01-demo.yaml": "# a comment\n" + ROADMAP.replace('"A roadmap used by the tests."', "A roadmap used by the tests.")})
    )
    retyped = load_content(write_content(tmp_path / "c", {"01-demo.yaml": ROADMAP.replace("Topic One", "Topic 1")}))

    assert original.content_hash() == reformatted.content_hash()
    assert original.content_hash() != retyped.content_hash()


# ------------------------------------------------- prerequisites (Phase 5)


def topic_block(topic_id: str, prerequisites: str) -> str:
    return f"""
      - id: {topic_id}
        title: Topic {topic_id}
        difficulty: BEGINNER
        estimatedMinutes: 30
        description: "Another topic of the demo roadmap."
        prerequisites: {prerequisites}
        objectives: ["Learn {topic_id}"]
"""


def with_topics(*blocks: str) -> str:
    return ROADMAP + "".join(blocks)


def test_prerequisites_load_in_file_order(tmp_path):
    roadmap = with_topics(topic_block("demo-two", "[demo-one]"), topic_block("demo-three", "[demo-two, demo-one]"))
    content = load_content(write_content(tmp_path, {"01-demo.yaml": roadmap}))
    topics = content.roadmaps[0].sections[0].topics
    assert topics[2].prerequisites == ["demo-two", "demo-one"]
    assert topics[0].prerequisites == []  # left out = none


def test_unknown_and_self_prerequisites_are_caught(tmp_path):
    unknown = with_topics(topic_block("demo-two", "[demo-nine]"))
    assert problems_for(write_content(tmp_path / "unknown", {"01-demo.yaml": unknown})) == [
        "topic 'demo-two' needs unknown topic 'demo-nine'"
    ]
    itself = with_topics(topic_block("demo-two", "[demo-two]"))
    assert "its own prerequisite" in "\n".join(problems_for(write_content(tmp_path / "self", {"01-demo.yaml": itself})))
    twice = with_topics(topic_block("demo-two", "[demo-one, demo-one]"))
    assert len(problems_for(write_content(tmp_path / "twice", {"01-demo.yaml": twice}))) == 1


def test_a_prerequisite_cycle_is_caught_and_shown(tmp_path):
    """demo-one needs demo-three, which needs demo-two, which needs demo-one."""
    roadmap = with_topics(topic_block("demo-two", "[demo-one]"), topic_block("demo-three", "[demo-two]"))
    roadmap = roadmap.replace(
        'objectives: ["Learn the first thing"]', 'prerequisites: [demo-three]\n        objectives: ["Learn the first thing"]'
    )
    problems = problems_for(write_content(tmp_path, {"01-demo.yaml": roadmap}))
    assert problems == ["prerequisites form a cycle (each needs the next): demo-one -> demo-three -> demo-two -> demo-one"]
