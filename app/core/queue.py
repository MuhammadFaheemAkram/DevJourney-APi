"""
The API's side of the job queue (Phase 7, from Momentum and ConnectHub):
how a request STARTS a background job.

arq's create_pool() gives an ArqRedis: a Redis client with enqueue_job().
One per process, created lazily, closed at shutdown (app/main.py). The
worker process (app/jobs/worker.py) has its own.

BEST EFFORT, ON PURPOSE: the request first COMMITS its row (an export
that is PENDING, an account marked for deletion), THEN enqueues the job.
If Redis is down, or the process dies between the two, the row still says
what's left to do, and a sweeper in the worker enqueues it again within
minutes. So a failed enqueue is logged, never an error for the user.

THE JOB ID makes enqueueing idempotent: arq ignores a job whose id is
already queued, running, or finished recently (keep_result, one hour). So
"export:<id>" can be enqueued by the request AND by a sweeper without the
export being built twice.

Android analogy: WorkManager.enqueueUniqueWork(name, KEEP, ...).
"""

import logging

from arq import create_pool
from arq.connections import ArqRedis, RedisSettings
from redis.exceptions import RedisError

from app.core.config import settings
from app.core.tracing import current_trace_context

logger = logging.getLogger(__name__)

_queue: ArqRedis | None = None


def redis_settings() -> RedisSettings:
    """arq's connection settings, from REDIS_URL. Short timeouts: a request never hangs on Redis."""
    redis = RedisSettings.from_dsn(settings.redis_url)
    redis.conn_timeout = 1
    redis.conn_retries = 1
    return redis


async def enqueue(function: str, *args: object, job_id: str, defer_seconds: float = 0) -> bool:
    """Start a background job (now, or `defer_seconds` later). False (and a warning) if Redis can't be reached."""
    global _queue
    try:
        if _queue is None:
            _queue = await create_pool(redis_settings())
        # Phase 8: the request's trace travels with the job (app/core/tracing.py);
        # nothing is added when tracing is off.
        trace_kwargs = {}
        trace_context = current_trace_context()
        if trace_context:
            trace_kwargs["trace_context"] = trace_context
        await _queue.enqueue_job(function, *args, _job_id=job_id, _defer_by=defer_seconds or None, **trace_kwargs)
        return True
    except (RedisError, OSError) as error:
        logger.warning("Could not enqueue %s (%s); a sweeper will pick it up", job_id, type(error).__name__)
        return False


async def close_queue() -> None:
    global _queue
    if _queue is not None:
        await _queue.aclose()
        _queue = None
