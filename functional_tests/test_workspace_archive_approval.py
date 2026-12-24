#!/usr/bin/env python3
# test_workspace_archive_approval.py
"""
Functional test for archiving a group with two people.
Version: 1.0.441
Implemented in: 1.0.441

This test ensures that an archive starts only after a different person approves the request, that
who may ask and approve is read from the group's current Owner and Admins and the administrators,
that one approval starts one package, that the group is read-only and can't be deleted or reopened
until the archive ends, that stopping it puts the group back, that gaps are accepted by someone
other than the requester, that a request whose terms changed fails without touching the group, and
that a legal workspace's case is archived with its group and gets its status back.
The application modules and routes run offline in a new process with in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))

from functions_workspace_archive_state import (  # noqa: E402
    begin_archive, close_archive, follow_status_change, update_archive,
)

PROBE = r'''
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import Mock, patch
from test_support.offline_bootstrap import offline_app_imports
from test_support.orchestration_results import ResultContainer
from test_support.safety_review_harness import _test_client, check, sign_in

class Rows(ResultContainer):
    """In-memory storage. A query matches the plain equality parameters the approvals code uses."""
    def __init__(self, partition="id"):
        super().__init__()
        self.partition_field = partition
    def query_items(self, query="", parameters=(), partition_key=None, **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        return iter([deepcopy(row) for row in self.items.values()
                     if partition_key in (None, row.get("group_id"))
                     and values.get("@status") in (None, row.get("status"))
                     and values.get("@request_type") in (None, row.get("request_type"))])

class Groups(Rows):
    """Group storage that also answers which groups are held or being archived."""
    def query_items(self, query="", parameters=(), **kwargs):
        if "VALUE c.id" not in query:
            return super().query_items(query=query, parameters=parameters, **kwargs)
        unfinished = {entry["name"]: entry["value"] for entry in parameters}["@unfinished"]
        lifecycles = [(row["id"], row.get("lifecycle") or {}) for row in self.items.values()]
        return iter([group_id for group_id, lifecycle in lifecycles
                     if (lifecycle.get("archive") or {}).get("state") in unfinished
                     or "hold.active" in query and (lifecycle.get("hold") or {}).get("active") is True])

with offline_app_imports(), ExitStack() as stack:
    from flask import Blueprint, Flask
    import config
    import functions_activity_logging as activity_logging
    import functions_approvals as approvals
    import functions_authentication as auth
    import functions_group as groups
    import functions_legal_hold as hold
    import functions_workspace_archive as archive
    import functions_workspace_archive_approval as archive_approval
    import route_backend_control_center as control_center
    import route_backend_groups as group_routes
    import route_backend_workspace_archive as archive_routes
    from functions_data_management import DataManagementSettingsValidationError

    settings = {"enable_workspace_archive": True, "enable_legal_hold": True, "enable_group_workspaces": True,
                "enable_workspace_conversation_usage_index": True}
    group_rows, approval_rows, activity, jobs, notices = Groups(), Rows("group_id"), Rows(), Rows(), []
    storage, submitted = [None], []

    def queue(operation, requested_by, requested_by_email, options, occurrence_id):
        if (occurrence_id, occurrence_id) not in jobs.items:
            jobs.create_item({"id": occurrence_id, "operation": operation, "status": "queued", "archive_plan": options["archive_plan"]})
        return jobs.read_item(occurrence_id, occurrence_id)

    def need_storage():
        if storage[0]:
            raise storage[0]

    def cancel(job_id, requested_by, requested_by_email):
        jobs.upsert_item({**jobs.read_item(job_id, job_id), "status": "canceled", "cancel_requested_by": requested_by})
        archive_approval.after_archive_job(jobs.read_item(job_id, job_id))

    unfinished = lambda **call: iter([row for row in jobs.items.values() if row["status"] in ("queued", "running")])
    everywhere = {"get_settings": lambda: settings}
    for target, values in (
        (config, {"cosmos_groups_container": group_rows, "cosmos_approvals_container": approval_rows,
                  "cosmos_data_management_jobs_container": jobs}),
        (groups, {"cosmos_groups_container": group_rows, "bump_chat_bootstrap_global_cache_version": Mock()}),
        (approvals, {"cosmos_approvals_container": approval_rows, **everywhere,
                     "create_notification": lambda **fields: notices.append(fields), "delete_notifications_by_metadata": Mock()}),
        (activity_logging, {"cosmos_activity_logs_container": activity}),
        (hold, everywhere), (archive_routes, {**everywhere, "require_workspace_archive_storage": need_storage,
                                              "request_data_management_job_cancellation": cancel}),
        (archive, {**everywhere, "get_usage_backfill_status": lambda: {"full_completed_at": "2026-12-01", "counts": {}}}),
        (archive_approval, {**everywhere, "create_notification": lambda **fields: notices.append(fields)}),
        (control_center, {"queue_data_management_job": queue, "require_workspace_archive_storage": need_storage,
                          "cosmos_groups_container": group_rows,
                          "submit_data_management_job": lambda app, job_id: submitted.append(job_id)}),
        (auth, {**everywhere, "debug_print": lambda *a, **k: None, "check_user_access_status": lambda *a, **k: (True, None)}),
        (jobs, {"query_items": unfinished}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))

    app = Flask("workspace-archive-approval")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-only")
    for name, register in (("cc", control_center.register_route_backend_control_center),
                           ("groups", group_routes.register_route_backend_groups),
                           ("archive", archive_routes.register_route_backend_workspace_archive)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    client = _test_client(app)

    def as_user(user_id, *roles):
        sign_in(client, user_id, roles=roles or ("User",), name=user_id.title())

    def as_admin(user_id="root"):
        as_user(user_id, "Admin", "ControlCenterAdmin")

    def group():
        return group_rows.read_item("case", "case")

    def state():
        return ((group().get("lifecycle") or {}).get("archive") or {}).get("state")

    def change(name, base="/api/groups/case/archive", **body):
        return client.post(f"{base}/{name}", json=body)

    def view():
        return client.get("/api/groups/case/archive").get_json()

    def decide(approval_id, action="approve", prefix="/api/approvals"):
        return client.post(f"{prefix}/{approval_id}/{action}", json={"group_id": "case", "comment": "Reviewed"})

    def set_status(status):
        return client.put("/api/admin/control-center/groups/case/status", json={"status": status, "reason": "Test"})

    def finish(archive_id, gaps=0):
        jobs.upsert_item({**jobs.read_item(archive_id, archive_id), "status": "completed", "archive_state": {"failed_items": [], "gaps": [{"kind": "documents", "id": "v1", "reason": "original_missing"}] * gaps,
            "phase": "done", "verification": {"verified": True}, "manifest_sha256": "f" * 64, "gap_count": gaps, "sealed_at": "today"}})
        archive_approval.after_archive_job(jobs.read_item(archive_id, archive_id))

    group_rows.create_item({"id": "case", "name": "Case", "owner": {"id": "olga", "email": "olga@example.test"},
                            "admins": ["adam", "ada"], "documentManagers": ["dora"], "users": [{"userId": "uma"}], "status": "active"})

    # Asking needs a role, a reason and a place for the package. It changes nothing on the group.
    before = group()
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(change("request", reason="Closed").status_code == 403, f"{person} asked for an archive.")
    as_user("ada")
    check(change("request", reason=" ").status_code == 400, "An archive needs a reason.")
    storage[0] = DataManagementSettingsValidationError("Set up backup storage in Data Management first.")
    check(change("request", reason="Closed").status_code == 409 and not approval_rows.items, "A request was stored without storage.")
    storage[0] = None
    asked = change("request", reason="Closed", case_number="24-1")
    check(asked.status_code == 201, asked.get_data(as_text=True))
    first = asked.get_json()["request"]
    check((first["reason"], first["case_number"], first["legal_hold"], first["requested_by"]) == ("Closed", "24-1", "will_be_placed", "Ada"), str(first))
    check(asked.get_json()["archive"] is None and group() == before and not jobs.items, "Asking changed the group.")
    check(change("request", reason="Again").status_code == 409, "A second pending request was stored.")
    stored = next(iter(approval_rows.items.values()))
    check(stored["request_type"] == "archive_workspace" and stored["ttl"] == -1 and stored["expires_at"], str(stored))

    # The requester can't approve, whatever roles they have, and neither can anyone outside the two groups.
    for roles in (("User",), ("Admin", "ControlCenterAdmin")):
        as_user("ada", *roles)
        check(decide(first["id"]).status_code == 403, f"The requester approved with {roles}.")
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(decide(first["id"]).status_code == 403, f"{person} approved.")
        check(client.get("/api/approvals").get_json()["approvals"] == [], f"{person} saw the request.")
    # An Admin removed since the request was made can't approve it.
    group_rows.upsert_item({**group(), "admins": ["ada"]})
    as_user("adam")
    check(decide(first["id"]).status_code == 403, "A removed Admin kept their rights.")
    check(state() is None and not jobs.items, "A refused approval started an archive.")

    # One approval locks the group, places the hold and starts the one package it names.
    as_user("olga")
    approved = decide(first["id"])
    check(approved.status_code == 200 and approved.get_json()["execution_result"]["success"] is True, approved.get_data(as_text=True))
    package = stored["metadata"]["archive_id"]
    check(list(jobs.items) == [(package, package)] and submitted == [package], str((list(jobs.items), submitted)))
    check(group()["status"] == "locked" and state() == "archiving" and hold.active_hold(group())["case_number"] == "24-1", str(group()))
    check("24-1" not in str(group()["statusHistory"]) and "Closed" not in str(group()["statusHistory"]), "Case details are in the status history.")
    plan = jobs.read_item(package, package)["archive_plan"]
    check((plan["requested_by"]["user_id"], plan["approved_by"]["user_id"], plan["approval_id"]) == ("ada", "olga", first["id"]), str(plan))
    check(approval_rows.read_item(first["id"], "case")["status"] == "executed", "The request must show that it was carried out.")
    check(decide(first["id"]).status_code == 409 and len(jobs.items) == 1, "An executed request ran again.")
    check(change("request", reason="Another").status_code == 409, "A group that is being archived was asked about again.")

    # Until it ends, the status can't change, the group can't be deleted, and its content can't change.
    settings["enable_legal_hold"] = False
    as_admin()
    for status in ("active", "inactive", "upload_disabled"):
        check(set_status(status).status_code == 409 and group()["status"] == "locked", f"The status changed to {status}.")
    as_user("olga")
    check(client.delete("/api/groups/case").status_code == 409 and group(), "A group was deleted while it was being archived.")
    for refused in (hold.assert_group_editable, hold.assert_group_data_deletable):
        try:
            refused("case")
        except hold.LegalHoldRefusal:
            continue
        raise AssertionError(f"{refused.__name__} let a change through.")
    check(set(archive_approval.workspace_archive_setting_errors({"enable_workspace_archive": False}, settings)) == {"enable_workspace_archive"}, "The setting was turned off mid-archive.")
    check(archive_approval.workspace_archive_setting_errors({"enable_workspace_archive": True}, settings) == {}, "Saving other settings was refused.")
    settings["enable_legal_hold"] = True

    # Stopping puts the group back, keeps the hold, and leaves a record. A stale page can't stop another archive.
    check(change("stop", archive_id="another").status_code == 409 and state() == "archiving", "A stale page stopped the archive.")
    check(change("stop", archive_id=package).status_code == 202, "The Owner must be able to stop it.")
    check(group()["status"] == "active" and state() is None and hold.active_hold(group()), str(group()))
    check(group()["lifecycle"]["archive_history"][0]["outcome"] == "stopped", str(group()["lifecycle"]))

    # An administrator can ask, and an Owner or Admin approves. The hold is there already.
    base = "/api/v2/control-center/groups/case/archive"
    as_admin()
    second = change("request", base, reason="Closed again").get_json()["request"]
    check(second["legal_hold"] == "already_placed", str(second))
    check(decide(second["id"], prefix="/api/admin/control-center/approvals").status_code == 403, "An administrator approved their own request.")
    as_user("ada")
    check(decide(second["id"]).status_code == 200 and len(jobs.items) == 2, "An Admin's approval must start it.")
    package = view()["archive"]["archive_id"]
    check("location" not in view()["package"], "A group page was told where packages are stored.")

    # A package with gaps waits for someone other than the requester.
    finish(package, gaps=2)
    as_admin()
    check(client.get(base).get_json()["archive"]["can_accept_gaps"] is False, "The requester was offered the gaps.")
    check(change("accept-gaps", base, archive_id=package).status_code == 403 and state() == "gaps", "The requester accepted the gaps.")
    check(set_status("active").status_code == 409, "The status changed while gaps were waiting.")
    as_user("olga")
    check(view()["archive"]["can_accept_gaps"] is True, "The Owner was not offered the gaps.")
    answer = change("accept-gaps", archive_id=package)
    check(answer.status_code == 200 and answer.get_json()["archive"]["state"] == "archived", answer.get_data(as_text=True))
    check(answer.get_json()["archive"]["manifest_sha256"] == "f" * 64 and group()["status"] == "locked", "The group must keep its package's hash.")
    check(change("stop", archive_id=package).status_code == 409, "A finished archive was stopped.")
    check(change("request", reason="More").status_code == 409, "An archived group was asked about again.")
    try:
        hold.assert_group_editable("case")
        raise AssertionError("An archived group was changed.")
    except hold.GroupArchivedError:
        pass

    # The people who archive a group can't open it again. Only a Control Center administrator can.
    for person in ("olga", "ada", "dora", "uma"):
        as_user(person)
        check(set_status("active").status_code == 403, f"{person} opened an archived group.")
        client.patch("/api/groups/case", json={"name": "Case", "description": "", "status": "active"})
        check(group()["status"] == "locked" and state() == "archived", f"{person} changed the status another way.")

    # Making it inactive keeps it archived. Opening it again is recorded, and it can then be archived again.
    as_admin()
    check(set_status("inactive").status_code == 200 and state() == "archived", "An inactive group lost its archive.")
    check(set_status("active").status_code == 200 and state() is None, "The group was not opened again.")
    check([entry["outcome"] for entry in group()["lifecycle"]["archive_history"]] == ["stopped", "reopened"], str(group()["lifecycle"]))
    ended = group()["lifecycle"]["archive_history"][-1]
    check((ended["archive_id"], ended["manifest_sha256"], ended["requested_by"]["user_id"], ended["approved_by"]["user_id"],
           ended["gaps_accepted_by"]["user_id"], ended["closed_by"]["user_id"], bool(ended["closed_at"]))
          == (package, "f" * 64, "root", "ada", "olga", "root", True), str(ended))
    shown = client.get(base).get_json()
    check(shown["archive"] is None and shown["package"] is None, f"A reopened group still looks archived: {shown}")
    hold.assert_group_editable("case")
    as_user("olga")
    for change_name in ("stop", "accept-gaps"):
        check(change(change_name, archive_id=package).status_code == 409 and state() is None, f"{change_name} worked on a closed archive.")

    # What changed since the request was made stops the start: the approval fails and the group stays open.
    group_rows.upsert_item({**group(), "lifecycle": {}})
    as_user("ada")
    third = change("request", reason="Third").get_json()["request"]["id"]
    settings["enable_legal_hold"] = False
    as_user("olga")
    answer = decide(third)
    check(answer.status_code == 409 and "turned off" in answer.get_json()["error"], answer.get_data(as_text=True))
    check(group()["status"] == "active" and state() is None and len(jobs.items) == 2, "A failed approval changed the group.")
    check(approval_rows.read_item(third, "case")["status"] == "failed", "The request must show that it failed.")
    # With legal hold off the request says so, and no hold is placed.
    fourth = change("request", reason="Fourth").get_json()["request"]
    check(fourth["legal_hold"] == "turned_off", str(fourth))
    # An expired request can't be approved.
    approval_rows.upsert_item({**approval_rows.read_item(fourth["id"], "case"), "expires_at": "2020-01-01T00:00:00"})
    as_user("ada")
    check(decide(fourth["id"]).status_code == 409 and state() is None, "An expired request was approved.")
    fifth = change("request", reason="Fifth").get_json()["request"]["id"]
    as_user("olga")
    check(decide(fifth, "deny").status_code == 200 and state() is None and len(jobs.items) == 2, "A denied request started an archive.")

    recorded = [row["activity_type"] for row in activity.items.values() if row["activity_type"].startswith("workspace_archive_")]
    for event, times in (("requested", 5), ("approved", 2), ("canceled", 1), ("gaps_accepted", 1), ("archived", 1)):
        check(recorded.count(f"workspace_archive_{event}") == times, f"{event}: {recorded}")
    print("WORKSPACE_ARCHIVE_APPROVAL_OK")
'''


def test_a_group_is_archived_only_by_two_people():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert "WORKSPACE_ARCHIVE_APPROVAL_OK" in result.stdout


BY = {"user_id": "root", "email": "root@example.test"}


@pytest.mark.parametrize("stored, earlier", [
    ({"case_number": "24-1", "status": "closed", "closed_on": "2026-12-01"}, "closed"),
    ({"case_number": "24-1", "status": "cold"}, "cold"),
    (None, "open"),
])
def test_a_legal_case_is_archived_with_its_group(stored, earlier):
    group = {"id": "case", "workspace_type": "legal", "status": "active", "lifecycle": {"legal": {"since": "x"}}}
    if stored:
        group["case_details"] = dict(stored)
    begin_archive(group, {"archive_id": "a"}, by=BY, at="1")
    update_archive(group, state="gaps")
    assert group.get("case_details") == stored, "The case is not archived until the archive is finished."

    update_archive(group, state="archived", finished_at="2")
    assert group["case_details"] == {**(stored or {}), "status": "archived"}
    update_archive(group, manifest_sha256="f")
    assert group["lifecycle"]["archive"]["previous_case_status"] == earlier

    follow_status_change(group, "inactive", by=BY, at="3")
    assert group["case_details"]["status"] == "archived"
    follow_status_change(group, "active", by=BY, at="4")
    assert group["case_details"] == {**(stored or {}), "status": earlier}
    assert group["lifecycle"]["legal"] == {"since": "x"} and "archive" not in group["lifecycle"]


def test_stopping_an_archive_leaves_the_case_alone_and_a_standard_group_has_none():
    case = {"id": "case", "workspace_type": "legal", "status": "active", "case_details": {"status": "cold"}}
    begin_archive(case, {"archive_id": "a"}, by=BY, at="1")
    close_archive(case, "stopped", by=BY, at="2")
    assert case["case_details"] == {"status": "cold"} and case["status"] == "active"

    standard = {"id": "team", "status": "active"}
    begin_archive(standard, {"archive_id": "a"}, by=BY, at="1")
    update_archive(standard, state="archived")
    assert "case_details" not in standard and "previous_case_status" not in standard["lifecycle"]["archive"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
