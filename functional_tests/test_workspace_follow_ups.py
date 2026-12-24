#!/usr/bin/env python3
# test_workspace_follow_ups.py
"""
Functional test for a group's follow-ups.
Version: 1.0.482
Implemented in: 1.0.467

This test ensures that follow-ups are reachable only while the setting is on and only by members,
that each role can do what it should and nothing more, that every change is saved together with a
history entry holding the old and new values, that two people can't overwrite each other, that a
read-only group refuses changes, that a group being archived refuses them with its own answer, that
a workspace agreement is asked for wherever a prompt's is, that each change is in the activity log,
that no route deletes one, that a legal hold keeps them, and that deleting a group removes only that
group's.
It runs the real service, routes, group and legal hold modules with in-memory storage.
"""

import copy
import importlib
import itertools
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosBatchOperationError, CosmosResourceNotFoundError
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

import config  # noqa: E402
import functions_activity_logging as activity_logging  # noqa: E402
import functions_authentication as authentication  # noqa: E402
import functions_follow_ups as follow_ups  # noqa: E402
import functions_group  # noqa: E402
import functions_legal_hold as legal_hold  # noqa: E402
import functions_workspace_agreement as agreement  # noqa: E402

GROUP = {
    "id": "gx", "name": "Vendor review", "status": "active",
    "owner": {"id": "olga", "displayName": "Olga Owner", "email": "olga@example.test"},
    "admins": ["adam"], "documentManagers": ["dora"],
    "users": [
        {"userId": "olga", "displayName": "Olga Owner"}, {"userId": "adam", "displayName": "Adam Admin"},
        {"userId": "dora", "displayName": "Dora Documents"}, {"userId": "uma", "displayName": "Uma User"},
        {"userId": "ugo", "displayName": "Ugo User"},
    ],
    "tag_definitions": {"contracts": {"color": "#112233"}, "insurance": {"color": "#445566"}},
}


class Rows:
    """In-memory storage that applies the conditions this feature's queries use.

    Point reads are the SDK's ``CosmosDict`` and query rows are plain, as the SDK returns them.
    """

    def __init__(self):
        self.items, self.version, self.error, self.before_batch = {}, 0, None, None

    def _store(self, body):
        self.version += 1
        assert not any(key.startswith("_") for key in body), "system fields must not be written back"
        self.items[(body["group_id"], body["id"])] = {**copy.deepcopy(body), "_etag": f"e{self.version}"}

    def read_item(self, item, partition_key):
        if self.error:
            raise self.error
        if (partition_key, item) not in self.items:
            raise CosmosResourceNotFoundError(message="missing")
        return CosmosDict(copy.deepcopy(self.items[(partition_key, item)]), response_headers={})

    def create_item(self, body):
        assert (body["group_id"], body["id"]) not in self.items
        self._store(body)

    def delete_item(self, item, partition_key):
        del self.items[(partition_key, item)]

    def execute_item_batch(self, batch_operations, partition_key):
        if self.before_batch:
            action, self.before_batch = self.before_batch, None
            action()
        for operation in batch_operations:
            condition = operation[2] if len(operation) > 2 else {}
            if operation[0] == "replace" and condition["if_match_etag"] != self.items[(partition_key, operation[1][0])]["_etag"]:
                raise CosmosBatchOperationError(
                    error_index=0, headers={}, status_code=412, message="changed", operation_responses=[])
        for operation in batch_operations:
            self._store(operation[1][-1])

    def query_items(self, query, parameters, partition_key):
        values = {entry["name"]: entry["value"] for entry in parameters}
        assert all(name in query for name in values), "every parameter must be used"
        tests = {
            "c.record_type = @record_type": lambda row: row["record_type"] == values["@record_type"],
            "c.status = @status": lambda row: row["status"] == values["@status"],
            "c.assigned_to.user_id = @assigned_to": lambda row: (row["assigned_to"] or {}).get("user_id") == values["@assigned_to"],
            "ARRAY_CONTAINS(c.tags, @tag)": lambda row: values["@tag"] in row["tags"],
            "(CONTAINS(c.title, @search, true) OR CONTAINS(c.detail, @search, true))":
                lambda row: values["@search"].lower() in f"{row['title']}\n{row['detail']}".lower(),
            "c.follow_up_id = @follow_up_id": lambda row: row["follow_up_id"] == values["@follow_up_id"],
            "c.group_id = @group_id": lambda row: row["group_id"] == values["@group_id"],
        }
        rows = [row for (partition, _), row in self.items.items() if partition == partition_key]
        remaining = query
        for condition, matches in tests.items():
            if condition in query:
                remaining = remaining.replace(condition, "")
                rows = [row for row in rows if matches(row)]
        assert "= @" not in remaining, f"a condition this storage does not know: {remaining}"
        if "VALUE COUNT(1)" in query:
            return iter([len(rows)])
        if "VALUE c.id" in query:
            return iter([row["id"] for row in rows])
        field = query.split("ORDER BY c.")[1].split(" ")[0]
        rows.sort(key=lambda row: row[field], reverse=True)
        start = values.get("@offset", 0)
        return iter(copy.deepcopy(rows[start:start + values["@limit"]]))


