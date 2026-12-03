"""
Demo data for trying the API and the apps.

    python -m scripts.seed_demo_data

  1. publishes the catalog (the same as scripts.import_content; a no-op if current)
  2. creates the demo learner, if missing:
       demo@devjourney.app  "Demo Learner"  time zone Asia/Karachi
       password: DEMO_USER_PASSWORD from .env

Phase 2 adds the demo learner's progress, notes and bookmarks (the apps'
demo state: a 7-day streak, two notes, ...), once those tables exist.
"""

import asyncio
import sys

from sqlalchemy import select

from app.core.config import PROJECT_ROOT, settings
from app.core.database import SessionLocal, engine
from app.core.security import hash_password
from app.domain.content import load_content
from app.models import User, UserSettings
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
            print(f"{DEMO_EMAIL} already exists.")
        else:
            user = User(email=DEMO_EMAIL, name=DEMO_NAME, hashed_password=await hash_password(settings.demo_user_password))
            session.add(user)
            await session.flush()
            session.add(UserSettings(user_id=user.id, time_zone=DEMO_TIME_ZONE, selected_roadmap_id="android"))
            await session.commit()
            print(f"Created {DEMO_EMAIL} (password: DEMO_USER_PASSWORD from .env).")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(seed())
