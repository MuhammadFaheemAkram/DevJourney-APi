"""
Goals: calendar periods, lazy rollover (no reset job), automatic counts from
the history, manual counts per period, last write wins.
(The clock is frozen at Thursday 2026-12-03 12:00:30 UTC; the week started Monday Nov 30.)
"""

import uuid
from datetime import date

from app.domain.periods import period_bounds
from app.models import GoalPeriod
from tests.conftest import API


async def put_goal(client, period="DAILY", mode="TOPICS", target=1, goal_id=None, updated_at="2026-12-01T08:00:00Z", **extra):
    goal_id = goal_id or str(uuid.uuid4())
    body = {"title": "My goal", "period": period, "mode": mode, "targetCount": target, "updatedAt": updated_at}
    body.update(extra)
    response = await client.put(f"{API}/me/goals/{goal_id}", json=body)
    return goal_id, response


async def complete(client, topic_id, at):
    response = await client.put(f"{API}/me/progress/topics/{topic_id}", json={"completed": True, "occurredAt": at})
    assert response.status_code == 200, response.text


async def goals_by_id(client) -> dict:
    result = {}
    for goal in (await client.get(f"{API}/me/goals")).json():
        result[goal["id"]] = goal
    return result


# ------------------------------------------------------------ period math (pure)


def test_period_bounds_are_half_open():
    thursday = date(2026, 12, 3)
    assert period_bounds(GoalPeriod.DAILY, thursday) == (date(2026, 12, 3), date(2026, 12, 4))
    assert period_bounds(GoalPeriod.WEEKLY, thursday) == (date(2026, 11, 30), date(2026, 12, 7))
    assert period_bounds(GoalPeriod.WEEKLY, date(2026, 12, 6)) == (date(2026, 11, 30), date(2026, 12, 7))  # Sunday
    assert period_bounds(GoalPeriod.WEEKLY, date(2026, 12, 7)) == (date(2026, 12, 7), date(2026, 12, 14))  # Monday
    assert period_bounds(GoalPeriod.MONTHLY, thursday) == (date(2026, 12, 1), date(2027, 1, 1))  # year wrap
    assert period_bounds(GoalPeriod.MONTHLY, date(2027, 2, 28)) == (date(2027, 2, 1), date(2027, 3, 1))


# ------------------------------------------------------------- create / update


async def test_create_a_goal(user_client, published):
    goal_id, response = await put_goal(user_client, period="WEEKLY", mode="MINUTES", target=300)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["id"] == goal_id
    assert body["currentCount"] == 0
    assert body["periodStart"] == "2026-11-30"  # Monday
    assert body["periodLastDay"] == "2026-12-06"  # Sunday
    assert body["isCompleted"] is False


async def test_goal_validation(user_client, published):
    for extra in ({"target": 0}, {"target": 10_001}, {"period": "YEARLY"}, {"mode": "STEPS"}):
        _, response = await put_goal(user_client, **extra)
        assert response.status_code == 422, extra


async def test_goal_last_write_wins_and_tombstone(user_client, other_client, published):
    goal_id, _ = await put_goal(user_client, target=2, updated_at="2026-12-02T10:00:00Z")
    _, late = await put_goal(user_client, goal_id=goal_id, target=5, updated_at="2026-12-02T09:00:00Z")
    assert late.json()["targetCount"] == 2

    url = f"{API}/me/goals/{goal_id}"
    assert (await user_client.delete(url, params={"occurredAt": "2026-12-02T11:00:00Z"})).status_code == 204
    assert await goals_by_id(user_client) == {}
    _, older_edit = await put_goal(user_client, goal_id=goal_id, target=7, updated_at="2026-12-02T10:30:00Z")
    assert older_edit.json()["deletedAt"] is not None

    _, taken = await put_goal(other_client, goal_id=goal_id, updated_at="2026-12-03T10:00:00Z")
    assert taken.status_code == 409


# ------------------------------------------------------- automatic counting


async def test_a_topics_goal_moves_by_itself(user_client, published):
    goal_id, _ = await put_goal(user_client, period="DAILY", mode="TOPICS", target=1)
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")
    goal = (await goals_by_id(user_client))[goal_id]
    assert goal["currentCount"] == 1
    assert goal["isCompleted"] is True
    assert goal["progressPercent"] == 100


async def test_lazy_rollover_a_new_day_starts_at_zero(user_client, published, frozen_clock):
    """No job ran at midnight: the count is simply computed for the new day."""
    goal_id, _ = await put_goal(user_client, period="DAILY", mode="TOPICS", target=1)
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")
    frozen_clock.set("2026-12-04T00:00:01Z")
    goal = (await goals_by_id(user_client))[goal_id]
    assert goal["currentCount"] == 0
    assert goal["periodStart"] == "2026-12-04"


async def test_the_day_is_the_learners_day(user_client, published, frozen_clock):
    """At 01:30 in Karachi it's already Dec 4 there, though only Dec 3 in UTC."""
    await user_client.patch(f"{API}/settings", json={"timeZone": "Asia/Karachi"})
    goal_id, _ = await put_goal(user_client, period="DAILY", mode="TOPICS", target=1)
    frozen_clock.set("2026-12-03T20:30:00Z")  # 01:30 on Dec 4 in Karachi
    await complete(user_client, "android-room", "2026-12-03T20:15:00Z")
    goal = (await goals_by_id(user_client))[goal_id]
    assert goal["periodStart"] == "2026-12-04"
    assert goal["currentCount"] == 1


