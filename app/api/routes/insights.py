"""
Summaries of your learning (under /api/v1, login required):

    GET /me/dashboard                 the Dashboard screen in one call
    GET /me/analytics?range=WEEK      WEEK | MONTH | LAST_7_DAYS | LAST_30_DAYS

Days are YOUR calendar days (your time zone from /settings), and a streak
day is a day you completed a topic or challenge, or did a spaced review.
"""

from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import InsightsServiceDep
from app.schemas.insights import AnalyticsRange, AnalyticsResponse, DashboardResponse

router = APIRouter(prefix="/me", tags=["Insights"])


@router.get("/dashboard", response_model=DashboardResponse)
async def read_dashboard(service: InsightsServiceDep):
    """
    Streak (with today's grace), today's count, overall completion, the
    active roadmap and its next topic, 3 recent notes, 3 open challenges,
    and how many goals are done this period.
    """
    return await service.dashboard()


@router.get("/analytics", response_model=AnalyticsResponse)
async def read_analytics(
    service: InsightsServiceDep,
    range_: Annotated[AnalyticsRange, Query(alias="range")] = AnalyticsRange.LAST_7_DAYS,
):
    """
    One entry per day (zeros included) plus totals. WEEK and MONTH are
    calendar ranges (Monday..Sunday, 1st..last); LAST_7_DAYS / LAST_30_DAYS end today.
    """
    return await service.analytics(range_)
