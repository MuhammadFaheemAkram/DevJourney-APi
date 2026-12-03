"""
TRUSTING THE PHONE'S CLOCK (but not too much)

Every offline write carries the moment it happened ON THE PHONE:
`occurredAt` (progress, challenges) or `updatedAt` (notes). The server needs
that time, not its own: a topic completed on a plane on Tuesday must count
for Tuesday even if it reaches the server on Wednesday.

But a phone's clock can be wrong (set by hand, a dead battery reset it to
1970, a cheat trying to fake a streak). Two rules:

1. THE FUTURE IS CLAMPED TO NOW.
   A time after the server's "now" can't be true. We record it as now
   instead of refusing it: the action DID happen, just not "tomorrow".
   Refusing would leave the item stuck in the app's outbox forever.
   Clamping also protects last-write-wins: a phone whose clock is a year
   ahead would otherwise win every conflict for a year.

2. TOO OLD IS REFUSED (progress and challenges only).
   More than MAX_AGE in the past -> 422 OCCURRED_AT_TOO_OLD, and the app
   drops the item from its outbox. Those writes change your HISTORY
   (Phase 3 streaks are computed from it); letting a client write events
   into any past day would let anyone build a 365-day streak in one request.
   30 days is generous for real offline use (a long trip).
   Notes have no such limit: an old `updatedAt` only means "older than what
   the server has", and it simply loses the last-write-wins comparison.

Android analogy: like validating a Room migration's input, the server
decides which client data it can trust, and how far.
"""

from datetime import datetime, timedelta

from app.core.exceptions import BusinessRuleError

MAX_AGE = timedelta(days=30)


class OccurredAtTooOldError(BusinessRuleError):
    code = "OCCURRED_AT_TOO_OLD"


def clamp_to_now(value: datetime, now: datetime) -> datetime:
    """Rule 1: never record the future."""
    if value > now:
        return now
    return value


def accept_history_time(value: datetime, now: datetime) -> datetime:
    """Rules 1 and 2, for writes that become history (learning events)."""
    if value < now - MAX_AGE:
        raise OccurredAtTooOldError(
            f"occurredAt is more than {MAX_AGE.days} days in the past; this change can't be recorded."
        )
    return clamp_to_now(value, now)
