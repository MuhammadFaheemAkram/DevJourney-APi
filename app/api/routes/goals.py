"""
Your goals (under /api/v1, login required). The goal id is the UUID the app
generated when you created the goal.

    GET    /me/goals                  your goals, each with its CURRENT period's count
    PUT    /me/goals/{id}             create or update (last write wins by updatedAt)
    DELETE /me/goals/{id}             ?occurredAt=   soft delete
    PUT    /me/goals/{id}/progress    MANUAL goals only: {"count": 2, "occurredAt": "..."}

Periods start over by themselves (a new day/week/month reads as 0): there is
no reset job. TOPICS / CHALLENGES / MINUTES goals count your learning
automatically; completing a topic moves them with no extra call.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.deps import GoalServiceDep
from app.schemas.common import ClientDateTime
from app.schemas.insights import GoalProgressWrite, GoalResponse, GoalWrite

router = APIRouter(prefix="/me/goals", tags=["Goals"])


@router.get("", response_model=list[GoalResponse])
async def list_goals(service: GoalServiceDep):
    """Oldest first. `currentCount` is for the current period on your calendar (your time zone)."""
    return await service.list()


@router.put("/{goal_id}", response_model=GoalResponse)
async def put_goal(goal_id: uuid.UUID, body: GoalWrite, service: GoalServiceDep):
    """
    Create or update. A newer version on the server wins (the answer is the
    server's version, maybe deleted). **409** the id belongs to another account.
    """
    return await service.put(goal_id, body)


@router.delete("/{goal_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_goal(
    goal_id: uuid.UUID,
    service: GoalServiceDep,
    occurred_at: Annotated[ClientDateTime | None, Query(alias="occurredAt")] = None,
):
    """Soft delete. Always 204."""
    await service.delete(goal_id, occurred_at)


@router.put("/{goal_id}/progress", response_model=GoalResponse)
async def set_goal_progress(goal_id: uuid.UUID, body: GoalProgressWrite, service: GoalServiceDep):
    """
    The NEW count for the period `occurredAt` falls in (not "+1": safe to retry).
    Capped at the target.

    **404** unknown or deleted goal · **422** `BUSINESS_RULE` for an automatic
    goal, `OCCURRED_AT_TOO_OLD`.
    """
    return await service.set_progress(goal_id, body)
