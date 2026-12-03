"""
Demo data for trying the API and the apps.

    python -m scripts.seed_demo_data

  1. publishes the catalog (the same as scripts.import_content; a no-op if current)
  2. creates the demo learner, if missing:
       demo@devjourney.app  "Demo Learner"  time zone Asia/Karachi
       password: DEMO_USER_PASSWORD from .env

  3. gives a NEW demo learner the apps' demo state (Phase 2), written
     through the real services, so the history matches the state:
       - a 7-day learning streak: Android topics completed on each of the
         last 7 days, in the learner's own time zone
       - 2 bookmarked topics, 1 bookmarked resource
       - 2 notes (one about a topic)
       - Two Sum in progress, with solution notes
  4. gives the demo learner 4 goals if it has none (Phase 3):
       - "1 topic a day"            DAILY   TOPICS      (done today)
       - "5 hours this week"        WEEKLY  MINUTES     (counted from the streak)
       - "2 challenges this month"  MONTHLY CHALLENGES  (0 so far)
       - "Read docs 3 times a week" WEEKLY  MANUAL      (1 so far)
  5. creates the CMS demo accounts, if missing (Phase 4), same password:
       editor@devjourney.app  "Demo Editor"  EDITOR  edits the draft, submits reviews
       admin@devjourney.app   "Demo Admin"   ADMIN   approves and publishes
     DEMO ONLY: a real server gets its first admin from scripts/set_role.py.

The catalog step follows scripts/import_content.py's rule: it leaves the
catalog alone while the CMS draft has unpublished edits.
"""

import asyncio
import sys
import uuid
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.core import clock
from app.core.config import PROJECT_ROOT, settings
from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.domain.content import load_content
from app.models import ChallengeStatus, Goal, GoalMode, GoalPeriod, LearningEvent, User, UserRole, UserSettings
from app.schemas.insights import GoalProgressWrite, GoalWrite
from app.schemas.learning import ChallengeAttemptUpdate, NoteWrite, TopicProgressBatch
from app.services import BookmarkService, CatalogService, GoalService, NoteService, ProgressService
from app.services.draft_service import DraftHasEditsError, publish_files
from app.services.reminder_service import sync_reminder_schedules

DEMO_EMAIL = "demo@devjourney.app"
DEMO_NAME = "Demo Learner"
DEMO_TIME_ZONE = "Asia/Karachi"
CMS_ACCOUNTS = (
    ("editor@devjourney.app", "Demo Editor", UserRole.EDITOR),
    ("admin@devjourney.app", "Demo Admin", UserRole.ADMIN),
)


async def seed_goals(session, user: User) -> None:
    await seed_goals_with(GoalService(session, user))  # copies user.id now (see seed_learning_state)


async def seed_goals_with(goals: GoalService) -> None:
    now = clock.utc_now()
    created = now - timedelta(days=7)
    specs = [
        ("1 topic a day", GoalPeriod.DAILY, GoalMode.TOPICS, 1),
        ("5 hours this week", GoalPeriod.WEEKLY, GoalMode.MINUTES, 300),
        ("2 challenges this month", GoalPeriod.MONTHLY, GoalMode.CHALLENGES, 2),
        ("Read docs 3 times a week", GoalPeriod.WEEKLY, GoalMode.MANUAL, 3),
    ]
    manual_id = None
    for index, (title, period, mode, target) in enumerate(specs):
        goal_id = uuid.uuid4()
        created = created + timedelta(minutes=index)  # distinct times: the list keeps this order
        await goals.put(
            goal_id,
            GoalWrite(title=title, period=period, mode=mode, target_count=target, created_at=created, updated_at=created),
        )
        if mode == GoalMode.MANUAL:
            manual_id = goal_id
    await goals.set_progress(manual_id, GoalProgressWrite(count=1, occurred_at=now - timedelta(hours=2)))


