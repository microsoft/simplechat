#!/usr/bin/env python3
# test_case_details.py
"""
Functional test for the case details of a legal workspace.
Version: 1.0.439
Implemented in: 1.0.439

This test ensures that every member reads a case's details and only its Owner and Admins change
them; that nobody sets the archived status by hand; that a related case is never revealed to someone
who isn't a member of it, by a value, a count, an error or a conflict; that every change is recorded;
that a disposition date reminds people once and deletes nothing; that Control Center filters by the
case fields; and that an archive package copies the details.
"""

import ast
import copy
import importlib
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from test_support.group_settings_harness import group_settings_environment

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "ui_tests"))
sys.path.insert(0, str(ROOT / "ui_tests" / "fixtures"))

import functions_case_details_policy as policy  # noqa: E402
import functions_control_center_activity_display as display  # noqa: E402
import functions_control_center_groups as inventory  # noqa: E402
import functions_workspace_agreement_policy as policies  # noqa: E402

PATH = "/api/groups/case-1/case-details"
TODAY = date.today().isoformat()
LEGAL = {"workspace_type": "legal", "lifecycle": {"legal": {"since": "2026-09-01T00:00:00+00:00"}, "hold": {"active": True}}}
CUSTOM = [
    {"key": "court", "label": "Court", "type": "choice", "options": ["District", "Appeals"]},
    {"key": "claim", "label": "Claim", "type": "number"},
]


@pytest.fixture(scope="module")
def module_env():
    with group_settings_environment() as env:
        yield env


@pytest.fixture
def env(module_env):
    module_env.reset()
    module_env.settings.update({"case_types": ["Civil", "Criminal"], "case_custom_fields": CUSTOM})
    # member-1 is in case-1 and shared-1; owner-1 is in every one but hidden-1.
    module_env.seed_group("case-1", "Case one", status="active", **copy.deepcopy(LEGAL))
    module_env.seed_group("shared-1", "Shared case", **copy.deepcopy(LEGAL))
    module_env.seed_group("owners-1", "Owners case", members=(), admins=(), managers=(), **copy.deepcopy(LEGAL))
    module_env.seed_group("hidden-1", "Hidden case", owner="outsider-1", admins=(), managers=(), members=(),
                          **copy.deepcopy(LEGAL))
    module_env.seed_group("team-1", "Ordinary team")
    # Everyone accepted the agreement; functional_tests/test_workspace_agreement.py covers those who have not.
    agreement = policies.current_agreement(module_env.stored_group("case-1"), {})
    for user_id in ("owner-1", "admin-1", "manager-1", "member-1"):
        for group_id in ("case-1", "shared-1", "owners-1"):
            module_env.agreements.seed({
                "id": policies.acceptance_id(user_id, agreement), "group_id": group_id, "user_id": user_id,
            })
    module_env.as_user("owner-1")
    yield module_env
    module_env.reset()


def read(env):
    response = env.call("GET", PATH)
    assert response.status_code == 200, response.get_json()
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()["case"]


def save(env, revision=None, **changes):
    return env.call("PATCH", PATH, {"revision": revision or read(env)["revision"], **changes})


def saved(env, revision=None, **changes):
    response = save(env, revision, **changes)
    assert response.status_code == 200, response.get_json()
    return response.get_json()["case"]


def store(env, **details):
    group = env.stored_group("case-1")
    group["case_details"] = details
    env.groups.seed(group)


def changes_logged(env):
    return [call[2]["changes"] for call in env.activity.calls if call[0] == "log_case_details_changed"]


# --- who --------------------------------------------------------------------

def test_a_case_with_nothing_entered_is_open(env):
    case = read(env)
    assert case["details"]["status"] == "open"
    assert case["details"]["related_cases"] == [] and case["details"]["case_number"] == ""
    assert case["can_edit"] is True


