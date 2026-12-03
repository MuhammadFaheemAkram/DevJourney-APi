"""
BOOKMARKS: a SET of saved topics and a set of saved links.

    PUT    /me/bookmarks/topics/{id}       add (idempotent)
    DELETE /me/bookmarks/topics/{id}       remove (idempotent)
    PUT    /me/bookmarks/resources/{id}
    DELETE /me/bookmarks/resources/{id}
    GET    /me/bookmarks

A bookmark is just "in the set or not", so the writes are the simplest
idempotent operations there are:
    add    = INSERT ... ON CONFLICT DO NOTHING   (twice = still one row)
    remove = DELETE                              (twice = still gone)

A DELIBERATE SIMPLIFICATION (compared with progress)
Bookmarks don't use last-write-wins times. If phone A removes a bookmark
offline and phone B adds it again later, whichever request ARRIVES last
wins. For a bookmark that's harmless (one tap fixes it), and it doesn't
touch the history. Progress does, so it gets the careful treatment.
"""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.core.exceptions import NotFoundError
from app.models import ResourceBookmark, TopicBookmark, User
from app.schemas.learning import BookmarksResponse, ResourceBookmarkResponse, TopicBookmarkResponse
from app.services.catalog_service import CatalogService


class BookmarkService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__

    async def add_topic(self, topic_id: str) -> None:
        snapshot = await CatalogService(self.db).snapshot()
        if topic_id not in snapshot.topics_by_id:
            raise NotFoundError("Topic not found.")
        await self.db.execute(
            insert(TopicBookmark)
            .values(user_id=self.user_id, topic_id=topic_id, created_at=clock.utc_now())
            .on_conflict_do_nothing()
        )
        await self.db.commit()

    async def remove_topic(self, topic_id: str) -> None:
        await self.db.execute(
            delete(TopicBookmark).where(TopicBookmark.user_id == self.user_id, TopicBookmark.topic_id == topic_id)
        )
        await self.db.commit()

    async def add_resource(self, resource_id: str) -> None:
        snapshot = await CatalogService(self.db).snapshot()
        if resource_id not in snapshot.resources_by_id:
            raise NotFoundError("Resource not found.")
        await self.db.execute(
            insert(ResourceBookmark)
            .values(user_id=self.user_id, resource_id=resource_id, created_at=clock.utc_now())
            .on_conflict_do_nothing()
        )
        await self.db.commit()

    async def remove_resource(self, resource_id: str) -> None:
        await self.db.execute(
            delete(ResourceBookmark).where(
                ResourceBookmark.user_id == self.user_id, ResourceBookmark.resource_id == resource_id
            )
        )
        await self.db.commit()

    async def get_all(self) -> BookmarksResponse:
        topic_rows = await self.db.scalars(
            select(TopicBookmark)
            .where(TopicBookmark.user_id == self.user_id)
            .order_by(TopicBookmark.created_at.desc(), TopicBookmark.topic_id)
        )
        topics = []
        for row in topic_rows:
            topics.append(TopicBookmarkResponse.model_validate(row))

        resource_rows = await self.db.scalars(
            select(ResourceBookmark)
            .where(ResourceBookmark.user_id == self.user_id)
            .order_by(ResourceBookmark.created_at.desc(), ResourceBookmark.resource_id)
        )
        resources = []
        for row in resource_rows:
            resources.append(ResourceBookmarkResponse.model_validate(row))
        return BookmarksResponse(topics=topics, resources=resources)
