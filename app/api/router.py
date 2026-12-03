"""
Collects all versioned routers. main.py mounts this under /api/v1.
New feature later? Add its router file and one include_router line here.
"""

from fastapi import APIRouter

from app.api.routes import admin, auth, bookmarks, catalog, goals, graph, insights, learning, me, notes, search, settings

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(me.router)
api_router.include_router(settings.router)
api_router.include_router(catalog.router)
api_router.include_router(learning.router)
api_router.include_router(bookmarks.router)
api_router.include_router(notes.router)
api_router.include_router(goals.router)
api_router.include_router(insights.router)
api_router.include_router(graph.router)
api_router.include_router(search.router)
api_router.include_router(admin.router)
