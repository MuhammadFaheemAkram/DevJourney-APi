"""
MIXED LOAD TEST (Phase 8): many learners using the app at once, through
nginx, against the Docker Compose stack (two API replicas, the worker).
Ported from ConnectHub's.

    docker compose up -d
    DB=postgresql+asyncpg://devjourney_api_user:<POSTGRES_PASSWORD>@127.0.0.1:5448/devjourney_db
    python -m scripts.load_mixed --db-url $DB --users 300 --duration 60

1. SEEDS (once; reused next time): N learners "load<n>@load.test" directly
   in the database, each with ~60 days of history (completions and reviews,
   so streaks, analytics and reviews have something to read). Access tokens
   are made with JWT_SECRET_KEY (no 300 logins: those would test Argon2 and
   the login limit, not the app).
2. RUNS each learner as a loop with ~1 s of "reading time" between actions:
        22%  GET /me/dashboard               12%  GET /catalog (If-None-Match, like the apps)
        10%  GET /me/roadmaps/{id}           15%  PUT /me/progress/topics/{id}
         8%  GET /me/next                     7%  PUT /me/notes/{uuid}
         8%  GET /search?q=                   8%  GET /me/analytics?range=LAST_7_DAYS
         5%  GET /me/reviews/due              5%  GET /topics/{id} (public)
3. PRINTS per action: count, p50 / p95 / p99, server errors, 429s; and
   where the public catalog answers came from (nginx's X-Cache-Status).

--restart-at 25 stops ONE API replica 25 s in and starts it again (a rolling
deploy): the numbers then show what learners notice.
"""

import argparse
import asyncio
import random
import subprocess
import time
import uuid
from collections import defaultdict
from datetime import UTC, datetime

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.security import create_access_token, hash_password

WORDS = ["kotlin", "coroutines", "compose", "swiftui", "postgres", "index", "cache", "room", "flow", "testing", "rag"]
MIX = [
    ("dashboard", 22),
    ("catalog", 12),
    ("my_roadmap", 10),
    ("complete", 15),
    ("next", 8),
    ("note", 7),
    ("search", 8),
    ("analytics", 8),
    ("reviews", 5),
    ("topic", 5),
]

# ~60 days of history per learner: every other day or so, one or two topics.
HISTORY_SQL = """
WITH catalog AS (SELECT array_agg(id) AS topic_ids FROM topics WHERE retired_in_release IS NULL)
INSERT INTO learning_events (user_id, kind, topic_id, occurred_at, local_date)
SELECT u.id,
       (CASE WHEN random() < 0.8 THEN 'TOPIC_COMPLETED' ELSE 'TOPIC_REVIEWED' END)::learning_event_kind,
       catalog.topic_ids[1 + floor(random() * cardinality(catalog.topic_ids))::int],
       day + interval '18 hours',
       day::date
FROM users u
CROSS JOIN catalog
CROSS JOIN generate_series(current_date - 60, current_date - 1, interval '1 day') AS day
WHERE u.email LIKE 'load%@load.test' AND random() < 0.55
"""


