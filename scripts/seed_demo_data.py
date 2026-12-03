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
     Goals arrive with Phase 3.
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
from app.models import ChallengeStatus, LearningEvent, User, UserSettings
from app.schemas.learning import ChallengeAttemptUpdate, NoteWrite, TopicProgressBatch
from app.services import BookmarkService, CatalogService, NoteService, ProgressService
from app.services.catalog_import import import_content

DEMO_EMAIL = "demo@devjourney.app"
DEMO_NAME = "Demo Learner"
DEMO_TIME_ZONE = "Asia/Karachi"


async def seed() -> None:
    if not settings.demo_user_password:
        print("Set DEMO_USER_PASSWORD in .env first.", file=sys.stderr)
        sys.exit(1)

    content = load_content(PROJECT_ROOT / "content")
    async with SessionLocal() as session:
        result = await import_content(session, content, note="Demo seed")
        print(f"Catalog: release {result.release} ({'published' if result.changed else 'already current'})")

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
        else:
            user = User(email=DEMO_EMAIL, name=DEMO_NAME, hashed_password=await hash_password(settings.demo_user_password))
            session.add(user)
            await session.flush()
            session.add(UserSettings(user_id=user.id, time_zone=DEMO_TIME_ZONE, selected_roadmap_id="android"))
            await session.commit()
            await seed_learning_state(session, user)
            print(f"Created {DEMO_EMAIL} (password: DEMO_USER_PASSWORD from .env) with a 7-day streak.")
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
