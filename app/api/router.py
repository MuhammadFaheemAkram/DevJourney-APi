"""
Collects all versioned routers. main.py mounts this under /api/v1.
New feature later? Add its router file and one include_router line here.
"""

from fastapi import APIRouter

from app.api.openapi_errors import errors

from app.api.routes import (
    admin,
    auth,
    bookmarks,
    catalog,
    exports,
    goals,
    graph,
    insights,
    learning,
    me,
    notes,
    reminders,
    search,
    settings,
)

api_router = APIRouter()

# Phase 8: the errors each group of routes can return, documented in
# /openapi.json (app/api/openapi_errors.py). Route-specific ones (409, 410,
# 412, 428, 429) are declared on the routes themselves.
#   400 a body that isn't JSON     401 no / bad token     403 role
#   404 an id in the path          422 invalid input or a business rule
PUBLIC = errors(404, 422)
LEARNER = errors(400, 401, 404, 422)

api_router.include_router(auth.router, responses=errors(400, 422))
api_router.include_router(me.router, responses=LEARNER)
api_router.include_router(settings.router, responses=LEARNER)
api_router.include_router(catalog.router, responses=PUBLIC)
api_router.include_router(learning.router, responses=LEARNER)
api_router.include_router(bookmarks.router, responses=LEARNER)
api_router.include_router(notes.router, responses=LEARNER)
api_router.include_router(goals.router, responses=LEARNER)
api_router.include_router(insights.router, responses=LEARNER)
api_router.include_router(graph.router, responses=LEARNER)
api_router.include_router(search.router, responses=errors(401, 422, 429))
api_router.include_router(reminders.router, responses=LEARNER)
# The download link needs no token (403/410 are declared on it); the rest does.
api_router.include_router(exports.router, responses=LEARNER)
api_router.include_router(admin.router, responses=errors(400, 401, 403, 404, 409, 422))
