"""
Shared test setup (pytest fixtures), carried over from ConnectHub.

  - a SEPARATE test database (TEST_DATABASE_URL), never your real data
  - tables created once from the models, emptied after every test
  - the app's get_db dependency swapped for one using the test database
  - httpx.AsyncClient sends requests straight into the app on the TEST's
    event loop, so tests can fire requests AT THE SAME TIME (asyncio.gather)
  - `frozen_clock`: every test runs at 2026-12-03 12:00:30 UTC unless it
    moves the clock (frozen_clock.set("...")); the rate limiter reads the
    same clock, so no test straddles the turn of a minute
  - the catalog snapshot cache is emptied before every test (each test
    publishes its own catalog into an empty database)

Clients:
  client          anonymous
  user_client     sara@example.com
  other_client    omar@example.com
  query_counter   counts SQL statements
  published       publishes the real content/ files as release 1

Phase 7 (background work, no Redis and no Firebase in the tests):
  recorded_jobs   (autouse) what the API queued; run_all() runs it against the test database
  push_sender     (autouse) a fake FCM: records messages, can play dead tokens / FCM down
  exports go to a temporary folder, never var/exports
"""

import asyncio
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import PROJECT_ROOT, settings

# Before the app is imported: never the developer's Redis database, Firebase or export folder.
settings.redis_url = "redis://localhost:6379/13"
settings.push_provider = "log"
settings.export_dir = Path(tempfile.mkdtemp(prefix="devjourney-test-exports-"))

import app.core.clock as clock_module  # noqa: E402
import app.core.push as push_module  # noqa: E402
import app.core.queue as queue_module  # noqa: E402
from app.core.database import create_db_engine, get_db  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.domain.content import Content, load_content  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Base, User, UserRole, UserSettings  # noqa: E402
from app.services.catalog_service import forget_snapshots  # noqa: E402

if settings.test_database_url is None:
    raise RuntimeError("Set TEST_DATABASE_URL in .env before running the tests.")

test_engine = create_db_engine(settings.test_database_url)
TestSessionLocal = async_sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

TEST_PASSWORD = "a-long-test-password"
_test_password_hash: str | None = None

API = "/api/v1"
CONTENT_DIR = PROJECT_ROOT / "content"

# Read and checked once per run (the files don't change during a test run).
_real_content: Content | None = None


def real_content() -> Content:
    global _real_content
    if _real_content is None:
        _real_content = load_content(CONTENT_DIR)
    return _real_content


async def shared_password_hash() -> str:
    global _test_password_hash
    if _test_password_hash is None:
        _test_password_hash = await hash_password(TEST_PASSWORD)
    return _test_password_hash


@pytest.fixture(scope="session", autouse=True)
async def create_test_tables():
    """Once per test run: fresh tables built from the models (sync DDL via run_sync)."""
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()


class FrozenClock:
    """Replaces app.core.clock.utc_now with a fixed instant that a test can move."""

    def __init__(self, instant: datetime):
        self.instant = instant

    def set(self, iso: str) -> None:
        self.instant = datetime.fromisoformat(iso)
        assert self.instant.tzinfo is not None, "give the instant an offset or Z"

    def now(self) -> datetime:
        return self.instant


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch) -> FrozenClock:
    """30 seconds into a minute: the rate limiter's window never flips during a test."""
    frozen = FrozenClock(datetime(2026, 12, 3, 12, 0, 30, tzinfo=UTC))
    monkeypatch.setattr(clock_module, "utc_now", frozen.now)
    return frozen


@pytest.fixture(autouse=True)
async def clean_tables():
    """Before every test: an empty snapshot cache. After: remove all rows."""
    forget_snapshots()
    yield
    async with test_engine.begin() as connection:
        await connection.execute(
            text(
                "TRUNCATE reminder_schedules, data_exports, search_documents, search_terms, topic_reviews, topic_prerequisites, audit_log, content_reviews, draft_entities, draft_workspace, goal_period_counts, goals, learning_events, topic_progress, topic_bookmarks, resource_bookmarks, notes, "
                "challenge_attempts, users, user_settings, refresh_tokens, devices, rate_limit_counters, "
                "catalog_releases, challenges, resources, topics, sections, roadmaps CASCADE"
            )
        )
    forget_snapshots()


