"""
Publishing content as releases (app/services/catalog_import.py):
  - a release only when the content changed (content hash);
  - upsert + delete in one transaction;
  - the composite foreign key, deferred to COMMIT;
  - the advisory lock: two imports at once never clash.
"""

import asyncio

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.domain.content import Content
from app.models import CatalogRelease, Resource, Roadmap, Section, Topic
from tests.conftest import TestSessionLocal, publish, real_content, warm_up_pool


def edited(change) -> Content:
    """A copy of the real content with `change(data)` applied to its plain-dict form."""
    data = real_content().model_dump(mode="json", by_alias=True)
    change(data)
    return Content.model_validate(data)


def roadmap_dict(data: dict, roadmap_id: str) -> dict:
    for roadmap in data["roadmaps"]:
        if roadmap["id"] == roadmap_id:
            return roadmap
    raise KeyError(roadmap_id)


async def count(db, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def test_first_import_publishes_release_1(db):
    result = await publish(note="First")
    assert result.changed is True
    assert result.release == 1

    assert await count(db, Roadmap) == 5
    assert await count(db, Section) == 27
    assert await count(db, Topic) == 67
    assert await count(db, Resource) == 24
    release = await db.get(CatalogRelease, 1)
    assert release.note == "First"
    assert release.summary["topics"] == 67
    assert release.content_hash == real_content().content_hash()


async def test_the_same_content_again_makes_no_release(db):
    await publish()
    again = await publish()
    assert again.changed is False
    assert again.release == 1
    assert await count(db, CatalogRelease) == 1


async def test_a_changed_title_makes_release_2(db):
    await publish()

    def rename(data):
        roadmap_dict(data, "android")["sections"][3]["topics"][0]["title"] = "Room (updated)"

    result = await publish(edited(rename))
    assert result.changed is True
    assert result.release == 2
    room = await db.get(Topic, "android-room")
    assert room.title == "Room (updated)"


async def test_a_removed_topic_is_deleted_with_its_resources(db):
    await publish()

    def remove_room(data):
        persistence = roadmap_dict(data, "android")["sections"][3]
        assert persistence["topics"][0]["id"] == "android-room"
        persistence["topics"].pop(0)

    result = await publish(edited(remove_room))
    assert result.removed["topics"] == 1
    assert result.removed["resources"] == 1  # res-room-guide went with it
    assert await db.get(Topic, "android-room") is None
    assert await count(db, Topic) == 66


async def test_moving_a_section_to_another_roadmap(db):
    """
    The section changes roadmap in one statement, its topics in the next one.
    In between, topics.(section_id, roadmap_id) points at nothing: only the
    DEFERRED foreign key (checked at COMMIT) lets the import through.
    """
    await publish()

    def move_testing(data):
        android = roadmap_dict(data, "android")
        testing = None
        for section in android["sections"]:
            if section["id"] == "android-testing":
                testing = section
        android["sections"].remove(testing)
        roadmap_dict(data, "ios")["sections"].append(testing)

    result = await publish(edited(move_testing))
    assert result.release == 2
    topic = await db.get(Topic, "android-testing-unit")
    assert topic.roadmap_id == "ios"
    assert (await db.get(Section, "android-testing")).roadmap_id == "ios"


async def test_the_database_refuses_a_topic_in_the_wrong_roadmap(published):
    """The composite foreign key: a topic can't claim a roadmap its section isn't in."""
    async with TestSessionLocal() as session:
        topic = await session.get(Topic, "android-room")
        topic.roadmap_id = "ios"  # its section, android-persistence, belongs to "android"
        await session.flush()  # deferred: no error yet...
        with pytest.raises(IntegrityError) as caught:
            await session.commit()  # ...but COMMIT checks it
    assert "fk_topics_section_roadmap_sections" in str(caught.value)


async def test_two_imports_of_the_same_content_at_once(db):
    """Without the advisory lock both would read "no release yet" and both write release 1 (a PK clash)."""
    await warm_up_pool(4)
    results = await asyncio.gather(publish(), publish())
    changed = sorted([results[0].changed, results[1].changed])
    assert changed == [False, True]
    assert await count(db, CatalogRelease) == 1


async def test_two_different_imports_at_once_make_two_releases(db):
    await warm_up_pool(4)

    def rename(data):
        roadmap_dict(data, "ai")["title"] = "AI Engineering (2027)"

    results = await asyncio.gather(publish(), publish(edited(rename)))
    releases = sorted([results[0].release, results[1].release])
    assert releases == [1, 2]
    numbers = list(await db.scalars(select(CatalogRelease.number).order_by(CatalogRelease.number)))
    assert numbers == [1, 2]
