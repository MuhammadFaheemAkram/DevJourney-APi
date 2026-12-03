"""
Phase 7: "download my data" (POST /me/exports -> job -> signed link -> ZIP).
The ZIP is opened and read back; the link is tampered with and left to expire.
"""

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime

import yaml
from sqlalchemy import select, update

from app.core.config import settings
from app.jobs.export_jobs import cleanup_exports, sweep_exports
from app.models import DataExport, ExportStatus, Note, User
from app.services.export_service import export_path
from tests.conftest import API, TestSessionLocal


async def put_note(client, title: str, content: str, topic_id: str | None = None, note_id=None) -> str:
    note_id = note_id or uuid.uuid4()
    body = {"title": title, "content": content, "updatedAt": "2026-12-02T10:00:00Z"}
    if topic_id is not None:
        body["topicId"] = topic_id
    response = await client.put(f"{API}/me/notes/{note_id}", json=body)
    assert response.status_code == 200, response.text
    return str(note_id)


async def export_ready(client, recorded_jobs) -> dict:
    """Start an export, run the worker, return GET /me/exports/{id}."""
    response = await client.post(f"{API}/me/exports")
    assert response.status_code == 202, response.text
    await recorded_jobs.run_all()
    response = await client.get(f"{API}/me/exports/{response.json()['id']}")
    assert response.status_code == 200
    return response.json()


def relative(url: str) -> str:
    return url.removeprefix("http://test")


async def download(client, url: str):
    return await client.get(relative(url))


async def test_the_whole_flow(user_client, client, published, recorded_jobs):
    await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    await user_client.put(
        f"{API}/me/progress/topics/android-datastore", json={"completed": True, "occurredAt": "2026-12-03T09:00:00Z"}
    )
    note_id = await put_note(user_client, "Room: tips & tricks", "Use **Flow** for queries.\n\n- one\n- two", "android-datastore")

    response = await user_client.post(f"{API}/me/exports")
    assert response.status_code == 202
    started = response.json()
    assert started["status"] == "PENDING"
    assert started["downloadUrl"] is None
    assert response.headers["Location"] == f"{API}/me/exports/{started['id']}"
    assert recorded_jobs.names() == ["build_export"]

    await recorded_jobs.run_all()
    body = (await user_client.get(f"{API}/me/exports/{started['id']}")).json()
    assert body["status"] == "READY"
    assert body["notesCount"] == 1
    assert body["sizeBytes"] > 0
    assert body["expiresAt"] == "2026-12-04T12:00:30.000Z"  # a day after it was finished
    assert body["downloadUrlExpiresAt"] == "2026-12-03T12:15:30.000Z"  # the link: 15 minutes
    assert body["downloadUrl"].startswith(f"http://test{API}/exports/{started['id']}/download?expires=")

    # The download needs NO login (an anonymous client).
    response = await download(client, body["downloadUrl"])
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert response.headers["cache-control"] == "private, no-store"
    assert 'filename="devjourney-export-2026-12-03.zip"' in response.headers["content-disposition"]

    archive = zipfile.ZipFile(io.BytesIO(response.content))
    names = set(archive.namelist())
    assert {"README.txt", "account.json", "progress.json", "history.json", "challenges.json", "bookmarks.json",
            "goals.json", "reviews.json"} <= names
    account = json.loads(archive.read("account.json"))
    assert account["email"] == "sara@example.com"
    assert account["settings"]["timeZone"] == "Asia/Karachi"
    [progress] = json.loads(archive.read("progress.json"))
    assert progress["topicId"] == "android-datastore"
    assert progress["completedAt"] == "2026-12-03T09:00:00Z"
    [event] = json.loads(archive.read("history.json"))
    assert event["kind"] == "TOPIC_COMPLETED" and event["localDate"] == "2026-12-03"

    [note_file] = [name for name in names if name.startswith("notes/")]
    assert note_file == f"notes/2026-12-02-room-tips-tricks-{uuid.UUID(note_id).hex[:8]}.md"
    text = archive.read(note_file).decode()
    header, content = text.removeprefix("---\n").split("---\n", 1)
    meta = yaml.safe_load(header)
    assert meta["title"] == "Room: tips & tricks"  # the colon survives (YAML quoting)
    assert meta["topic"] == "android-datastore"
    assert content.strip() == "Use **Flow** for queries.\n\n- one\n- two"


async def test_one_export_in_flight_and_a_daily_limit(user_client, recorded_jobs, frozen_clock):
    first = (await user_client.post(f"{API}/me/exports")).json()
    again = (await user_client.post(f"{API}/me/exports")).json()
    assert again["id"] == first["id"]  # still running: the same one
    await recorded_jobs.run_all()

    for _ in range(2):
        assert (await user_client.post(f"{API}/me/exports")).status_code == 202
        await recorded_jobs.run_all()
    response = await user_client.post(f"{API}/me/exports")  # the 4th in 24 hours
    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) == 24 * 3600 + 1

    frozen_clock.set("2026-12-04T12:00:31Z")  # the first one is now 24 hours old
    assert (await user_client.post(f"{API}/me/exports")).status_code == 202


