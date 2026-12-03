"""
Phase 7: POST /me/deletion. The account is gone for its owner at once; the
job removes the data, and nobody else's data is touched.
"""

import uuid

from sqlalchemy import func, select

from app.jobs.account_jobs import delete_account, sweep_deletions
from app.models import DataExport, Device, LearningEvent, Note, ReminderSchedule, User
from app.services.export_service import export_path
from tests.conftest import API, TEST_PASSWORD, TestSessionLocal, bearer, create_user, login, make_client


async def count(model, email: str | None = None) -> int:
    async with TestSessionLocal() as session:
        statement = select(func.count()).select_from(model)
        if email is not None:
            statement = statement.join(User, User.id == model.user_id).where(User.email == email)
        return await session.scalar(statement)


async def user_id_of(email: str):
    async with TestSessionLocal() as session:
        return await session.scalar(select(User.id).where(User.email == email))


async def learn_a_little(client) -> None:
    """A device, a completed topic, two notes, an export file: something to delete."""
    await client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    await client.put(
        f"{API}/me/devices/{uuid.uuid4()}", json={"platform": "ANDROID", "pushToken": "fcm-registration-token-phone"}
    )
    await client.put(
        f"{API}/me/progress/topics/android-datastore", json={"completed": True, "occurredAt": "2026-12-03T09:00:00Z"}
    )
    for title in ("One", "Two"):
        body = {"title": title, "content": "...", "updatedAt": "2026-12-03T09:00:00Z"}
        await client.put(f"{API}/me/notes/{uuid.uuid4()}", json=body)


async def test_wrong_password_and_staff_are_refused(user_client, editor_client):
    response = await user_client.post(f"{API}/me/deletion", json={"password": "not-it"})
    assert response.status_code == 422
    assert response.json()["code"] == "WRONG_PASSWORD"

    response = await editor_client.post(f"{API}/me/deletion", json={"password": TEST_PASSWORD})
    assert response.status_code == 409
    assert response.json()["code"] == "STAFF_ACCOUNT"


async def test_deletion(client, published, recorded_jobs):
    await create_user("sara@example.com")
    tokens = await login(client, "sara@example.com")
    sara = make_client(bearer(tokens))
    await learn_a_little(sara)
    response = await sara.post(f"{API}/me/exports")
    await recorded_jobs.run_all()
    export_file = export_path(uuid.UUID(response.json()["id"]))
    assert export_file.exists()

    # Omar's data must survive Sara's deletion.
    await create_user("omar@example.com")
    omar = make_client(bearer(await login(client, "omar@example.com")))
    await learn_a_little(omar)

    response = await sara.post(f"{API}/me/deletion", json={"password": TEST_PASSWORD})
    assert response.status_code == 202
    assert response.json()["status"] == "DELETING"
    assert recorded_jobs.names() == ["delete_account"]

    # Gone FOR HER right away, before the job runs:
    response = await sara.get(f"{API}/me")
    assert response.status_code == 401  # the access token she still holds
    assert response.json()["detail"] == "This account has been deleted."
    assert (await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})).status_code == 401
    response = await client.post(f"{API}/auth/login", data={"username": "sara@example.com", "password": TEST_PASSWORD})
    assert response.status_code == 401
    assert await count(Device, "sara@example.com") == 0  # no reminder can reach her phone
    assert await count(ReminderSchedule, "sara@example.com") == 0

    await recorded_jobs.run_all()
    assert await user_id_of("sara@example.com") is None
    assert not export_file.exists()
    assert await count(Note, "omar@example.com") == 2
    assert await count(LearningEvent, "omar@example.com") == 1
    assert await count(Device, "omar@example.com") == 1
    async with TestSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(Note)) == 2
        assert await session.scalar(select(func.count()).select_from(DataExport)) == 0

    # The email is free again.
    response = await client.post(
        f"{API}/auth/register", json={"email": "sara@example.com", "name": "Sara", "password": "a-long-password-1"}
    )
    assert response.status_code == 201
    await sara.aclose()
    await omar.aclose()


async def test_a_lost_deletion_job_is_queued_again(user_client, recorded_jobs, frozen_clock):
    await user_client.post(f"{API}/me/deletion", json={"password": TEST_PASSWORD})
    recorded_jobs.forget()
    frozen_clock.set("2026-12-03T12:05:00Z")
    assert await sweep_deletions(recorded_jobs.context()) == "0 re-queued"  # too early
    frozen_clock.set("2026-12-03T12:11:00Z")
    assert await sweep_deletions(recorded_jobs.context()) == "1 re-queued"
    await recorded_jobs.run_all()
    assert await user_id_of("sara@example.com") is None


async def test_the_job_never_deletes_an_account_that_did_not_ask(user_client, recorded_jobs):
    user_id = await user_id_of("sara@example.com")
    assert await delete_account(recorded_jobs.context(), str(user_id)) == "refused: no deletion request"
    assert await user_id_of("sara@example.com") is not None
    assert await delete_account(recorded_jobs.context(), str(uuid.uuid4())) == "already deleted"