# ------------------------------------------------------------------ seeding
async def seed(db_url: str, count: int) -> tuple[list[str], list[str], list[str]]:
    engine = create_async_engine(db_url)
    async with engine.begin() as connection:
        topics = list((await connection.execute(text("SELECT id FROM topics WHERE retired_in_release IS NULL ORDER BY id"))).scalars())
        roadmaps = list((await connection.execute(text("SELECT id FROM roadmaps WHERE retired_in_release IS NULL ORDER BY id"))).scalars())
        existing = list(
            (await connection.execute(text("SELECT id FROM users WHERE email LIKE 'load%@load.test' ORDER BY email"))).scalars()
        )
        if len(existing) < count:
            print(f"seeding {count} learners ...", flush=True)
            password_hash = await hash_password(uuid.uuid4().hex)  # nobody logs in as them
            await connection.execute(
                text(
                    "INSERT INTO users (id, email, name, hashed_password) VALUES (:id, :email, :name, :hash) "
                    "ON CONFLICT DO NOTHING"
                ),
                [
                    {"id": uuid.uuid4(), "email": f"load{n}@load.test", "name": f"Load Learner {n}", "hash": password_hash}
                    for n in range(count)
                ],
            )
            await connection.execute(
                text(
                    "INSERT INTO user_settings (user_id, time_zone) SELECT id, 'Asia/Karachi' FROM users "
                    "WHERE email LIKE 'load%@load.test' ON CONFLICT DO NOTHING"
                )
            )
            await connection.execute(text("DELETE FROM learning_events WHERE user_id IN (SELECT id FROM users WHERE email LIKE 'load%@load.test')"))
            await connection.execute(text(HISTORY_SQL))
            await connection.execute(text("ANALYZE learning_events"))
            existing = list(
                (await connection.execute(text("SELECT id FROM users WHERE email LIKE 'load%@load.test' ORDER BY email"))).scalars()
            )
    await engine.dispose()
    return [str(user_id) for user_id in existing[:count]], topics, roadmaps


# ------------------------------------------------------------------ measuring
class Stats:
    def __init__(self):
        self.times = defaultdict(list)
        self.server_errors = defaultdict(int)
        self.limited = defaultdict(int)
        self.network_errors = defaultdict(int)
        self.network_error_kinds = defaultdict(int)  # "ReadTimeout": 3 -> what kind of failure
        self.timeline = defaultdict(list)  # 5-second bucket -> latencies: WHEN it got slow
        self.started = time.perf_counter()
        self.cache_status = defaultdict(int)  # nginx's X-Cache-Status for the public reads
        self.not_modified = 0

    def report(self, seconds: float) -> None:
        total = sum(len(values) for values in self.times.values())
        print(f"\n{total} HTTP requests in {seconds:.0f} s = {total / seconds:.0f} per second")
        print(f"{'action':<14}{'count':>7}{'p50 ms':>9}{'p95 ms':>9}{'p99 ms':>9}{'5xx':>6}{'429':>6}{'net':>6}")
        for action, _ in MIX:
            values = sorted(self.times[action])
            if not values:
                continue
            print(
                f"{action:<14}{len(values):>7}{_pct(values, 0.5):>9.1f}{_pct(values, 0.95):>9.1f}{_pct(values, 0.99):>9.1f}"
                f"{self.server_errors[action]:>6}{self.limited[action]:>6}{self.network_errors[action]:>6}"
            )
        print(f"\npublic reads by nginx cache status: {dict(self.cache_status)}; catalog 304s: {self.not_modified}")
        if self.network_error_kinds:
            print(f"network errors by kind: {dict(self.network_error_kinds)}")
        print("\ntimeline (all actions):  second   requests   p50 ms   p95 ms")
        for bucket in sorted(self.timeline):
            values = sorted(self.timeline[bucket])
            print(f"{'':>24}{bucket * 5:>4}-{bucket * 5 + 5:<4}{len(values):>8}{_pct(values, 0.5):>9.1f}{_pct(values, 0.95):>9.1f}")


def _pct(values, share):
    return values[min(len(values) - 1, int(len(values) * share))]