def test_members_read_and_only_the_owner_and_admins_edit(env):
    saved(env, case_number="C-7", lead_investigator="L. Doe")
    for user in ("manager-1", "member-1"):
        env.as_user(user)
        case = read(env)
        assert case["details"]["case_number"] == "C-7"
        assert (case["can_edit"], case["edit_refusal"], "choices" in case) == (False, "group_manager_required", False)
        assert save(env, case_number="X").status_code == 403
    env.as_user("admin-1")
    assert saved(env, case_number="C-8")["details"]["case_number"] == "C-8"
    env.as_user("outsider-1")
    refused = env.call("GET", PATH)
    assert refused.status_code == 403 and "C-8" not in refused.get_data(as_text=True)


def test_a_standard_group_has_no_case_details(env):
    path = "/api/groups/team-1/case-details"
    assert env.call("GET", path).get_json()["error_code"] == "not_a_legal_workspace"
    assert env.call("PATCH", path, {"revision": "x", "case_number": "1"}).status_code == 404
    assert "case_details" not in env.stored_group("team-1")


@pytest.mark.parametrize("status,member,owner,edit", [
    ("upload_disabled", 200, 200, 200), ("locked", 200, 200, 403), ("inactive", 403, 200, 403),
])
def test_the_group_status_decides_as_it_does_elsewhere(env, status, member, owner, edit):
    revision = read(env)["revision"]
    group = env.stored_group("case-1")
    group["status"] = status
    env.groups.seed(group)
    assert env.call("GET", PATH).status_code == owner
    assert save(env, revision, case_number="1").status_code == edit
    env.as_user("member-1")
    assert env.call("GET", PATH).status_code == member


# --- values -----------------------------------------------------------------

def test_nobody_sets_or_leaves_archived_by_hand(env):
    assert read(env)["choices"]["statuses"] == ["open", "cold", "closed"]
    assert save(env, status="archived").status_code == 400
    store(env, status="archived", closed_on="2026-10-01")
    assert read(env)["choices"]["statuses"] == ["archived"]
    for status in ("open", "cold", "closed"):
        assert save(env, status=status).status_code == 400
    # Other details can still be corrected, and the archive's status and date stay.
    details = saved(env, case_title="Corrected")["details"]
    assert (details["status"], details["closed_on"]) == ("archived", "2026-10-01")


def test_closing_and_reopening_set_the_closing_date(env):
    assert saved(env, status="closed")["details"]["closed_on"] in (TODAY, (date.today() + timedelta(days=1)).isoformat())
    assert saved(env, closed_on="2026-10-02")["details"]["closed_on"] == "2026-10-02"
    assert save(env, opened_on="2026-10-03").status_code == 400
    assert saved(env, status="cold")["details"]["closed_on"] is None
    assert save(env, closed_on="2026-10-02").status_code == 400


@pytest.mark.parametrize("changes", [
    {"case_number": 7}, {"case_title": "x" * 201}, {"opened_on": "2026-02-30"}, {"opened_on": "20260201"},
    {"case_type": "Unlisted"}, {"reference_numbers": "A"}, {"reference_numbers": [str(n) for n in range(51)]},
    {"custom": {"court": "Moot"}}, {"custom": {"claim": "12"}}, {"custom": {"claim": True}}, {"custom": {"gone": "x"}},
    {"unknown": 1}, {"workspace_type": "standard"}, {},
])
def test_a_bad_value_changes_nothing(env, changes):
    before = env.stored_group("case-1")
    assert save(env, **changes).status_code == 400
    assert env.stored_group("case-1") == before
    assert changes_logged(env) == []


def test_a_removed_type_or_field_keeps_what_was_stored(env):
    saved(env, case_type="Civil", custom={"court": "District", "claim": 12.5})
    env.settings.update({"case_types": ["Criminal"], "case_custom_fields": CUSTOM[1:]})
    case = saved(env, case_type="Civil", case_title="Same")
    assert case["details"]["case_type"] == "Civil" and case["details"]["custom"] == {"claim": 12.5}
    assert env.stored_group("case-1")["case_details"]["custom"] == {"court": "District", "claim": 12.5}


