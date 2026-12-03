"""
Phase 8: what Schemathesis found (scripts/fuzz_api.py), kept as regular
tests so it can't come back. docs/PHASE_8_SUMMARY.md has the whole list.
"""

import uuid

from app.main import app
from tests.conftest import API


async def test_text_with_a_nul_character_is_a_422_not_a_500(user_client, published):
    # PostgreSQL's text can't store \u0000: before, the database error became a 500.
    response = await user_client.patch(f"{API}/me", json={"name": "Sara\u0000"})
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert "NUL" in response.json()["detail"]

    # Anywhere text reaches the database: a note, a query string.
    note = {"title": "x\u0000", "content": "...", "updatedAt": "2026-12-03T09:00:00Z"}
    assert (await user_client.put(f"{API}/me/notes/{uuid.uuid4()}", json=note)).status_code == 422
    # ...and the session still works afterwards (the failed transaction was rolled back).
    assert (await user_client.get(f"{API}/me")).status_code == 200


async def test_a_note_may_still_talk_about_nul(user_client):
    """The TEXT "\\u0000" (backslash, u, four zeros) is fine: only the real character isn't."""
    note = {"title": "C strings", "content": "They end with '\\u0000'.", "updatedAt": "2026-12-03T09:00:00Z"}
    assert (await user_client.put(f"{API}/me/notes/{uuid.uuid4()}", json=note)).status_code == 200


async def test_a_made_up_non_ascii_signature_is_a_422_not_a_500(client):
    url = f"{API}/exports/{uuid.uuid4()}/download"
    response = await client.get(url, params={"expires": 0, "signature": "é" * 64})
    assert response.status_code == 422
    response = await client.get(url, params={"expires": 0, "signature": "0" * 64})
    assert response.status_code == 403


async def test_405_lists_every_method_of_the_path(user_client):
    # GET /me and PATCH /me are two routes: Starlette used to say only "Allow: GET".
    response = await user_client.delete(f"{API}/me")
    assert response.status_code == 405
    assert response.headers["allow"] == "GET, HEAD, PATCH"


def test_the_schema_documents_the_real_error_body():
    schema = app.openapi()
    # FastAPI's default 422 body ({"detail": [...]}) is gone everywhere.
    assert "HTTPValidationError" not in schema["components"]["schemas"]
    note_put = schema["paths"]["/api/v1/me/notes/{note_id}"]["put"]["responses"]
    assert sorted(note_put) == ["200", "400", "401", "404", "422"]
    assert note_put["422"]["content"]["application/json"]["schema"] == {"$ref": "#/components/schemas/ErrorResponse"}
    assert sorted(schema["paths"]["/api/v1/auth/login"]["post"]["responses"]) == ["200", "400", "401", "422", "429"]
    # "Optional, never null": not sent = keep it; null isn't offered.
    reminder = schema["components"]["schemas"]["SettingsUpdate"]["properties"]["reminderEnabled"]
    assert reminder["type"] == "boolean"
    assert "anyOf" not in reminder


# ---------------------------------------------------------------- second run
async def test_ids_beyond_bigint_are_a_422_not_a_500(admin_client, client, published):
    # 2^63 doesn't fit PostgreSQL's BIGINT: asyncpg refused to send it (a 500).
    response = await admin_client.get(f"{API}/admin/audit", params={"before": 2**63})
    assert response.status_code == 422
    assert (await admin_client.get(f"{API}/admin/audit", params={"before": 2**63 - 1})).status_code == 200
    assert (await client.get(f"{API}/catalog/changes", params={"since": 2**63})).status_code == 422


async def test_an_empty_if_match_is_a_422(editor_client, published):
    response = await editor_client.delete(f"{API}/admin/draft/topic/android-room", headers={"If-Match": ""})
    assert response.status_code == 422


async def test_a_number_is_not_a_date_time(user_client, published):
    # Pydantic alone reads numbers as Unix time: 0 was 1970-01-01, 0.5 half a second after.
    note_url = f"{API}/me/notes/{uuid.uuid4()}"
    for updated_at in (0, 1764766800000, "1764766800", True):
        note = {"title": "t", "content": "c", "updatedAt": updated_at}
        response = await user_client.put(note_url, json=note)
        assert response.status_code == 422, updated_at
        assert "ISO-8601" in response.text
    # Query parameters arrive as text: "0.5" is refused too.
    for occurred_at in ("0.5", "7.5e-238", " 42 "):
        assert (await user_client.delete(note_url, params={"occurredAt": occurred_at})).status_code == 422, occurred_at
    progress = {"completed": True, "occurredAt": 1764766800}
    assert (await user_client.put(f"{API}/me/progress/topics/android-room", json=progress)).status_code == 422

    # ISO-8601 with an offset still works, in the body and in the query.
    note = {"title": "t", "content": "c", "updatedAt": "2026-12-03T09:00:00+05:00"}
    assert (await user_client.put(note_url, json=note)).status_code == 200
    assert (await user_client.delete(note_url, params={"occurredAt": "2026-12-03T10:00:00Z"})).status_code == 204


async def test_a_malformed_draft_is_a_422_even_with_a_stale_if_match(editor_client, published):
    """RFC 9110: a request that's wrong anyway is a 422, not a 412 about the ETag."""
    url = f"{API}/admin/draft/roadmap/android"
    roadmap = {
        "title": "Android Developer",
        "description": "Become a modern Android engineer with Kotlin, Compose, coroutines and Room.",
        "category": "MOBILE",
    }
    # position false: Pydantic read it as 0 before; and the old ETag was checked first.
    response = await editor_client.put(url, json={"data": roadmap, "position": False}, headers={"If-Match": '"v0"'})
    assert response.status_code == 422
    # Bad data with a stale ETag: still the 422 (the data), not the 412.
    response = await editor_client.put(url, json={"data": {"title": ""}}, headers={"If-Match": '"v0"'})
    assert response.status_code == 422
    # Good data with a stale ETag: the 412.
    response = await editor_client.put(url, json={"data": roadmap}, headers={"If-Match": '"v0"'})
    assert response.status_code == 412