# ------------------------------------------------------------------ learners
async def learner(base: str, user_id: str, topics: list[str], roadmaps: list[str], stats: Stats, stop_at: float) -> None:
    headers = {"Authorization": f"Bearer {create_access_token(uuid.UUID(user_id))}"}
    actions = [name for name, weight in MIX for _ in range(weight)]
    state = {"etag": None, "completed": set(), "notes": []}
    async with httpx.AsyncClient(base_url=base + "/api/v1", headers=headers, timeout=10) as http:
        await asyncio.sleep(random.random() * 2)  # don't all start in the same millisecond
        while time.perf_counter() < stop_at:
            action = random.choice(actions)
            started = time.perf_counter()
            try:
                response = await _do(http, action, topics, roadmaps, state)
            except httpx.HTTPError as error:
                stats.network_errors[action] += 1
                stats.network_error_kinds[type(error).__name__] += 1
                await asyncio.sleep(1)
                continue
            elapsed_ms = (time.perf_counter() - started) * 1000
            stats.times[action].append(elapsed_ms)
            stats.timeline[int((started - stats.started) // 5)].append(elapsed_ms)
            if response.status_code >= 500:
                stats.server_errors[action] += 1
            elif response.status_code == 429:
                stats.limited[action] += 1
            cache = response.headers.get("X-Cache-Status")
            if cache is not None:
                stats.cache_status[cache] += 1
            if action == "catalog":
                if response.status_code == 304:
                    stats.not_modified += 1
                elif response.status_code == 200:
                    state["etag"] = response.headers.get("ETag")
            await asyncio.sleep(random.uniform(0.5, 1.5))


async def _do(http: httpx.AsyncClient, action: str, topics, roadmaps, state) -> httpx.Response:
    now = datetime.now(UTC).isoformat()
    if action == "dashboard":
        return await http.get("/me/dashboard")
    if action == "catalog":
        # Like the apps: "has the catalog changed since my copy?"
        headers = {"If-None-Match": state["etag"]} if state["etag"] else {}
        return await http.get("/catalog", headers=headers)
    if action == "my_roadmap":
        return await http.get(f"/me/roadmaps/{random.choice(roadmaps)}")
    if action == "complete":
        topic_id = random.choice(topics)
        completed = topic_id not in state["completed"]
        if completed:
            state["completed"].add(topic_id)
        else:
            state["completed"].discard(topic_id)
        return await http.put(f"/me/progress/topics/{topic_id}", json={"completed": completed, "occurredAt": now})
    if action == "next":
        return await http.get("/me/next")
    if action == "note":
        if not state["notes"] or random.random() < 0.3:
            state["notes"].append(str(uuid.uuid4()))
        note_id = random.choice(state["notes"])
        body = {"title": f"About {random.choice(WORDS)}", "content": " ".join(random.choices(WORDS, k=40)), "updatedAt": now}
        return await http.put(f"/me/notes/{note_id}", json=body)
    if action == "search":
        return await http.get("/search", params={"q": random.choice(WORDS)})
    if action == "analytics":
        return await http.get("/me/analytics", params={"range": "LAST_7_DAYS"})
    if action == "reviews":
        return await http.get("/me/reviews/due")
    return await http.get(f"/topics/{random.choice(topics)}")


async def restart_one_replica(after: float) -> None:
    await asyncio.sleep(after)
    name = subprocess.run(["docker", "compose", "ps", "-q", "api"], capture_output=True, text=True).stdout.split()[0]
    print(f"\n[{after:.0f} s] stopping one API replica ({name[:12]}) ...", flush=True)
    started = time.perf_counter()
    await asyncio.to_thread(subprocess.run, ["docker", "stop", name], capture_output=True)
    print(f"[stopped in {time.perf_counter() - started:.1f} s] starting it again ...", flush=True)
    await asyncio.to_thread(subprocess.run, ["docker", "start", name], capture_output=True)
    print("[started]", flush=True)


async def main(arguments) -> None:
    users, topics, roadmaps = await seed(arguments.db_url, arguments.users)
    stats = Stats()
    stop_at = time.perf_counter() + arguments.duration
    tasks = [learner(arguments.base, user, topics, roadmaps, stats, stop_at) for user in users]
    if arguments.restart_at:
        tasks.append(restart_one_replica(arguments.restart_at))
    started = time.perf_counter()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    failures = [result for result in results if isinstance(result, Exception)]
    stats.report(time.perf_counter() - started)
    if failures:
        print(f"\n{len(failures)} simulated learners stopped with an error, e.g. {failures[0]!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://localhost:8088")
    parser.add_argument("--db-url", required=True)
    parser.add_argument("--users", type=int, default=300)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--restart-at", type=float, default=0)
    asyncio.run(main(parser.parse_args()))