def test_a_stale_save_and_a_role_lost_mid_write_are_refused(env):
    revision = read(env)["revision"]
    saved(env, case_number="1")
    assert save(env, revision, case_number="2").get_json()["error_code"] == "group_settings_changed"
    env.as_user("admin-1")
    revision = read(env)["revision"]

    def demote():
        group = env.stored_group("case-1")
        group["admins"] = []
        env.groups.seed(group)

    env.groups.before_replace.append(demote)
    assert save(env, revision, case_number="3").status_code == 403
    assert env.stored_group("case-1")["case_details"]["case_number"] == "1"


# --- related cases ----------------------------------------------------------

def test_a_related_case_is_shown_only_to_its_own_members(env):
    saved(env, related_cases=["shared-1", "owners-1"])
    assert [row["id"] for row in read(env)["details"]["related_cases"]] == ["shared-1", "owners-1"]
    env.as_user("member-1")
    response = env.call("GET", PATH)
    assert [row["id"] for row in response.get_json()["case"]["details"]["related_cases"]] == ["shared-1"]
    text = response.get_data(as_text=True)
    assert "owners-1" not in text and "Owners case" not in text


def test_an_editor_is_never_told_of_a_link_they_can_not_see(env):
    before = read(env)
    store(env, related_cases=["hidden-1"])
    # The same answer, revision included, with and without the hidden link.
    assert read(env) == before
    case = saved(env, before["revision"], related_cases=["shared-1"])
    assert [row["id"] for row in case["details"]["related_cases"]] == ["shared-1"]
    # Saving kept it, and removing everything they can see keeps it too.
    assert env.stored_group("case-1")["case_details"]["related_cases"] == ["hidden-1", "shared-1"]
    saved(env, related_cases=[])
    assert env.stored_group("case-1")["case_details"]["related_cases"] == ["hidden-1"]


def test_every_case_that_can_not_be_linked_is_refused_alike(env):
    answers = [save(env, related_cases=[target]) for target in ("hidden-1", "missing-1", "team-1", "case-1")]
    assert {response.status_code for response in answers} == {400}
    assert len({response.get_data() for response in answers}) == 1
    # Not even when the case is already linked: that would confirm the guess.
    store(env, related_cases=["hidden-1"])
    assert save(env, related_cases=["hidden-1"]).get_data() == answers[0].get_data()


# --- the record of changes --------------------------------------------------

def test_every_change_is_recorded_once_with_both_values(env):
    saved(env, case_number="C-1", related_cases=["shared-1"])
    saved(env, case_number="C-1")
    assert changes_logged(env) == [{
        "case_number": {"from": "", "to": "C-1"}, "related_cases": {"from": [], "to": ["shared-1"]},
    }]


def test_the_groups_own_feed_does_not_say_what_changed(env):
    env.activity_logs.seed_activity({
        "activity_type": "case_details_changed", "timestamp": "2026-10-01T00:00:00", "user_id": "owner-1",
        "workspace_context": {"group_id": "case-1"}, "case_changes": {"related_cases": {"from": [], "to": ["hidden-1"]}},
    })
    response = env.call("GET", "/api/groups/case-1/insights/activity", query_string={"limit": 10})
    assert response.status_code == 200 and "Changed the case details" in response.get_data(as_text=True)
    assert "hidden-1" not in response.get_data(as_text=True)


def test_control_center_shows_the_values():
    text = str(display.describe_activity({
        "activity_type": "case_details_changed",
        "case_changes": {"status": {"from": "open", "to": "closed"}, "custom": {"from": {}, "to": {"claim": 3}}},
    }))
    assert "open \u2192 closed" in text and "claim: 3" in text


def test_the_browser_fixture_has_the_servers_shape(env):
    from ui_tests.fixtures.case_details import case_answer

    def shape(value):
        if isinstance(value, dict):
            return {name: shape(item) for name, item in value.items()}
        return [shape(value[0])] if isinstance(value, list) and value else type(value).__name__

    saved(env, case_number="C", case_title="T", lead_investigator="L", records_schedule="S", classification="R",
          case_type="Civil", opened_on="2026-05-01", related_cases=["shared-1"], reference_numbers=["R"],
          custom={"court": "District", "claim": 12})
    for user, can_edit in (("owner-1", True), ("member-1", False)):
        env.as_user(user)
        assert shape(read(env)) == shape(case_answer(can_edit))