@pytest.fixture
def world(monkeypatch):
    state = SimpleNamespace(
        user="olga", rows=Rows(), activity=[], logs=[], held=set(), accepted=set(),
        groups={"gx": copy.deepcopy(GROUP), "gy": {**copy.deepcopy(GROUP), "id": "gy"}},
        settings={"enable_group_workspaces": True, "enable_workspace_follow_ups": True, "enable_legal_hold": True},
    )

    class Groups:
        def read_item(self, item, partition_key):
            if item not in state.groups:
                raise CosmosResourceNotFoundError(message="missing")
            return CosmosDict(copy.deepcopy(state.groups[item]), response_headers={})

    def record_activity(body):
        state.activity.append(body)
        return CosmosDict(copy.deepcopy(body), response_headers={})

    monkeypatch.setattr(config, "cosmos_group_follow_ups_container", state.rows, raising=False)
    monkeypatch.setattr(functions_group, "cosmos_groups_container", Groups())
    monkeypatch.setattr(config, "cosmos_groups_container", Groups(), raising=False)
    monkeypatch.setattr(agreement, "get_settings", lambda: state.settings)
    monkeypatch.setattr(agreement, "has_accepted", lambda group_id, user_id, _agreement: user_id in state.accepted)
    monkeypatch.setattr(activity_logging, "cosmos_activity_logs_container",
                        SimpleNamespace(create_item=record_activity))
    # Two changes in one tick of the clock would have no order.
    ticks = itertools.count()
    monkeypatch.setattr(follow_ups, "_now", lambda: (
        datetime.now(timezone.utc) + timedelta(microseconds=next(ticks))).isoformat())
    monkeypatch.setattr(follow_ups, "log_event", lambda *args, **kwargs: state.logs.append((args, kwargs)))
    monkeypatch.setattr(legal_hold, "get_settings", lambda: state.settings)
    monkeypatch.setattr(legal_hold, "list_held_group_ids", lambda: state.held)
    for name in ("login_required", "user_required"):
        monkeypatch.setattr(authentication, name, lambda function: function)
    monkeypatch.setattr(authentication, "get_current_user_id", lambda: state.user)
    monkeypatch.delitem(sys.modules, "route_backend_follow_ups", raising=False)
    routes = importlib.import_module("route_backend_follow_ups")
    monkeypatch.setattr(routes, "get_settings", lambda: state.settings)
    monkeypatch.setattr(routes, "log_event", lambda *args, **kwargs: state.logs.append((args, kwargs)))
    app = Flask(__name__)
    app.secret_key = "follow-ups-test"
    routes.register_route_backend_follow_ups(app)
    state.app, state.client = app, app.test_client()
    yield state
    sys.modules.pop("route_backend_follow_ups", None)


def call(world, method, path="", user="olga", group="gx", **body):
    world.user = user
    with world.client.session_transaction() as session:
        session["user"] = {"oid": user, "name": user.title(), "preferred_username": f"{user}@example.test"}
    response = world.client.open(
        f"/api/groups/{group}/follow-ups{path}", method=method, **({"json": body} if method != "GET" else {}))
    return response.status_code, response.get_json()


def add(world, user="olga", **fields):
    status, payload = call(world, "POST", user=user, **{"title": "Signed copy of amendment 3", **fields})
    assert status == 201, payload
    return payload["follow_up"]


def change(world, item, action="", user="olga", method=None, **body):
    return call(world, method or ("POST" if action else "PATCH"), f"/{item['id']}{action}", user=user,
                revision=item["revision"], **body)