async def seed() -> None:
    if not settings.demo_user_password:
        print("Set DEMO_USER_PASSWORD in .env first.", file=sys.stderr)
        sys.exit(1)

    content = load_content(PROJECT_ROOT / "content")
    async with SessionLocal() as session:
        try:
            result = await publish_files(session, content, note="Demo seed")
            print(f"Catalog: release {result.release} ({'published' if result.changed else 'already current'})")
        except DraftHasEditsError:
            print("Catalog: left alone (the CMS draft has unpublished edits).")

    async with SessionLocal() as session:
        for email, name, role in CMS_ACCOUNTS:
            if (await session.scalars(select(User).where(User.email == email))).first() is None:
                account = User(
                    email=email, name=name, role=role, hashed_password=await hash_password(settings.demo_user_password)
                )
                session.add(account)
                await session.flush()
                account_settings = UserSettings(user_id=account.id, time_zone=DEMO_TIME_ZONE)
                session.add(account_settings)
                await session.flush()
                await sync_reminder_schedules(session, account_settings, clock.utc_now())  # Phase 7
                print(f"Created {email} ({role.value}).")
        await session.commit()

    async with SessionLocal() as session:
        existing = (await session.scalars(select(User).where(User.email == DEMO_EMAIL))).first()
        if existing is not None:
            # Created before Phase 2 (no history yet)? Give it the demo state once.
            has_history = await session.scalar(select(LearningEvent.id).where(LearningEvent.user_id == existing.id).limit(1))
            if has_history is None:
                await seed_learning_state(session, existing)
                print(f"{DEMO_EMAIL} already exists; added the demo learning state.")
            else:
                print(f"{DEMO_EMAIL} already exists.")
            # Created before Phase 3 (no goals yet)? Add them once.
            # refresh(): reload `existing`, which earlier ROLLBACKs may have expired.
            await session.refresh(existing)
            has_goals = await session.scalar(select(Goal.id).where(Goal.user_id == existing.id).limit(1))
            if has_goals is None:
                await seed_goals(session, existing)
                print("Added the demo goals.")
        else:
            user = User(email=DEMO_EMAIL, name=DEMO_NAME, hashed_password=await hash_password(settings.demo_user_password))
            session.add(user)
            await session.flush()
            # Phase 7: the demo learner has the daily reminder ON (09:00 Karachi),
            # so GET /me/reminders and the worker have something to show.
            demo_settings = UserSettings(
                user_id=user.id, time_zone=DEMO_TIME_ZONE, selected_roadmap_id="android", reminder_enabled=True
            )
            session.add(demo_settings)
            await session.flush()
            await sync_reminder_schedules(session, demo_settings, clock.utc_now())
            await session.commit()
            goals = GoalService(session, user)  # before the learning state's ROLLBACK expires `user`
            await seed_learning_state(session, user)
            await seed_goals_with(goals)
            print(f"Created {DEMO_EMAIL} (password: DEMO_USER_PASSWORD from .env) with a 7-day streak and 4 goals.")
    await engine.dispose()


async def seed_learning_state(session, user: User) -> None:
    # Build the services FIRST: they copy user.id. The snapshot below ends its
    # read with ROLLBACK, which expires `user`; reading user.id after that
    # would need a hidden query (MissingGreenlet).
    progress = ProgressService(session, user)
    bookmarks = BookmarkService(session, user)
    notes = NoteService(session, user)

    zone = ZoneInfo(DEMO_TIME_ZONE)
    now = clock.utc_now()
    today = now.astimezone(zone).date()

    snapshot = await CatalogService(session).snapshot()
    android_topics = []
    for section in snapshot.roadmaps_by_id["android"].sections:
        for topic in section.topics:
            android_topics.append(topic.id)

    # The streak: 6 days ago .. yesterday at 20:00 local time, plus today an hour ago.
    # Two topics on the first day, so 8 topics in all.
    items = []
    next_topic = 0
    for days_ago in range(6, 0, -1):
        moment = datetime.combine(today - timedelta(days=days_ago), time(20, 0), tzinfo=zone)
        count = 2 if days_ago == 6 else 1
        for _ in range(count):
            items.append({"topicId": android_topics[next_topic], "completed": True, "occurredAt": moment})
            next_topic = next_topic + 1
    items.append({"topicId": android_topics[next_topic], "completed": True, "occurredAt": now - timedelta(hours=1)})
    await progress.set_topics(TopicProgressBatch.model_validate({"items": items}))

    await bookmarks.add_topic(android_topics[next_topic + 1])
    await bookmarks.add_topic("be-pg-indexing")
    first_resource = snapshot.topics_by_id[android_topics[0]].resources
    if first_resource:
        await bookmarks.add_resource(first_resource[0].id)

    await notes.put(
        uuid.uuid4(),
        NoteWrite(
            title="Null safety cheat sheet",
            content="?. safe call, ?: elvis for defaults, !! only when a null is truly a bug.",
            topic_id=android_topics[0],
            updated_at=now - timedelta(days=6),
        ),
    )
    await notes.put(
        uuid.uuid4(),
        NoteWrite(
            title="Learning plan",
            content="Finish the Android roadmap this month, then Backend.",
            updated_at=now - timedelta(days=1),
        ),
    )

    await progress.set_challenge(
        "ch-two-sum",
        ChallengeAttemptUpdate(
            status=ChallengeStatus.IN_PROGRESS,
            solution_notes="Idea: one pass with a dict of value -> index.",
            occurred_at=now - timedelta(days=2),
        ),
    )


if __name__ == "__main__":
    asyncio.run(seed())