class RecordedJobs:
    """
    Phase 7: what the API (and the jobs) queued during a test, instead of
    sending it to Redis. A test runs them when it wants (run_all), so it can
    look at the world BEFORE and AFTER the background work, deterministically.
    """

    def __init__(self):
        self.jobs: list[tuple[str, tuple, str | None]] = []
        self.job_ids: set[str] = set()

    async def enqueue(self, function: str, *args, job_id: str, defer_seconds: float = 0) -> bool:
        await self.enqueue_job(function, *args, _job_id=job_id)
        return True

    async def enqueue_job(self, function: str, *args, _job_id: str | None = None, _defer_by=None):
        """The arq-style method the jobs use. Like arq: a job id already queued is ignored."""
        if _job_id is not None:
            if _job_id in self.job_ids:
                return None
            self.job_ids.add(_job_id)
        self.jobs.append((function, args, _job_id))
        return object()

    def names(self) -> list[str]:
        names = []
        for function, _, _ in self.jobs:
            names.append(function)
        return names

    def forget(self) -> None:
        """Drop everything queued (as if Redis had lost it)."""
        self.jobs = []
        self.job_ids = set()

    async def run_all(self, push=None) -> list[str]:
        """Run every queued job (and any they queue) against the TEST database, oldest first."""
        from app.jobs import account_jobs, export_jobs, reminder_jobs

        ctx = {"sessions": TestSessionLocal, "redis": self, "push": push}
        results = []
        while self.jobs:
            function, args, job_id = self.jobs.pop(0)
            for module in (reminder_jobs, export_jobs, account_jobs):
                if hasattr(module, function):
                    results.append(await getattr(module, function)(ctx, *args))
                    break
            else:
                raise AssertionError(f"unknown job {function}")
        return results

    def context(self, push=None) -> dict:
        """The ctx a cron job gets (for calling one directly)."""
        return {"sessions": TestSessionLocal, "redis": self, "push": push}


@pytest.fixture(autouse=True)
def recorded_jobs(monkeypatch) -> RecordedJobs:
    recorder = RecordedJobs()
    monkeypatch.setattr(queue_module, "enqueue", recorder.enqueue)
    return recorder


class FakePushSender:
    """
    Phase 7: stands in for FCM. Records every message; `dead_tokens` answer
    UNREGISTERED, and `temporarily_down = True` makes every send a retryable failure.
    """

    def __init__(self):
        self.sent: list = []
        self.dead_tokens: set[str] = set()
        self.temporarily_down = False
        self.calls = 0

    async def send(self, messages):
        from app.core.push import PushResult

        self.calls = self.calls + 1
        results = []
        for message in messages:
            if message.token in self.dead_tokens:
                results.append(PushResult(token=message.token, ok=False, dead_token=True, error="UnregisteredError"))
            elif self.temporarily_down:
                results.append(PushResult(token=message.token, ok=False, retry=True, error="UnavailableError"))
            else:
                self.sent.append(message)
                results.append(PushResult(token=message.token, ok=True))
        return results

    def titles(self) -> list[str]:
        titles = []
        for message in self.sent:
            titles.append(message.title)
        return titles


@pytest.fixture(autouse=True)
def push_sender(monkeypatch) -> FakePushSender:
    """Every push in a test goes here (the API's test push and the jobs alike)."""
    import app.services.push_delivery as delivery_module

    sender = FakePushSender()
    monkeypatch.setattr(push_module, "_sender", sender)
    monkeypatch.setattr(delivery_module, "RETRY_DELAY_SECONDS", 0)
    return sender


async def override_get_db():
    """Same as app.core.database.get_db, but connected to the TEST database."""
    async with TestSessionLocal() as session:
        yield session


def make_client(headers: dict | None = None) -> AsyncClient:
    """
    Calls the app in memory. raise_app_exceptions=False: when the app crashes,
    give us the 500 response (as a real client would get).
    """
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    return AsyncClient(transport=transport, base_url="http://test", headers=headers)


@pytest.fixture
async def client():
    app.dependency_overrides[get_db] = override_get_db
    async with make_client() as test_client:
        yield test_client
    app.dependency_overrides.clear()