def test_nothing_is_reachable_while_the_setting_is_off(world):
    item = add(world)
    for name in ("enable_workspace_follow_ups", "enable_group_workspaces"):
        world.settings[name] = False
        assert call(world, "GET")[0] == 404
        assert call(world, "GET", f"/{item['id']}")[0] == 404
        assert call(world, "GET", "/options")[0] == 404
        assert call(world, "POST", title="New")[0] == 404
        assert change(world, item, "/close", reason="resolved")[0] == 404
        world.settings[name] = True
    assert len(world.rows.items) == 2


def test_only_members_see_the_list_and_one_group_never_shows_another(world):
    item = add(world)
    add(world, user="uma")
    assert call(world, "GET", user="stranger")[0] == 403
    assert call(world, "GET", f"/{item['id']}", user="stranger")[0] == 403
    assert call(world, "POST", user="stranger", title="Mine")[0] == 403
    assert call(world, "GET", group="missing")[0] == 404
    assert call(world, "GET", group="gy")[1]["total"] == 0
    assert call(world, "GET", f"/{item['id']}", group="gy")[0] == 404
    status, listing = call(world, "GET", user="uma")
    assert status == 200 and listing["total"] == 2 and listing["can_add"] is True


# (user, whether they added it, whether it is assigned to them) -> what they may do while it is open.
@pytest.mark.parametrize("user, assigned_to, creator, expected, when_closed", [
    ("olga", None, "uma", {"add_note", "edit", "assign", "close"}, {"add_note", "edit", "assign", "reopen"}),
    ("adam", None, "uma", {"add_note", "edit", "assign", "close"}, {"add_note", "edit", "assign", "reopen"}),
    ("uma", None, "uma", {"add_note", "edit"}, {"add_note"}),
    ("dora", None, "uma", {"add_note"}, {"add_note"}),
    ("ugo", "ugo", "olga", {"add_note", "edit", "close"}, {"add_note", "edit", "reopen"}),
])
def test_each_role_does_what_it_should_and_the_routes_agree(world, user, assigned_to, creator, expected, when_closed):
    item = add(world, user=creator)
    if assigned_to:
        item = change(world, item, assigned_to=assigned_to)[1]["follow_up"]

    def allowed():
        return set(call(world, "GET", f"/{item['id']}", user=user)[1]["follow_up"]["operations"])

    def current():
        return call(world, "GET", f"/{item['id']}")[1]["follow_up"]

    assert allowed() == expected
    assert (change(world, current(), user=user, detail="More detail")[0] == 200) is ("edit" in expected)
    assert (change(world, current(), user=user, assigned_to="dora")[0] == 200) is ("assign" in expected)
    if "assign" in expected:
        change(world, current(), assigned_to=assigned_to)
    assert call(world, "POST", f"/{item['id']}/notes", user=user, text="Asked again")[0] == 201
    status, _ = change(world, current(), "/close", user=user, reason="resolved")
    assert status == (200 if "close" in expected else 403)
    if status == 403:
        assert change(world, current(), "/close", reason="resolved")[0] == 200
    assert allowed() == when_closed
    assert change(world, current(), "/reopen", user=user)[0] == (200 if "reopen" in when_closed else 403)


