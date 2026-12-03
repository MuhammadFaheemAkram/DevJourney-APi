"""
ACCOUNT DELETION, THE WORKER SIDE (Phase 7).

    delete_account(user_id)   queued by POST /me/deletion (and by the sweeper)
    sweep_deletions()         cron, every 5 minutes: accounts still waiting
                              10+ minutes later are queued again

By the time this runs, the account is already gone FOR ITS OWNER
(app/services/account_service.py): logins and tokens fail, the devices are
removed (no more pushes), the reminders are off. The job removes the data.

SIMPLER THAN CONNECTHUB'S, AND WHY
ConnectHub's deletion had to fix OTHER people's rows first (like counts,
follower counts, chats). In DevJourney everything a learner has is THEIRS
alone: every table points at users with ON DELETE CASCADE, and nobody
else's numbers include them. So the order is:

    1. their export files       files aren't rows: no cascade reaches them
    2. learning_events, notes   the two tables that grow without limit, deleted
                                in BATCHES of 5,000, each its own short transaction
    3. the user row             the CASCADE removes the rest (settings, progress,
                                bookmarks, goals, reviews, schedules, export rows)

Why batches for the big two? One DELETE of 200,000 rows is one long
transaction: it holds its locks to the end, writes all its WAL in one
burst (a replica falls behind) and, if it fails at row 199,999, undoes
everything. Batches keep each step short, and a crash just means the next
run continues where this one stopped (IDEMPOTENT: "delete what's left").

Editors' traces in the content history (audit log, reviews) aren't deleted:
those columns are ON DELETE SET NULL. The history stays; the name goes.
(Staff accounts can't use self-service deletion anyway: an admin first
changes their role, see account_service.py.)
"""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import delete, select, text

from app.core import clock
from app.models import DataExport, User
from app.services.account_service import deletion_job_id
from app.services.export_service import export_path

logger = logging.getLogger(__name__)

BATCH = 5000
RETRY_AFTER = timedelta(minutes=10)

BATCHED_DELETES = {
    # Phase 8: `user_id = :user_id` is written TWICE on purpose. Without it on
    # the outer DELETE, the planner matched the 5,000 ids against the whole
    # table (at 2M events: a hash join over a sequential scan of every
    # month). With it, the rows are first narrowed by the (user_id, ...)
    # index. Measured at 50M events (docs/PHASE_8_SUMMARY.md): 879 ms -> 42 ms
    # per batch, and the plain, unpartitioned table's old query took 875 ms.
    "learning events": "DELETE FROM learning_events WHERE user_id = :user_id AND (id, local_date) IN "
    "(SELECT id, local_date FROM learning_events WHERE user_id = :user_id LIMIT :batch)",
    "notes": "DELETE FROM notes WHERE user_id = :user_id AND id IN "
    "(SELECT id FROM notes WHERE user_id = :user_id LIMIT :batch)",
}


async def delete_account(ctx: dict, user_id: str) -> str:
    account_id = uuid.UUID(user_id)
    async with ctx["sessions"]() as db:
        user = await db.get(User, account_id)
        if user is None:
            return "already deleted"
        if not user.is_being_deleted:
            # A safety net: never delete an account its owner didn't ask to delete.
            logger.error("delete_account refused: %s has no deletion request", account_id)
            return "refused: no deletion request"

        files = 0
        for export_id in await db.scalars(select(DataExport.id).where(DataExport.user_id == account_id)):
            path = export_path(export_id)
            for candidate in (path, path.with_name(path.name + ".part")):
                if candidate.exists():
                    candidate.unlink()
                    files = files + 1

        counts = {}
        for name, sql in BATCHED_DELETES.items():
            total = 0
            while True:
                result = await db.execute(text(sql), {"user_id": account_id, "batch": BATCH})
                await db.commit()
                total = total + result.rowcount
                if result.rowcount < BATCH:
                    break
            counts[name] = total

        await db.execute(delete(User).where(User.id == account_id))
        await db.commit()
    summary = f"{counts['learning events']} learning events, {counts['notes']} notes, {files} export file(s)"
    logger.info("Account %s deleted: %s", account_id, summary)
    return summary


async def sweep_deletions(ctx: dict) -> str:
    """Accounts asked to be deleted 10+ minutes ago and still here: their job was lost or failed."""
    cutoff = clock.utc_now() - RETRY_AFTER
    async with ctx["sessions"]() as db:
        waiting = list(
            await db.scalars(
                select(User.id).where(User.deletion_requested_at.is_not(None), User.deletion_requested_at < cutoff)
            )
        )
    for account_id in waiting:
        await ctx["redis"].enqueue_job("delete_account", str(account_id), _job_id=deletion_job_id(account_id))
    return f"{len(waiting)} re-queued"
