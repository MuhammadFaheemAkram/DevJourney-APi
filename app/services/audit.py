"""
THE AUDIT LOG (Phase 4): one helper, used by every CMS write.

    await record(db, actor_id, AuditAction.DRAFT_UPDATED, "topic", "android-room", before=..., after=...)

It only ADDS the row to the session: the caller's COMMIT writes it together
with the change it describes. Both happen, or neither does: the log can't
miss a change, and can't record one that rolled back. (Writing the log in
a separate transaction, or "after" the change, breaks exactly that.)

APPEND-ONLY: nothing in the code updates or deletes audit rows. A stricter
production setup also REVOKEs UPDATE/DELETE on the table from the app's
database user, so even a bug (or an attacker with the app's credentials)
can't rewrite history.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import request_id_var
from app.models import AuditAction, AuditLogEntry


def record(
    db: AsyncSession,
    actor_id: uuid.UUID | None,
    action: AuditAction,
    entity_kind: str | None = None,
    entity_id: str | None = None,
    before: dict | None = None,
    after: dict | None = None,
    details: dict | None = None,
) -> None:
    request_id = request_id_var.get()
    db.add(
        AuditLogEntry(
            actor_id=actor_id,
            action=action,
            entity_kind=entity_kind,
            entity_id=entity_id,
            before=before,
            after=after,
            details=details,
            request_id=None if request_id == "-" else request_id,  # "-" = not inside a request (the CLI)
        )
    )