def test_a_change_is_saved_with_the_old_and_new_values(world):
    item = add(world, detail="We have the draft.", tags=["contracts"], due_on="2027-01-09", assigned_to="uma")
    status, payload = change(world, item, user="adam", title="Signed amendment 3", tags=[], detail="We have the draft.")
    assert status == 200
    entry, created = payload["history"]
    assert entry["kind"] == "edited" and entry["by"] == {"user_id": "adam", "display_name": "Adam"}
    assert entry["changes"] == [
        {"field": "title", "before": "Signed copy of amendment 3", "after": "Signed amendment 3"},
        {"field": "tags", "before": ["contracts"], "after": []},
    ]
    assert created["kind"] == "created"
    assert created["changes"][0]["after"] == {"user_id": "uma", "display_name": "Uma User"}
    assert payload["follow_up"]["updated_by"]["user_id"] == "adam"
    assert payload["follow_up"]["created_by"]["user_id"] == "olga"

    # Nothing changed: nothing is written, and there is no record of an edit.
    rows, activity = len(world.rows.items), len(world.activity)
    assert change(world, payload["follow_up"], title="Signed amendment 3")[0] == 200
    assert (len(world.rows.items), len(world.activity)) == (rows, activity)

    # Closing and opening again both stay in the history, with the reason.
    closed = change(world, payload["follow_up"], "/close", reason="no_longer_needed", note="Replaced by amendment 4")[1]
    assert closed["follow_up"]["status"] == "closed" and closed["follow_up"]["closed_reason"] == "no_longer_needed"
    assert change(world, closed["follow_up"], "/close", reason="resolved")[0] == 409
    reopened = change(world, closed["follow_up"], "/reopen")[1]
    assert reopened["follow_up"]["status"] == "open" and reopened["follow_up"]["closed_reason"] is None
    assert [entry["kind"] for entry in reopened["history"]] == ["reopened", "closed", "edited", "created"]
    assert (reopened["history"][1]["reason"], reopened["history"][1]["text"]) == ("no_longer_needed", "Replaced by amendment 4")
    assert change(world, reopened["follow_up"], "/reopen")[0] == 409


def test_two_people_cannot_overwrite_each_other(world):
    item = add(world)
    assert change(world, item, title="First")[0] == 200
    for action, body in (("", {"title": "Second"}), ("/close", {"reason": "resolved"})):
        status, payload = change(world, item, action, user="adam", **body)
        assert status == 409 and "Someone else changed" in payload["error"]
    assert call(world, "PATCH", f"/{item['id']}", title="No revision")[0] == 400

    # The other change lands between this one's read and its save.
    current = call(world, "GET", f"/{item['id']}")[1]["follow_up"]
    stored = world.rows.items[("gx", item["id"])]
    world.rows.before_batch = lambda: stored.update(_etag="changed")
    entries = len(world.rows.items)
    assert change(world, current, title="Third")[0] == 409
    assert len(world.rows.items) == entries and stored["title"] == "First", "neither half may be saved"

    # A note doesn't change the follow-up, so an edit someone has open still saves.
    current = call(world, "GET", f"/{item['id']}")[1]["follow_up"]
    assert call(world, "POST", f"/{item['id']}/notes", user="uma", text="Called them")[0] == 201
    assert change(world, current, title="Fourth")[0] == 200


@pytest.mark.parametrize("body, message", [
    ({"title": "   "}, "The title is required."),
    ({"title": "x" * 201}, "The title can have up to 200 characters."),
    ({"title": 7}, "The title must be text."),
    ({"title": "A", "detail": "x" * 4001}, "The details can have up to 4,000 characters."),
    ({"title": "A", "due_on": "20270109"}, "Write the due date as YYYY-MM-DD."),
    ({"title": "A", "due_on": "2027-02-30"}, "Write the due date as YYYY-MM-DD."),
    ({"title": "A", "due_on": 5}, "Write the due date as YYYY-MM-DD."),
    ({"title": "A", "tags": ["unknown"]}, "Choose tags this group already has."),
    ({"title": "A", "tags": "contracts"}, "Tags must be a list of names."),
    ({"title": "A", "assigned_to": "stranger"}, "Choose a current member of this group."),
    ({"title": "A", "status": "closed"}, "The request has a field that is not recognized."),
])
def test_what_is_sent_is_checked(world, body, message):
    status, payload = call(world, "POST", **body)
    assert (status, payload["error"]) == (400, message)
    assert not world.rows.items


def test_a_person_or_tag_that_is_gone_can_stay_until_it_is_changed(world):
    item = add(world, assigned_to="ugo", tags=["insurance"])
    group = world.groups["gx"]
    group["users"] = [user for user in group["users"] if user["userId"] != "ugo"]
    del group["tag_definitions"]["insurance"]
    status, payload = change(world, item, assigned_to="ugo", tags=["insurance", "contracts"], detail="Still waiting")
    assert status == 200 and payload["follow_up"]["assigned_to"]["user_id"] == "ugo"
    assert payload["follow_up"]["tags"] == ["insurance", "contracts"]
    # Someone who left the group has no access to it, whatever they were assigned.
    assert call(world, "GET", f"/{item['id']}", user="ugo")[0] == 403
    assert call(world, "POST", user="uma", title="B", assigned_to="uma")[0] == 403


