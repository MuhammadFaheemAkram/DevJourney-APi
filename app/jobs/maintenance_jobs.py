"""
DATABASE MAINTENANCE (Phase 8).

    maintain_partitions()   cron, nightly at 03:17 UTC and at worker startup:
                            learning_events' monthly partitions, 3 months ahead
                            (app/services/event_partitions.py)

At startup too: a worker that was stopped for a month catches up the
moment it's back, instead of at the next 03:17.
"""

import logging

from app.core import clock
from app.services.event_partitions import ensure_partitions

logger = logging.getLogger(__name__)


async def maintain_partitions(ctx: dict) -> str:
    async with ctx["sessions"]() as db:
        connection = await db.connection()
        created = await ensure_partitions(connection, clock.utc_now().date())
        await db.commit()
    if created:
        logger.info("partitions created: %s", ", ".join(created))
    return f"{len(created)} created"