async def test_minutes_and_each_topic_once_per_period(user_client, published):
    goal_id, _ = await put_goal(user_client, period="WEEKLY", mode="MINUTES", target=300)
    topics_goal, _ = await put_goal(user_client, period="WEEKLY", mode="TOPICS", target=5)
    await complete(user_client, "android-room", "2026-12-01T09:00:00Z")  # 50 min
    await complete(user_client, "android-datastore", "2026-12-02T09:00:00Z")  # 25 min
    # Room again on Thursday (uncompleted in between): still ONE topic this week.
    await user_client.put(
        f"{API}/me/progress/topics/android-room", json={"completed": False, "occurredAt": "2026-12-02T10:00:00Z"}
    )
    await complete(user_client, "android-room", "2026-12-03T09:00:00Z")
    # Last week's topic doesn't count.
    await complete(user_client, "android-flow", "2026-11-29T09:00:00Z")

    goals = await goals_by_id(user_client)
    assert goals[goal_id]["currentCount"] == 50 + 25
    assert goals[topics_goal]["currentCount"] == 2


async def test_a_challenges_goal(user_client, published):
    goal_id, _ = await put_goal(user_client, period="MONTHLY", mode="CHALLENGES", target=2)
    await user_client.put(
        f"{API}/me/challenges/ch-two-sum", json={"status": "COMPLETED", "occurredAt": "2026-12-02T09:00:00Z"}
    )
    assert (await goals_by_id(user_client))[goal_id]["currentCount"] == 1


# ------------------------------------------------------------ manual goals


async def set_count(client, goal_id, count, at="2026-12-03T09:00:00Z"):
    return await client.put(f"{API}/me/goals/{goal_id}/progress", json={"count": count, "occurredAt": at})


async def test_manual_count_is_absolute_and_capped(user_client, published):
    goal_id, _ = await put_goal(user_client, period="WEEKLY", mode="MANUAL", target=3)
    first = await set_count(user_client, goal_id, 2)
    assert first.json()["currentCount"] == 2
    again = await set_count(user_client, goal_id, 2)  # a retry: still 2, not 4
    assert again.json()["currentCount"] == 2
    capped = await set_count(user_client, goal_id, 9, at="2026-12-03T09:05:00Z")
    assert capped.json()["currentCount"] == 3
    assert capped.json()["isCompleted"] is True
    late = await set_count(user_client, goal_id, 1, at="2026-12-03T08:00:00Z")  # older: loses
    assert late.json()["currentCount"] == 3


async def test_manual_counts_belong_to_their_period(user_client, published, frozen_clock):
    goal_id, _ = await put_goal(user_client, period="WEEKLY", mode="MANUAL", target=3)
    await set_count(user_client, goal_id, 1, at="2026-11-27T09:00:00Z")  # last week
    assert (await goals_by_id(user_client))[goal_id]["currentCount"] == 0  # not this week's
    await set_count(user_client, goal_id, 2)
    frozen_clock.set("2026-12-07T09:00:00Z")  # next Monday: a fresh week
    assert (await goals_by_id(user_client))[goal_id]["currentCount"] == 0


async def test_changing_the_period_does_not_reuse_counts(user_client, published):
    goal_id, _ = await put_goal(user_client, period="DAILY", mode="MANUAL", target=3)
    await set_count(user_client, goal_id, 2, at="2026-11-30T09:00:00Z")  # Monday's DAILY count
    _, weekly = await put_goal(user_client, goal_id=goal_id, period="WEEKLY", mode="MANUAL", target=3, updated_at="2026-12-03T09:00:00Z")
    assert weekly.json()["periodStart"] == "2026-11-30"
    assert weekly.json()["currentCount"] == 0  # Monday's DAILY row is not the week's count


async def test_manual_progress_errors(user_client, published):
    auto_id, _ = await put_goal(user_client, mode="TOPICS")
    refused = await set_count(user_client, auto_id, 1)
    assert refused.status_code == 422
    assert refused.json()["code"] == "BUSINESS_RULE"
    assert (await set_count(user_client, str(uuid.uuid4()), 1)).status_code == 404

    manual_id, _ = await put_goal(user_client, mode="MANUAL", target=3)
    too_old = await set_count(user_client, manual_id, 1, at="2026-10-01T09:00:00Z")
    assert too_old.json()["code"] == "OCCURRED_AT_TOO_OLD"
    await user_client.delete(f"{API}/me/goals/{manual_id}", params={"occurredAt": "2026-12-03T10:00:00Z"})
    assert (await set_count(user_client, manual_id, 1)).status_code == 404


async def test_goals_cost_a_fixed_number_of_queries(user_client, published, query_counter):
    await put_goal(user_client, mode="TOPICS")
    await put_goal(user_client, mode="MANUAL", target=3)
    query_counter.count = 0
    await user_client.get(f"{API}/me/goals")
    with_two = query_counter.count

    for mode in ("TOPICS", "MINUTES", "CHALLENGES", "MANUAL", "MANUAL", "TOPICS"):
        await put_goal(user_client, period="WEEKLY", mode=mode, target=5)
    query_counter.count = 0
    response = await user_client.get(f"{API}/me/goals")
    assert len(response.json()) == 8
    assert query_counter.count == with_two