async def test_two_taps_at_the_same_moment_make_one_export(user_client, recorded_jobs, monkeypatch):
    """
    The race, forced: the second request's "anything in flight?" check runs
    BEFORE the first one commits, so it finds nothing (simulated: its first
    check answers None). Only the partial unique index can stop a second
    export now; the service then answers with the first one.
    (asyncio.gather of two POSTs passed even WITHOUT the index: the first
    request committed before the second one checked.)
    """
    from app.services.export_service import ExportService

    first = (await user_client.post(f"{API}/me/exports")).json()

    real_check = ExportService._in_flight
    calls = []

    async def check_too_early(self):
        calls.append(1)
        if len(calls) == 1:
            return None  # "nothing in flight yet"
        return await real_check(self)

    monkeypatch.setattr(ExportService, "_in_flight", check_too_early)
    response = await user_client.post(f"{API}/me/exports")
    assert response.status_code == 202
    assert response.json()["id"] == first["id"]
    async with TestSessionLocal() as session:
        assert len(list(await session.scalars(select(DataExport.id)))) == 1


async def test_the_link_is_the_permission(user_client, client, recorded_jobs, frozen_clock):
    body = await export_ready(user_client, recorded_jobs)
    url = body["downloadUrl"]

    # A changed signature, or a later expiry with the old signature: 403.
    tampered = url[:-1] + ("0" if url[-1] != "0" else "1")
    assert (await download(client, tampered)).status_code == 403
    later = url.replace("expires=", "expires=9")
    assert (await download(client, later)).status_code == 403

    # 15 minutes later, the link is gone (410), and a fresh one works.
    frozen_clock.set("2026-12-03T12:16:00Z")
    response = await download(client, url)
    assert response.status_code == 410
    assert response.json()["code"] == "GONE"
    fresh = (await user_client.get(f"{API}/me/exports/{body['id']}")).json()["downloadUrl"]
    assert (await download(client, fresh)).status_code == 200


async def test_someone_elses_export_is_not_found(user_client, other_client, recorded_jobs):
    body = await export_ready(user_client, recorded_jobs)
    assert (await other_client.get(f"{API}/me/exports/{body['id']}")).status_code == 404
    assert (await other_client.get(f"{API}/me/exports")).json() == []


async def test_only_my_live_notes_are_exported(user_client, other_client, recorded_jobs):
    await put_note(user_client, "Mine", "kept")
    deleted = await put_note(user_client, "Deleted", "gone")
    response = await user_client.request(
        "DELETE", f"{API}/me/notes/{deleted}", params={"occurredAt": "2026-12-03T10:00:00Z"}
    )
    assert response.status_code == 204, response.text
    await put_note(other_client, "Omar's", "not yours")

    body = await export_ready(user_client, recorded_jobs)
    assert body["notesCount"] == 1


async def test_many_notes_are_written_page_by_page(user_client, recorded_jobs):
    async with TestSessionLocal() as session:
        user_id = await session.scalar(select(User.id).where(User.email == "sara@example.com"))
        now = datetime(2026, 12, 1, tzinfo=UTC)
        for number in range(1203):  # 3 pages of 500 (the last one partial)
            session.add(
                Note(id=uuid.uuid4(), user_id=user_id, title=f"Note {number}", content="x", created_at=now, updated_at=now, received_at=now)
            )
        await session.commit()
    body = await export_ready(user_client, recorded_jobs)
    assert body["notesCount"] == 1203


async def test_a_lost_job_is_queued_again_and_a_crashed_one_retried(user_client, recorded_jobs, frozen_clock):
    started = (await user_client.post(f"{API}/me/exports")).json()
    recorded_jobs.forget()  # Redis lost it
    frozen_clock.set("2026-12-03T12:03:00Z")
    assert await sweep_exports(recorded_jobs.context()) == "1 re-queued, 0 failed"
    await recorded_jobs.run_all()
    assert (await user_client.get(f"{API}/me/exports/{started['id']}")).json()["status"] == "READY"

    # A worker that died mid-way: RUNNING for 15+ minutes -> PENDING again, up to 3 attempts.
    frozen_clock.set("2026-12-03T13:00:00Z")
    second = (await user_client.post(f"{API}/me/exports")).json()
    async with TestSessionLocal() as session:
        await session.execute(
            update(DataExport)
            .where(DataExport.id == uuid.UUID(second["id"]))
            .values(status=ExportStatus.RUNNING, attempts=3, started_at=datetime(2026, 12, 3, 13, 0, tzinfo=UTC))
        )
        await session.commit()
    frozen_clock.set("2026-12-03T13:20:00Z")
    assert await sweep_exports(recorded_jobs.context()) == "0 re-queued, 1 failed"
    failed = (await user_client.get(f"{API}/me/exports/{second['id']}")).json()
    assert failed["status"] == "FAILED"
    assert failed["error"].startswith("Something went wrong")


async def test_files_are_deleted_after_a_day(user_client, client, recorded_jobs, frozen_clock):
    body = await export_ready(user_client, recorded_jobs)
    path = export_path(uuid.UUID(body["id"]))
    assert path.exists()
    frozen_clock.set("2026-12-04T12:01:00Z")
    assert (await cleanup_exports(recorded_jobs.context())).startswith("1 expired")
    assert not path.exists()
    assert (await user_client.get(f"{API}/me/exports/{body['id']}")).json()["status"] == "EXPIRED"
    # Even a fresh-looking link can't bring it back.
    assert (await download(client, body["downloadUrl"])).status_code == 410


async def test_exports_never_land_in_the_project_folder():
    assert "devjourney-test-exports" in str(settings.export_dir)


async def test_search_answers_are_private(user_client, published):
    """Phase 6 gap, fixed in Phase 7: /search includes the learner's own notes."""
    response = await user_client.get(f"{API}/search", params={"q": "kotlin"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
