"""
Your bookmarks (under /api/v1, login required). All writes are idempotent:
adding twice keeps one bookmark, removing twice is still 204.

    PUT    /me/bookmarks/topics/{topicId}
    DELETE /me/bookmarks/topics/{topicId}
    PUT    /me/bookmarks/resources/{resourceId}
    DELETE /me/bookmarks/resources/{resourceId}
    GET    /me/bookmarks
"""

from fastapi import APIRouter, status

from app.api.deps import BookmarkServiceDep
from app.schemas.learning import BookmarksResponse

router = APIRouter(prefix="/me/bookmarks", tags=["Bookmarks"])


@router.get("", response_model=BookmarksResponse)
async def read_bookmarks(service: BookmarkServiceDep):
    """Your bookmarked topics and resources (ids + when), newest first."""
    return await service.get_all()


@router.put("/topics/{topic_id}", status_code=status.HTTP_204_NO_CONTENT)
async def bookmark_topic(topic_id: str, service: BookmarkServiceDep):
    """**404** unknown topic."""
    await service.add_topic(topic_id)


@router.delete("/topics/{topic_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unbookmark_topic(topic_id: str, service: BookmarkServiceDep):
    await service.remove_topic(topic_id)


@router.put("/resources/{resource_id}", status_code=status.HTTP_204_NO_CONTENT)
async def bookmark_resource(resource_id: str, service: BookmarkServiceDep):
    """**404** unknown resource."""
    await service.add_resource(resource_id)


@router.delete("/resources/{resource_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unbookmark_resource(resource_id: str, service: BookmarkServiceDep):
    await service.remove_resource(resource_id)
