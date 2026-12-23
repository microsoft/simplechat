#!/usr/bin/env python3
# test_conversation_access_check.py
"""
Functional test for grants to read a group's conversations and the check every read goes through.
Version: 1.0.375
Implemented in: 1.0.375

This test ensures that a conversation can be read only by a current Owner or Admin of the group it
used, with a grant that someone else approved, that covers it and has not ended; that each of those
conditions counts from the next read; that a check that can't be completed is a refusal; and that a
grant can't be created with one person behind it, can be revoked, and is created once per approval.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.conversation_access_harness import World, days_from_now  # noqa: E402


@pytest.fixture
def world(monkeypatch):
    state = World(monkeypatch)
    state.add_usage()
    state.add_grant()
    yield state
    state.close()


def refusal(world, *args, **kwargs):
    with pytest.raises(world.access.ConversationAccessError) as caught:
        world.resolve(*args, **kwargs)
    return caught.value.status_code


def test_an_approved_reader_gets_the_grant_and_when_it_ends(world):
    access = world.resolve()
    assert access["grant"]["id"] == "g1" and access["usage"]["conversation_id"] == "c1"
    assert access["expires_at"] == world.grants.items["g1"]["expires_at"]
    assert world.grants.writes == []


@pytest.mark.parametrize("setting", [
    "enable_workspace_conversation_access_requests", "enable_group_workspace_conversation_visibility",
    "enable_workspace_conversation_usage_index",
])
@pytest.mark.parametrize("value", [False, None, "true"])
def test_nothing_is_readable_unless_every_setting_is_on(world, setting, value):
    world.settings[setting] = value
    assert refusal(world) == 404
    # Turned back on before it ends, the same grant works again.
    world.settings[setting] = True
    assert world.resolve()


@pytest.mark.parametrize("scope_type", ["public", "personal", "", "GROUP"])
def test_only_group_workspaces_have_content_access(world, scope_type):
    world.settings["enable_public_workspace_conversation_visibility"] = True
    world.settings["enable_personal_workspace_conversation_visibility"] = True
    assert refusal(world, scope_type=scope_type) == 404


@pytest.mark.parametrize("reader", ["olga", "dora", "uma", "stranger", ""])
def test_a_grant_is_for_the_person_it_names(world, reader):
    assert refusal(world, reader) == (404 if not reader else 403)


def test_a_grant_covers_its_own_group_and_conversations(world):
    world.add_usage("c2")
    world.add_usage("c1", group="gy")
    assert refusal(world, conversation_id="c2") == 403
    assert refusal(world, group="gy") == 403
    assert refusal(world, conversation_id="never-used") == 404
    assert refusal(world, group="missing") == 404


@pytest.mark.parametrize("changes", [
    {"status": "revoked"}, {"status": "ended"}, {"expires_at": days_from_now(-0.01)}, {"expires_at": "soon"},
    {"granted_at": None}, {"type": "other"}, {"approved_by": {"user_id": "adam"}}, {"approved_by": None},
    {"coverage": None}, {"coverage": {"mode": "everything"}},
])
def test_a_grant_that_does_not_stand_is_refused(world, changes):
    world.grants.add({**world.grants.items["g1"], **changes})
    assert refusal(world) == 403


def test_lowering_the_limit_shortens_access_already_given(world):
    world.add_grant(granted=-10, expires=20)
    assert world.resolve()
    world.settings["conversation_access_max_days"] = 7
    assert refusal(world) == 403


def test_workspace_coverage_stops_at_the_day_it_was_asked_for(world):
    world.add_grant(coverage={"mode": "workspace", "as_of": days_from_now(-3)})
    world.add_usage("later", first_used_at=days_from_now(-1))
    assert world.resolve()
    assert refusal(world, conversation_id="later") == 403


def test_a_reader_who_lost_the_role_loses_the_grant_for_good(world):
    world.groups["gx"]["roles"]["adam"] = "User"
    assert refusal(world) == 403
    grant = world.grants.items["g1"]
    assert (grant["status"], grant["ended_reason"]) == ("ended", "role_lost")
    assert world.activities() == ["conversation_access_ended"]
    world.groups["gx"]["roles"]["adam"] = "Admin"
    assert refusal(world) == 403


def test_a_reader_who_left_is_refused_even_if_the_grant_cannot_be_ended(world):
    del world.groups["gx"]["roles"]["adam"]
    world.grants.error = RuntimeError("AccountKey=secret")
    assert refusal(world) == 403
    assert world.logs and "secret" not in repr([entry[0] for entry in world.logs])


def test_an_inactive_group_is_not_readable(world):
    world.groups["gx"]["status"] = "inactive"
    assert refusal(world) == 403


@pytest.mark.parametrize("state", ["deleted", "retention_deleted", "archived"])
def test_only_a_grant_holder_is_told_a_conversation_was_deleted(world, state):
    world.add_usage(state=state)
    assert refusal(world) == 410
    assert refusal(world, "olga") == 403


def test_a_workflow_run_is_not_a_conversation(world):
    world.add_usage(kind="workflow_run")
    assert refusal(world) == 404


@pytest.mark.parametrize("container", ["grants", "usage"])
def test_a_check_that_fails_is_a_refusal(world, container):
    getattr(world, container).error = RuntimeError("AccountKey=secret")
    with pytest.raises(world.access.ConversationAccessError) as caught:
        world.resolve()
    assert caught.value.status_code == 503 and "secret" not in caught.value.public_message


def test_a_reader_lists_only_their_own_working_grants(world):
    world.add_grant("old", expires=-0.5)
    world.add_grant("other", reader="olga", approver="adam")
    rows = world.access.list_reader_grants("adam", "group", "gx")
    assert [row["id"] for row in rows] == ["g1"]
    assert rows[0]["coverage"]["conversation_ids"] == ["c1"] and "_etag" not in rows[0]
    with pytest.raises(world.access.ConversationAccessError):
        world.access.list_reader_grants("uma", "group", "gx")


def create(world, **changes):
    return world.access.create_conversation_access_grant("gx", **{
        "approval_id": "a2", "grantee": {"user_id": "adam", "email": "adam@example.test"},
        "approved_by": {"user_id": "olga", "email": "olga@example.test"}, "days": 7, "justification": "Audit",
        "coverage": {"mode": "conversations", "conversation_ids": ["c1"]}, **changes,
    })


def test_an_approval_creates_one_grant(world):
    world.grants.items.clear()
    grant = create(world)
    assert world.resolve()["grant"]["id"] == grant["id"] == "approval:a2"
    # Carrying the approval out again neither extends it nor records it twice.
    assert create(world, days=30)["expires_at"] == grant["expires_at"]
    assert world.activities() == ["conversation_access_granted"]


@pytest.mark.parametrize("changes", [
    {"approved_by": {"user_id": "adam"}}, {"approved_by": {"user_id": "ADAM"}}, {"approved_by": {}},
    {"approval_id": ""}, {"grantee": {}}, {"grantee": {"user_id": "uma"}}, {"grantee": {"user_id": "stranger"}},
    {"justification": " "}, {"justification": "x" * 1001}, {"case_number": "x" * 101},
    {"days": 0}, {"days": 31}, {"days": True}, {"days": "7"}, {"coverage": None},
    {"coverage": {"mode": "conversations", "conversation_ids": []}},
    {"coverage": {"mode": "conversations", "conversation_ids": ["c1", "never-used"]}},
    {"coverage": {"mode": "conversations", "conversation_ids": [str(value) for value in range(201)]}},
    {"coverage": {"mode": "workspace", "as_of": days_from_now(1)}}, {"coverage": {"mode": "workspace"}},
])
def test_a_grant_that_should_not_exist_is_not_created(world, changes):
    with pytest.raises(ValueError):
        create(world, **changes)
    assert set(world.grants.items) == {"g1"} and world.activities() == []


def test_nothing_is_granted_while_the_setting_is_off(world):
    world.settings["enable_workspace_conversation_access_requests"] = False
    with pytest.raises(ValueError):
        create(world)


def test_a_revoked_grant_stops_at_once_and_keeps_who_and_why(world):
    revoked_by = {"user_id": "olga", "email": "olga@example.test"}
    # Another write lands first: the revoke is applied to the newer copy.
    world.grants.before_replace = lambda: world.grants.add({**world.grants.items["g1"], "note": "kept"})
    assert world.access.revoke_conversation_access_grant("gx", "g1", revoked_by=revoked_by, reason="Done")
    grant = world.grants.items["g1"]
    assert (grant["status"], grant["revoked_by"]["user_id"], grant["revoke_reason"], grant["note"]) == (
        "revoked", "olga", "Done", "kept",
    )
    assert refusal(world) == 403
    assert world.access.revoke_conversation_access_grant("gx", "g1", revoked_by=revoked_by) is None
    assert world.access.revoke_conversation_access_grant("gx", "missing", revoked_by=revoked_by) is None
    assert world.activities() == ["conversation_access_revoked"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
