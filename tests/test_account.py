"""
PATCH /me and GET / PATCH /settings: the learner's account settings
(time zone, reminder, selected roadmap) and the null rules.
"""

from tests.conftest import API


async def test_update_my_name(user_client):
    response = await user_client.patch(f"{API}/me", json={"name": "  Sara A.  "})
    assert response.status_code == 200
    assert response.json()["name"] == "Sara A."
    assert (await user_client.get(f"{API}/me")).json()["name"] == "Sara A."


async def test_name_is_validated_and_email_cannot_change(user_client):
    assert (await user_client.patch(f"{API}/me", json={"name": "S"})).status_code == 422
    assert (await user_client.patch(f"{API}/me", json={"name": "Sara", "email": "x@example.com"})).status_code == 422


async def test_default_settings(user_client):
    response = await user_client.get(f"{API}/settings")
    assert response.status_code == 200
    assert response.json() == {
        "timeZone": "UTC",
        "reminderEnabled": False,
        "reminderTime": "09:00",
        "selectedRoadmapId": None,
        # Phase 7: on by default (the daily reminder stays opt-in).
        "streakReminderEnabled": True,
        "weeklyDigestEnabled": True,
    }


async def test_settings_need_a_login(client):
    assert (await client.get(f"{API}/settings")).status_code == 401


async def test_patch_changes_only_what_was_sent(user_client):
    response = await user_client.patch(f"{API}/settings", json={"reminderEnabled": True, "reminderTime": "20:30"})
    assert response.status_code == 200
    body = response.json()
    assert body["reminderEnabled"] is True
    assert body["reminderTime"] == "20:30"
    assert body["timeZone"] == "UTC"  # untouched

    response = await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    assert response.json()["timeZone"] == "Asia/Karachi"
    assert response.json()["reminderTime"] == "20:30"  # still there


async def test_bad_values_are_refused(user_client):
    for body in (
        {"timeZone": "Mars/Olympus"},
        {"reminderTime": "9:00"},
        {"reminderTime": "24:00"},
        {"reminderTime": "09:00:30"},
        {"theme": "DARK"},  # the theme is a device setting: not here
    ):
        response = await user_client.patch(f"{API}/settings", json=body)
        assert response.status_code == 422, body


async def test_null_is_refused_where_a_value_is_required(user_client):
    for field in ("timeZone", "reminderEnabled", "reminderTime"):
        response = await user_client.patch(f"{API}/settings", json={field: None})
        assert response.status_code == 422, field
        assert response.json()["errors"][0]["field"] == field


async def test_selected_roadmap_can_be_set_and_cleared(user_client, published):
    response = await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "ios"})
    assert response.status_code == 200
    assert response.json()["selectedRoadmapId"] == "ios"

    # Leaving it out keeps it; sending null clears it.
    assert (await user_client.patch(f"{API}/settings", json={"reminderEnabled": True})).json()["selectedRoadmapId"] == "ios"
    cleared = await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": None})
    assert cleared.json()["selectedRoadmapId"] is None


async def test_unknown_roadmap_is_a_business_rule_error(user_client, published):
    response = await user_client.patch(f"{API}/settings", json={"selectedRoadmapId": "cobol"})
    assert response.status_code == 422
    assert response.json()["code"] == "BUSINESS_RULE"
