"""
WHAT WOULD THIS PUBLISH CHANGE? Comparing two versions of the catalog.

    diff(published, draft) -> per kind: added, changed (field by field), removed

The reviewer of a CMS review reads this before approving, the same way a
code reviewer reads a pull request's diff. PURE: two Content objects in, a
dict out; no database (like app/domain/content.py).

FLATTEN FIRST
-------------
A Content object is a tree (roadmap > sections > topics > resources).
Comparing trees directly is awkward ("is this the same topic, moved?"). So
both sides are flattened into one dict per kind, keyed by id:

    "topic": {
        "android-room": {"title": "Room", "estimatedMinutes": 40, ...,
                         "parent": "android-persistence", "position": 0},
        ...
    }

Then the diff is plain dictionary work:
    id only in the new side  -> ADDED
    id only in the old side  -> REMOVED (published: RETIRED)
    in both, values differ   -> CHANGED, with each field's before/after

A topic moved to another section shows as ONE change ("parent: a -> b"),
not as a removal plus an addition, because ids never change.

`position` is the index among the siblings, so it reflects the ORDER only:
a draft that stores positions 0, 5, 9 and a release that has 0, 1, 2 are
the same order and show no change.
"""

from app.domain.content import Content

KINDS = ("roadmap", "section", "topic", "resource", "challenge")


def _fields(model, exclude: set[str]) -> dict:
    """An entity's own fields as JSON-ready camelCase values (like the files)."""
    return model.model_dump(mode="json", by_alias=True, exclude=exclude)


def flatten(content: Content | None) -> dict[str, dict[str, dict]]:
    """{kind: {id: {own fields..., "parent": id or None, "position": n}}}"""
    flat: dict[str, dict[str, dict]] = {}
    for kind in KINDS:
        flat[kind] = {}
    if content is None:  # nothing published yet: everything is new
        return flat

    for roadmap_position, roadmap in enumerate(content.roadmaps):
        entry = _fields(roadmap, {"id", "sections"})
        entry["parent"] = None
        entry["position"] = roadmap_position
        flat["roadmap"][roadmap.id] = entry
        for section_position, section in enumerate(roadmap.sections):
            entry = _fields(section, {"id", "topics"})
            entry["parent"] = roadmap.id
            entry["position"] = section_position
            flat["section"][section.id] = entry
            for topic_position, topic in enumerate(section.topics):
                entry = _fields(topic, {"id", "resources"})
                entry["parent"] = section.id
                entry["position"] = topic_position
                flat["topic"][topic.id] = entry
                for resource_position, resource in enumerate(topic.resources):
                    entry = _fields(resource, {"id"})
                    entry["parent"] = topic.id
                    entry["position"] = resource_position
                    flat["resource"][resource.id] = entry
    for challenge_position, challenge in enumerate(content.challenges):
        entry = _fields(challenge, {"id", "topic"})
        entry["parent"] = challenge.topic
        entry["position"] = challenge_position
        flat["challenge"][challenge.id] = entry
    return flat


def diff(old: Content | None, new: Content) -> dict:
    """
    {
      "kinds":   {"topic": {"added": [...], "changed": [...], "removed": [...]}, ...},
      "summary": {"topic": {"added": 1, "changed": 2, "removed": 0}, ...},
      "isEmpty": False
    }
    Lists are sorted by id, so the same two versions always give the same diff.
    """
    before_all = flatten(old)
    after_all = flatten(new)
    kinds = {}
    summary = {}
    is_empty = True

    for kind in KINDS:
        before = before_all[kind]
        after = after_all[kind]
        added = []
        changed = []
        removed = []

        for entity_id in sorted(after):
            if entity_id not in before:
                added.append({"id": entity_id, "after": after[entity_id]})
                continue
            changes = {}
            for field_name in sorted(set(before[entity_id]) | set(after[entity_id])):
                old_value = before[entity_id].get(field_name)
                new_value = after[entity_id].get(field_name)
                if old_value != new_value:
                    changes[field_name] = {"before": old_value, "after": new_value}
            if changes:
                changed.append({"id": entity_id, "changes": changes})

        for entity_id in sorted(before):
            if entity_id not in after:
                removed.append({"id": entity_id, "before": before[entity_id]})

        kinds[kind] = {"added": added, "changed": changed, "removed": removed}
        summary[kind] = {"added": len(added), "changed": len(changed), "removed": len(removed)}
        if added or changed or removed:
            is_empty = False

    return {"kinds": kinds, "summary": summary, "isEmpty": is_empty}