async def create_user(email: str, name: str = "Test User", role: UserRole = UserRole.LEARNER) -> User:
    """Insert a user AND their settings row directly, with TEST_PASSWORD."""
    async with TestSessionLocal() as session:
        user = User(email=email, name=name, hashed_password=await shared_password_hash(), role=role)
        session.add(user)
        await session.flush()
        session.add(UserSettings(user_id=user.id))
        await session.commit()
        return user


async def login(client: AsyncClient, email: str, installation_id: str | None = None) -> dict:
    """Log in through the API; returns the token response."""
    headers = {}
    if installation_id is not None:
        headers["X-Installation-ID"] = installation_id
    response = await client.post(
        f"{API}/auth/login", data={"username": email, "password": TEST_PASSWORD}, headers=headers
    )
    assert response.status_code == 200, response.text
    return response.json()


def bearer(tokens: dict) -> dict:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


@pytest.fixture
async def user_client(client):
    """Sara."""
    await create_user("sara@example.com", name="Sara Ahmed")
    tokens = await login(client, "sara@example.com")
    async with make_client(bearer(tokens)) as logged_in:
        yield logged_in


@pytest.fixture
async def other_client(client):
    """Omar, a second account."""
    await create_user("omar@example.com", name="Omar Khan")
    tokens = await login(client, "omar@example.com")
    async with make_client(bearer(tokens)) as logged_in:
        yield logged_in


async def role_client(client, email: str, name: str, role: UserRole):
    await create_user(email, name=name, role=role)
    tokens = await login(client, email)
    return make_client(bearer(tokens))


@pytest.fixture
async def editor_client(client):
    """Ed, an EDITOR (Phase 4)."""
    async with await role_client(client, "ed@example.com", "Ed Editor", UserRole.EDITOR) as logged_in:
        yield logged_in


@pytest.fixture
async def admin_client(client):
    """Ada, an ADMIN."""
    async with await role_client(client, "ada@example.com", "Ada Admin", UserRole.ADMIN) as logged_in:
        yield logged_in


@pytest.fixture
async def second_admin_client(client):
    """Ali, a second ADMIN (four eyes: someone else must approve Ada's submissions)."""
    async with await role_client(client, "ali@example.com", "Ali Admin", UserRole.ADMIN) as logged_in:
        yield logged_in


async def publish(content: Content | None = None, note: str | None = None):
    """Publish `content` (default: the real content/ files) into the test database."""
    from app.services.catalog_import import import_content

    if content is None:
        content = real_content()
    async with TestSessionLocal() as session:
        return await import_content(session, content, note=note)


@pytest.fixture
async def published():
    """The real catalog, published as release 1."""
    result = await publish()
    assert result.release == 1
    return result


async def warm_up_pool(connections: int) -> None:
    """
    Open `connections` connections AT THE SAME TIME (pg_sleep makes them
    overlap); the pool keeps them. Race tests need this: on a cold pool each
    request first spends ~30 ms opening a connection, which spreads
    "simultaneous" requests apart so they never actually collide
    (ConnectHub's Phase 1 and 3 lesson).
    """

    async def hold_one():
        async with TestSessionLocal() as session:
            await session.execute(text("SELECT pg_sleep(0.05)"))

    tasks = []
    for _ in range(connections):
        tasks.append(hold_one())
    await asyncio.gather(*tasks)


class QueryCounter:
    """Counts the SQL statements sent to the test database."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __call__(self, conn, cursor, statement, parameters, context, executemany):
        self.count = self.count + 1
        self.statements.append(statement)


@pytest.fixture
def query_counter():
    """
    Hooks SQLAlchemy's before_cursor_execute event on the test engine:

        query_counter.count = 0
        await client.get(...)
        assert query_counter.count == 1
    """
    from sqlalchemy import event

    counter = QueryCounter()
    event.listen(test_engine.sync_engine, "before_cursor_execute", counter)
    yield counter
    event.remove(test_engine.sync_engine, "before_cursor_execute", counter)


@pytest.fixture
async def db():
    """A session on the test database, for tests that look at rows directly."""
    async with TestSessionLocal() as session:
        yield session