def test_the_list_filters_counts_and_pages(world):
    first = add(world, title="Insurance certificate", tags=["insurance"], assigned_to="uma")
    add(world, title="Delivery receipts", detail="Orders with an INSURANCE claim")
    add(world, title="Price list", assigned_to="uma")
    closed = add(world, title="Old question", assigned_to="uma")
    change(world, closed, "/close", reason="added_by_mistake")

    def listed(query, user="uma"):
        payload = call(world, "GET", f"?{query}", user=user)[1]
        return [row["title"] for row in payload["follow_ups"]], payload

    titles, payload = listed("")
    assert titles == ["Price list", "Delivery receipts", "Insurance certificate"], "newest change first"
    assert payload["counts"] == {"open": 3, "closed": 1, "mine": 2}
    assert listed("status=closed")[0] == ["Old question"]
    assert listed("assigned_to=me")[0] == ["Price list", "Insurance certificate"]
    assert listed("assigned_to=me", user="olga")[0] == []
    assert listed("assigned_to=uma", user="olga")[0] == ["Price list", "Insurance certificate"]
    assert listed("tag=insurance")[0] == ["Insurance certificate"]
    assert listed("search=insurance")[0] == ["Delivery receipts", "Insurance certificate"]
    titles, payload = listed("page=2&page_size=2")
    assert titles == ["Insurance certificate"] and payload["total"] == 3
    assert call(world, "GET", "?status=deleted")[0] == 400
    change(world, first, title="Insurance certificate, current")
    assert listed("")[0][0] == "Insurance certificate, current"


def test_a_long_history_says_there_is_more(world, monkeypatch):
    # Two notes added this quickly can get the same time from the system clock.
    moments = (f"2026-12-23T10:00:{second:02d}+00:00" for second in range(60))
    monkeypatch.setattr(follow_ups, "_now", lambda: next(moments))
    item = add(world)
    for number in range(4):
        call(world, "POST", f"/{item['id']}/notes", text=f"Note {number}")
    payload = call(world, "GET", f"/{item['id']}?history_limit=3")[1]
    assert [entry["text"] for entry in payload["history"]] == ["Note 3", "Note 2", "Note 1"]
    assert payload["history_has_more"] is True
    assert call(world, "GET", f"/{item['id']}")[1]["history_has_more"] is False
    assert call(world, "POST", f"/{item['id']}/notes", text="  ")[0] == 400


@pytest.mark.parametrize("status, readable", [("locked", True), ("upload_disabled", True), ("inactive", False)])
def test_a_group_that_is_not_active_refuses_changes(world, status, readable):
    item = add(world)
    world.groups["gx"]["status"] = status
    code, listing = call(world, "GET")
    assert code == (200 if readable else 403)
    if readable:
        assert listing["can_add"] is False and listing["follow_ups"][0]["operations"] == []
    rows = copy.deepcopy(world.rows.items)
    assert call(world, "POST", title="New")[0] == 403
    assert change(world, item, title="Changed")[0] == 403
    assert change(world, item, "/close", reason="resolved")[0] == 403
    assert call(world, "POST", f"/{item['id']}/notes", text="Note")[0] == 403
    assert world.rows.items == rows


def test_the_form_offers_people_only_to_someone_who_can_assign(world):
    payload = call(world, "GET", "/options", user="adam")[1]
    assert payload["tags"] == ["contracts", "insurance"] and payload["can_assign"] is True
    assert [person["display_name"] for person in payload["people"]] == [
        "Adam Admin", "Dora Documents", "Olga Owner", "Ugo User", "Uma User"]
    payload = call(world, "GET", "/options", user="uma")[1]
    assert payload["people"] == [] and payload["can_assign"] is False


def test_each_change_is_in_the_activity_log(world):
    item = add(world, user="uma")
    item = change(world, item, title="Renamed")[1]["follow_up"]
    item = change(world, item, "/close", reason="resolved")[1]["follow_up"]
    change(world, item, "/reopen")
    assert [record["activity_type"] for record in world.activity] == [
        "follow_up_created", "follow_up_edited", "follow_up_closed", "follow_up_reopened"]
    created, edited, closed, _ = world.activity
    assert created["user_id"] == "uma" and created["workspace_context"] == {"scope_type": "group", "group_id": "gx"}
    assert edited["follow_up"]["changed"] == ["title"] and closed["follow_up"]["reason"] == "resolved"

    from functions_control_center_activity_display import ACTIVITY_TYPES as known, _describe_follow_up  # noqa: F401
    from functions_group_insights import ACTIVITY_SUMMARIES
    assert {record["activity_type"] for record in world.activity} <= set(ACTIVITY_SUMMARIES) & set(known)