# --- the disposition date ---------------------------------------------------

@pytest.fixture
def reminders(env, monkeypatch):
    module = sys.modules["functions_case_details"]

    def due(query, parameters, enable_cross_partition_query):
        assert "SELECT VALUE c.id" in query and enable_cross_partition_query is True
        values = {item["name"]: item["value"] for item in parameters}
        return [
            group["id"] for group in env.all_groups() if group.get("workspace_type") == values["@legal"]
            and ((group.get("case_details") or {}).get("disposition_date") or "9999") <= values["@today"]
        ]

    monkeypatch.setattr(env.groups, "query_items", due)
    monkeypatch.setattr(module, "_today", lambda: "2026-12-01")
    return module


def test_a_disposition_date_reminds_once_and_deletes_nothing(env, reminders):
    store(env, disposition_date="2026-12-01")
    before = env.stored_group("case-1")
    assert reminders.remind_due_dispositions_once() == 1
    assert reminders.remind_due_dispositions_once() == 0
    sent, = env.notifications
    assert sent["assignment"] == {"user_ids": ["owner-1", "admin-1"]}
    assert "Review what should happen to its records" in sent["message"]
    after = env.stored_group("case-1")
    assert after["lifecycle"].pop("disposition_reminder")["date"] == "2026-12-01"
    assert {k: v for k, v in after.items() if k != "_etag"} == {k: v for k, v in before.items() if k != "_etag"}
    store(env, disposition_date="2026-11-30")
    assert reminders.remind_due_dispositions_once() == 1


def test_a_reminder_that_fails_is_tried_again_and_stops_no_other(env, reminders, monkeypatch):
    store(env, disposition_date="2026-11-01")
    shared = env.stored_group("shared-1")
    shared["case_details"] = {"disposition_date": "2026-11-01"}
    env.groups.seed(shared)

    def failing(**kwargs):
        if kwargs["metadata"]["group_id"] == "case-1":
            raise RuntimeError("unavailable")
        return env.create_notification(**kwargs)

    monkeypatch.setattr(reminders, "create_notification", failing)
    assert reminders.remind_due_dispositions_once() == 1
    monkeypatch.setattr(reminders, "create_notification", env.create_notification)
    assert reminders.remind_due_dispositions_once() == 1


# --- administrators ---------------------------------------------------------

def test_custom_fields_get_a_lasting_key():
    fields, error = policy.normalize_custom_fields([
        {"label": " Court  name ", "type": "text"}, {"key": "court_name_2", "label": "Judge", "type": "text"},
        {"label": "Court-name", "type": "text"},
    ])
    assert error is None
    assert [(field["key"], field["label"]) for field in fields] == [
        ("court_name", "Court name"), ("court_name_2", "Judge"), ("court_name_3", "Court-name"),
    ]
    renamed, _ = policy.normalize_custom_fields([{**fields[0], "label": "Bench"}])
    assert renamed[0]["key"] == "court_name"


@pytest.mark.parametrize("fields", [
    "x", ["x"], [{"label": "", "type": "text"}], [{"label": "A", "type": "file"}],
    [{"label": "A", "type": "choice", "options": []}], [{"label": "A", "type": "text"}, {"label": "a", "type": "date"}],
    [{"key": "k", "label": "A", "type": "text"}, {"key": "k", "label": "B", "type": "text"}],
])
def test_a_field_that_can_not_be_used_is_refused(fields):
    assert policy.normalize_custom_fields(fields)[0] is None
    # A stored one is left out instead of breaking every case.
    policy.case_custom_fields({"case_custom_fields": fields})


