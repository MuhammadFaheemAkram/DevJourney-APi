"""
Application entry point.

Run (project root, virtual env active):
    fastapi dev app/main.py --port 8008

Docs:  http://127.0.0.1:8008/docs
(8000 Movie, 8001 SpendWise, 8002 Evently, 8003/8005 fake push providers,
8004 Momentum, 8006/8007 ConnectHub.)

Phase 7: the WORKER runs next to it (reminders, exports, account deletion):
    arq app.jobs.worker.WorkerSettings

ONE PROCESS, ONE EVENT LOOP (as in Evently, Momentum and ConnectHub): every
`async def` endpoint runs on it, taking turns at each `await`.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.router import api_router
from app.api.routes import health
from app.core.config import settings
from app.core.database import engine
from app.core.exceptions import register_exception_handlers
from app.core.logging import setup_logging
from app.core.middleware import request_context_middleware
from app.core.queue import close_queue
from app.core.tracing import instrument_app, setup_tracing, shutdown_tracing

# Configure logging FIRST, so everything below can log.
setup_logging(settings.log_level, settings.log_json)
logger = logging.getLogger(__name__)
# Phase 8: OpenTelemetry, when OTEL_ENABLED (app/core/tracing.py).
setup_tracing("devjourney-api", [engine.sync_engine])


@asynccontextmanager
async def lifespan(api: FastAPI) -> AsyncIterator[None]:
    """Startup before `yield`, shutdown after it."""
    yield  # the app serves requests while we're paused here
    await close_queue()  # Phase 7: the Redis connection used to start jobs
    await engine.dispose()
    shutdown_tracing()  # Phase 8: send the last spans


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    version=settings.app_version,
    description=(
        "Async FastAPI backend for the DevJourney learning apps (Android and iOS): "
        "accounts, the shared learning catalog (roadmaps, topics, resources, challenges) "
        "published as numbered releases with HTTP caching and edited through a CMS, and "
        "each learner's progress, notes, goals, streaks, learning path, spaced reviews, "
        "search, reminders, data export and account deletion."
    ),
)
instrument_app(app)

register_exception_handlers(app)
app.middleware("http")(request_context_middleware)
app.include_router(health.router)
app.include_router(api_router, prefix=settings.api_v1_prefix)

# EC2, behind https://<domain>/<app>/: Swagger's Authorize posts to the login
# URL under that prefix, not the site's root (app/core/openapi_paths.py).
from app.core.openapi_paths import serve_openapi_with_prefix  # noqa: E402

serve_openapi_with_prefix(app)