def test_a_storage_error_is_logged_and_not_shown(world):
    item = add(world)
    world.rows.error = ConnectionError("AccountKey=secret")
    status, payload = call(world, "GET", f"/{item['id']}")
    assert status == 500 and "secret" not in str(payload)
    assert world.logs and world.logs[-1][1]["extra"]["error_type"] == "ConnectionError"


def every_change(world, item):
    """The answers to adding one, editing it, writing a note, closing it and opening it again."""
    return [
        call(world, "POST", title="New"), change(world, item, detail="Changed"),
        call(world, "POST", f"/{item['id']}/notes", text="Changed"),
        change(world, item, "/close", reason="resolved"), change(world, item, "/reopen"),
    ]


@pytest.mark.parametrize("state", ["archiving", "gaps", "archived"])
@pytest.mark.parametrize("status", ["locked", "active"])
def test_an_archived_group_refuses_every_change_and_is_still_read(world, state, status):
    item = add(world)
    world.settings.update(enable_workspace_archive=True, enable_workspace_conversation_usage_index=True)
    # Someone may have changed the status since. The archive alone has to be enough.
    world.groups["gx"].update(status=status, lifecycle={"archive": {"state": state, "archive_id": "a"}})
    before = copy.deepcopy(world.rows.items)
    for code, answer in every_change(world, item):
        assert (code, answer["error_code"]) == (409, "group_archived"), answer
        assert "archived" in answer["error"]
    assert world.rows.items == before and len(world.activity) == 1
    assert call(world, "GET", f"/{item['id']}")[1]["follow_up"]["title"] == item["title"]
    assert call(world, "GET")[1]["total"] == 1


def test_a_group_on_hold_is_edited_as_its_prompts_are_and_keeps_the_earlier_values(world):
    item = add(world)
    world.held = {"gx"}
    status, answer = change(world, item, title="Signed copy of amendment 4")
    assert status == 200
    assert answer["history"][0]["changes"] == [
        {"field": "title", "before": item["title"], "after": "Signed copy of amendment 4"}]


@pytest.mark.parametrize("asks", ["legal", ["open"], ["upload", "chat"]])
def test_the_agreement_is_asked_for_where_a_prompt_asks(world, asks):
    item = add(world)
    if asks == "legal":
        world.groups["gx"].update(workspace_type="legal")
    else:
        world.settings["enable_group_workspace_agreements"] = True
        world.groups["gx"]["workspace_agreement"] = {"enabled": True, "ask_on": asks, "version": 1, "text": "Terms."}
    reads = lambda: [call(world, "GET"), call(world, "GET", f"/{item['id']}"), call(world, "GET", "/options")]
    before = copy.deepcopy(world.rows.items)
    if asks != ["upload", "chat"]:
        for code, answer in [*reads(), *every_change(world, item)]:
            assert (code, answer["error_code"]) == (403, "workspace_agreement_required"), answer
            assert item["title"] not in str(answer)
        assert world.rows.items == before
        world.accepted.add("olga")
    assert {code for code, _ in reads()} == {200}
    assert change(world, item, detail="Changed")[0] == 200


def test_no_route_deletes_a_follow_up(world):
    methods = {
        method for rule in world.app.url_map.iter_rules() if "/follow-ups" in rule.rule for method in rule.methods}
    assert methods == {"GET", "HEAD", "OPTIONS", "PATCH", "POST"}
    item = add(world)
    assert call(world, "DELETE", f"/{item['id']}")[0] == 405
    assert len(world.rows.items) == 2


def test_only_deleting_the_group_removes_them_and_a_hold_stops_that(world):
    add(world)
    add(world)
    call(world, "POST", group="gy", title="Another group's")
    world.held = {"gx"}
    assert follow_ups.delete_group_follow_ups("gx") is False
    assert len(world.rows.items) == 6 and world.logs
    world.held = set()
    assert follow_ups.delete_group_follow_ups("gx") is True
    assert {partition for partition, _ in world.rows.items} == {"gy"}


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