def test_control_center_sorts_by_case_number_and_opened_date(env):
    store(env, case_number="B-2", case_type="civil", opened_on="2026-05-01")
    base = next(row for row in (inventory.group_row(group, 0, 0, None) for group in env.all_groups()) if row["id"] == "case-1")

    def row(row_id, case):
        return {**base, "id": row_id, "case": None if case is None else {**base["case"], **case}}

    rows = [
        row("b", {}), row("a", {"case_number": "a-1", "opened_on": "2026-07-01", "case_type": "Appeal"}),
        row("empty", {"case_number": "", "opened_on": None, "case_type": ""}), row("standard", None),
    ]

    def order(**values):
        return [found["id"] for found in inventory.filter_group_inventory(rows, inventory.parse_group_filters(values))]

    # A group with no value stays at the end whichever way the list runs.
    assert order(sort="case_number") == ["a", "b", "empty", "standard"]
    assert order(sort="case_number", direction="desc") == ["b", "a", "empty", "standard"]
    assert order(sort="opened_on") == ["b", "a", "empty", "standard"]
    assert order(sort="opened_on", direction="desc") == ["a", "b", "empty", "standard"]
    assert inventory.case_summary(rows) == {"total": 3, "types": ["Appeal", "civil"]}


def test_control_center_filters_by_case_fields(env):
    store(env, case_number="C-77", case_type="Civil", status="cold", opened_on="2026-05-01", related_cases=["hidden-1"],
          reference_numbers=["R-1"])
    rows = [inventory.group_row(group, 0, 0, None) for group in env.all_groups()]
    row = next(row for row in rows if row["id"] == "case-1")
    assert set(row["case"]) == set(inventory.CASE_ROW_FIELDS)
    assert "hidden-1" not in str(row) and "R-1" not in str(row)
    assert next(row for row in rows if row["id"] == "team-1")["case"] is None

    def found(**values):
        assert set(values) <= inventory.GROUP_FILTER_KEYS
        return {row["id"] for row in inventory.filter_group_inventory(rows, inventory.parse_group_filters(values))}

    assert found(workspace_type="standard") == {"team-1"}
    assert found(workspace_type="legal", case_status="open") == {"shared-1", "owners-1", "hidden-1"}
    for values in ({"case_status": "cold"}, {"case_type": "civil"}, {"search": "c-77"},
                   {"opened_from": "2026-05-01", "opened_to": "2026-05-01"}):
        assert found(**values) == {"case-1"}, values
    for values in ({"workspace_type": "x"}, {"case_status": "x"}, {"opened_from": "May"}):
        with pytest.raises(inventory.GroupRequestError):
            inventory.parse_group_filters(values)


def test_an_archive_package_copies_the_case_details(env, monkeypatch):
    monkeypatch.delitem(sys.modules, "functions_workspace_archive", raising=False)
    saved(env, case_number="C-9", custom={"claim": 4}, related_cases=["shared-1"])
    files = {}
    try:
        archive = importlib.import_module("functions_workspace_archive")
        writer = type("Files", (), {"json": staticmethod(files.__setitem__)})
        monkeypatch.setattr(archive, "find_group_by_id", env.stored_group)
        archive._write_workspace({}, {"group_id": "case-1"}, writer, None)
    finally:
        sys.modules.pop("functions_workspace_archive", None)
    stored = env.stored_group("case-1")["case_details"]
    assert stored.pop("related_cases") == ["shared-1"]
    assert files["workspace/group.json"]["case_details"] == stored
    # Whoever reads a package may not be a member of a related case, so it says the field is left out.
    assert "shared-1" not in str(files) and "related_cases" in archive.NOT_INCLUDED


def test_only_full_control_center_administrators_reach_the_case_columns_and_filters():
    """A narrower role could learn a value by filtering on it, so it reaches neither."""
    source = (APP / "route_backend_control_center.py").read_text(encoding="utf-8-sig")
    routes = {
        node.name: [ast.unparse(item) for item in node.decorator_list]
        for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef)
        and {"parse_group_filters", "select_group_bulk_ids", "_control_center_group_inventory"}
        & {getattr(call.func, "id", "") for call in ast.walk(node) if isinstance(call, ast.Call)}
        and node.name.startswith("api_")
    }
    assert {"api_v2_control_center_groups", "api_v2_control_center_groups_export",
            "api_v2_control_center_groups_bulk_status", "api_v2_control_center_group_detail"} <= set(routes)
    for name, decorators in routes.items():
        assert "control_center_required('admin')" in decorators, name


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
