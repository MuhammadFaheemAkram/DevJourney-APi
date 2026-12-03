"""
THE WORKER (Phase 7, from Momentum and ConnectHub): a separate process that
runs DevJourney's background jobs, with arq.

    arq app.jobs.worker.WorkerSettings          (next to the API: `fastapi dev` / uvicorn)

arq is a job queue on Redis: the API enqueues "build_export(<id>)", any
worker process picks it up; cron jobs run on a schedule, with a lock in
Redis so two worker processes don't both run the same one.

DevJourney's FIRST worker. Until Phase 7 everything happened inside a
request; these jobs can't:

    a reminder at 09:00     nobody is making a request at 09:00: something must WAKE UP
    a ZIP of all your data  seconds of work: too long to hold a request open
    deleting an account     many batches: the learner shouldn't wait for it

    schedule_reminders   every minute        app/jobs/reminder_jobs.py
    send_reminder        queued by it
    prune_stale_devices  nightly
    build_export         queued by POST /me/exports      app/jobs/export_jobs.py
    sweep_exports        every 2 minutes
    cleanup_exports      hourly
    delete_account       queued by POST /me/deletion     app/jobs/account_jobs.py
    sweep_deletions      every 5 minutes

THE WORKER IS REQUIRED for reminders, exports and deletions; the API works
without it (and without Redis): requests never wait for a job, and every
job's work is also a ROW (a schedule, an export, a deletion request) that
a sweeper picks up when the worker comes back.
"""

import logging

from arq import cron

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import setup_logging
from app.core.push import get_sender
from app.core.queue import redis_settings
from app.jobs.account_jobs import delete_account, sweep_deletions
from app.jobs.export_jobs import build_export, cleanup_exports, sweep_exports
from app.jobs.reminder_jobs import prune_stale_devices, schedule_reminders, send_reminder

EVERY_MINUTE = set(range(60))


async def startup(ctx: dict) -> None:
    setup_logging(settings.log_level, settings.log_json)
    # arq's CLI gives its own logger a handler; without this, each of its lines
    # would ALSO reach ours (the root logger) and be printed twice.
    logging.getLogger("arq").propagate = False
    ctx["sessions"] = SessionLocal
    # The push sender (FCM or log), created once: initializing the Firebase
    # app reads the service-account key and sets up its HTTP client.
    ctx["push"] = get_sender()


async def shutdown(ctx: dict) -> None:
    from app.core.database import engine

    await engine.dispose()


class WorkerSettings:
    """What `arq app.jobs.worker.WorkerSettings` reads."""

    functions = [send_reminder, build_export, delete_account]
    cron_jobs = [
        # second=0: at the top of each minute, so a 09:00 reminder goes out at 09:00:0x.
        cron(schedule_reminders, minute=EVERY_MINUTE, second=0, run_at_startup=True),
        cron(prune_stale_devices, hour=4, minute=7, second=0),  # nightly, UTC
        cron(sweep_exports, minute=set(range(0, 60, 2)), second=20),
        cron(cleanup_exports, minute=23, second=0),  # hourly
        cron(sweep_deletions, minute=set(range(1, 60, 5)), second=40),
    ]
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings()
    max_jobs = settings.worker_max_jobs
    job_completion_wait = settings.worker_shutdown_wait_seconds
    job_timeout = 300
    keep_result = 3600  # a finished job's id is remembered an hour: re-enqueues of it are ignored
