"""
THE LEARNING GRAPH FOR ONE LEARNER (Phase 5):

    GET /me/roadmaps/{id}/path   the roadmap as one ordered list, each topic DONE / READY / LOCKED
    GET /me/next                 "what should I learn next?": ranked, each with its reasons

Everything here is computed in Python from two things already in hand:
the catalog snapshot (topics, prerequisite edges, the path order; built
once per release) and my completed topic ids (one query). No graph query
runs per request.

HOW /me/next RANKS (only READY topics: every prerequisite done)
------------------------------------------------------------------
    +40  ACTIVE_ROADMAP    in the roadmap you're working on (the dashboard's rule)
    +25  NEXT_IN_PATH      the first READY topic of its roadmap's path
    +15  STARTED_ROADMAP   in another roadmap you've started
    +5 per topic it unlocks (not done yet), at most +15     UNLOCKS_TOPICS
    +10  FITS_GOAL         an open goal this period, and the topic fits it:
                             TOPICS goal  -> a quick one (30 minutes or less)
                             MINUTES goal -> no longer than the minutes still needed
    ties: the catalog path order (earlier roadmap, earlier topic)

WHY POINTS AND REASONS, NOT A CLEVER MODEL?
Every number above is a product decision you can read, test and change in
one line, and `reasons` lets the app say WHY ("Next in Android", "Unlocks 3
topics"). A recommendation the learner can't understand isn't trusted.
The AI track (NoteMind) can learn weights later; the reasons stay.
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import clock
from app.domain.graph import topic_states
from app.domain.periods import local_today
from app.models import GoalMode, TopicState, User, UserSettings
from app.schemas.catalog import TopicRef
from app.schemas.graph import NextResponse, PathTopic, Recommendation, RecommendationReason, RoadmapPathResponse
from app.schemas.insights import GoalResponse
from app.services.catalog_service import CatalogService, CatalogSnapshot, find_roadmap
from app.services.goal_service import GoalService
from app.services.insights_service import choose_active_roadmap
from app.services.learner_view_service import count_done, my_topic_state, recommended_topic
from app.services.spaced_review_service import count_due_reviews

ACTIVE_ROADMAP_POINTS = 40
NEXT_IN_PATH_POINTS = 25
STARTED_ROADMAP_POINTS = 15
POINTS_PER_UNLOCK = 5
MAX_UNLOCK_POINTS = 15
FITS_GOAL_POINTS = 10
QUICK_TOPIC_MINUTES = 30  # "a quick one" for a TOPICS goal

DEFAULT_NEXT_LIMIT = 5
MAX_NEXT_LIMIT = 20


def topic_ref(snapshot: CatalogSnapshot, topic_id: str) -> TopicRef:
    topic = snapshot.topics_by_id[topic_id]
    return TopicRef(id=topic.id, title=topic.title, roadmap_id=topic.roadmap_id)


def fits_open_goal(minutes: int, goals: list[GoalResponse]) -> bool:
    """The FITS_GOAL rule in the module docstring."""
    for goal in goals:
        if goal.is_completed or goal.deleted_at is not None:
            continue
        if goal.mode == GoalMode.TOPICS and minutes <= QUICK_TOPIC_MINUTES:
            return True
        if goal.mode == GoalMode.MINUTES and minutes <= goal.target_count - goal.current_count:
            return True
    return False


class RecommendationService:
    def __init__(self, db: AsyncSession, user: User):
        self.db = db
        self.user_id: uuid.UUID = user.id  # see ProgressService.__init__
        self.goals = GoalService(db, user)  # built now, while `user` is still loaded

    async def path(self, roadmap_id: str) -> RoadmapPathResponse:
        snapshot = await CatalogService(self.db).snapshot()
        roadmap = find_roadmap(snapshot, roadmap_id)  # 404 before any personal query
        completed, _bookmarked = await my_topic_state(self.db, self.user_id)

        roadmap_path = snapshot.path_by_roadmap.get(roadmap.id, [])
        statuses = topic_states(roadmap_path, snapshot.prerequisites, completed)
        topics = []
        counts = {TopicState.DONE: 0, TopicState.READY: 0, TopicState.LOCKED: 0}
        for position, topic_id in enumerate(roadmap_path, start=1):
            topic = snapshot.topics_by_id[topic_id]
            status = statuses[topic_id]
            counts[status.state] = counts[status.state] + 1
            locked_by = []
            for prerequisite_id in status.locked_by:
                locked_by.append(topic_ref(snapshot, prerequisite_id))
            topics.append(
                PathTopic(
                    position=position,
                    id=topic.id,
                    title=topic.title,
                    section_id=topic.section_id,
                    section_title=topic.section_title,
                    difficulty=topic.difficulty,
                    estimated_minutes=topic.estimated_minutes,
                    state=status.state,
                    locked_by=locked_by,
                )
            )
        return RoadmapPathResponse(
            roadmap_id=roadmap.id,
            title=roadmap.title,
            done_count=counts[TopicState.DONE],
            ready_count=counts[TopicState.READY],
            locked_count=counts[TopicState.LOCKED],
            topics=topics,
        )

    async def next(self, limit: int = DEFAULT_NEXT_LIMIT) -> NextResponse:
        snapshot = await CatalogService(self.db).snapshot()
        settings_row = await self.db.get_one(UserSettings, self.user_id)
        today = local_today(clock.utc_now(), settings_row.time_zone)
        completed, _bookmarked = await my_topic_state(self.db, self.user_id)
        goals = await self.goals.list()

        active_id = None
        choice = choose_active_roadmap(snapshot, completed, settings_row.selected_roadmap_id)
        if choice is not None:
            active_id = choice[0].id
        started = set()
        for roadmap in snapshot.roadmaps:
            if count_done(roadmap, completed) > 0:
                started.add(roadmap.id)

        statuses = topic_states(snapshot.path, snapshot.prerequisites, completed)
        first_ready = set()  # the first READY topic of each roadmap's path
        for roadmap_path in snapshot.path_by_roadmap.values():
            for topic_id in roadmap_path:
                if statuses[topic_id].state == TopicState.READY:
                    first_ready.add(topic_id)
                    break

        ranked = []
        for topic_id in snapshot.path:  # path order: the tie-break, thanks to a stable sort below
            if statuses[topic_id].state != TopicState.READY:
                continue
            topic = snapshot.topics_by_id[topic_id]
            score = 0
            reasons = []
            if topic.roadmap_id == active_id:
                score = score + ACTIVE_ROADMAP_POINTS
                reasons.append(RecommendationReason.ACTIVE_ROADMAP)
            elif topic.roadmap_id in started:
                score = score + STARTED_ROADMAP_POINTS
                reasons.append(RecommendationReason.STARTED_ROADMAP)
            if topic_id in first_ready:
                score = score + NEXT_IN_PATH_POINTS
                reasons.append(RecommendationReason.NEXT_IN_PATH)
            unlocks = 0
            for dependent_id in snapshot.dependents.get(topic_id, []):
                if dependent_id not in completed:
                    unlocks = unlocks + 1
            if unlocks > 0:
                score = score + min(unlocks * POINTS_PER_UNLOCK, MAX_UNLOCK_POINTS)
                reasons.append(RecommendationReason.UNLOCKS_TOPICS)
            if fits_open_goal(topic.estimated_minutes, goals):
                score = score + FITS_GOAL_POINTS
                reasons.append(RecommendationReason.FITS_GOAL)
            ranked.append(
                Recommendation(topic=recommended_topic(topic), score=score, reasons=reasons, unlocks_count=unlocks)
            )

        # sorted() is STABLE: equal scores keep the path order they came in.
        ranked = sorted(ranked, key=lambda item: item.score, reverse=True)
        return NextResponse(
            items=ranked[:limit],
            reviews_due=await count_due_reviews(self.db, self.user_id, today),
        )
