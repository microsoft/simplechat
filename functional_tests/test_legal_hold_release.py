#!/usr/bin/env python3
# test_legal_hold_release.py
"""
Functional test for releasing a legal hold with two people.
Version: 1.0.366
Implemented in: 1.0.366

This test ensures that a hold is released only after a different person approves the request, that
who may approve is read from the group's current Owner and Admins with a platform admin as
fallback, that two decisions can't both count, that a request releases only the hold it was made
for, that a legal workspace's hold is never released while a standard group's still is, that an
expired request can't be approved and stays on record, and that other approval types
are still decided by the people they were before. The application modules and routes run offline in
a new process with in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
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

with offline_app_imports(), ExitStack() as stack:
    from flask import Blueprint, Flask
    import functions_activity_logging as activity_logging
    import functions_approvals as approvals
    import functions_authentication as auth
    import functions_group as groups
    import functions_legal_hold as hold
    import route_backend_control_center as control_center
    import route_backend_legal_hold as hold_routes

    settings = {"enable_legal_hold": True, "enable_workspace_conversation_usage_index": True,
                "enable_group_workspaces": True}
    group_rows, approval_rows, activity, notices = Rows(), Rows("group_id"), Rows("user_id"), []
    for target, values in (
        (groups, {"cosmos_groups_container": group_rows, "bump_chat_bootstrap_global_cache_version": Mock()}),
        (approvals, {"cosmos_approvals_container": approval_rows, "get_settings": lambda: settings,
                     "create_notification": lambda **fields: notices.append(fields),
                     "delete_notifications_by_metadata": Mock()}),
        (activity_logging, {"cosmos_activity_logs_container": activity}),
        (hold, {"get_settings": lambda: settings}),
        (hold_routes, {"get_settings": lambda: settings, "get_usage_backfill_status": lambda: {}}),
        (auth, {"get_settings": lambda: settings, "debug_print": lambda *a, **k: None,
                "check_user_access_status": lambda *a, **k: (True, None)}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))

    app = Flask("legal-hold-release")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-only")
    for name, register in (("cc", control_center.register_route_backend_control_center),
                           ("hold", hold_routes.register_route_backend_legal_hold)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    client = _test_client(app)

    def as_user(user_id, *roles):
        sign_in(client, user_id, roles=roles or ("User",), name=user_id.title())

    def group():
        return group_rows.read_item("case", "case")

    def set_admins(*admins):
        group_rows.upsert_item({**group(), "admins": list(admins)})

    def ask(reason="The matter is closed."):
        return client.post("/api/groups/case/legal-hold/release-request", json={"reason": reason})

    def decide(approval_id, action="approve", prefix="/api/approvals"):
        return client.post(f"{prefix}/{approval_id}/{action}", json={"group_id": "case", "comment": "Reviewed"})

    def pending_id():
        return client.get("/api/groups/case/legal-hold").get_json()["release_request"]["id"]

    group_rows.create_item({"id": "case", "name": "Case", "owner": {"id": "olga", "email": "olga@example.test"},
                            "admins": ["adam", "ada"], "documentManagers": ["dora"], "users": [{"userId": "uma"}],
                            "lifecycle": {"note": "kept"}})

    # There is nothing to release until a hold is placed, and only an Owner or Admin can ask.
    as_user("olga")
    check(ask().status_code == 409, "A group that is not on hold can't be released.")
    placed = client.post("/api/groups/case/legal-hold", json={"reason": "Audit", "case_number": "24-1"})
    check(placed.status_code == 201 and placed.get_json()["release_request"] is None, placed.get_data(as_text=True))
    check(ask(" ").status_code == 400 and ask("x" * 1001).status_code == 400, "A release needs a reason of a sensible length.")
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(ask().status_code == 403, f"{person} asked for a release.")
    check(not approval_rows.items, "A refused request was stored.")

    # One request at a time. It tells the people who can decide it, and not the one who asked.
    as_user("olga")
    answer = ask()
    check(answer.status_code == 201, answer.get_data(as_text=True))
    first = answer.get_json()["release_request"]
    check(first["requested_by"] == "Olga" and first["reason"] == "The matter is closed.", str(first))
    check(ask().status_code == 409 and len(approval_rows.items) == 1, "A second pending request was stored.")
    review = [notice for notice in notices if notice["notification_type"] == "approval_request_pending"]
    check([notice["assignment"]["user_ids"] for notice in review] == [["ada", "adam"]], str(review))
    check("group_owner_id" not in review[0]["assignment"], "The requester was told to approve their own request.")
    stored = next(iter(approval_rows.items.values()))
    check(stored["ttl"] == -1 and stored["expires_at"], "The request must expire and stay on record.")

    # The requester can't approve, whatever roles they have. Neither can anyone outside the two groups.
    for roles in (("User",), ("Admin", "ControlCenterAdmin")):
        as_user("olga", *roles)
        check(decide(first["id"]).status_code == 403, f"The requester approved with {roles}.")
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(decide(first["id"]).status_code == 403, f"{person} approved.")
        check(client.get("/api/approvals").get_json()["approvals"] == [], f"{person} saw the request.")
    # An Admin removed after the request was made can't approve it, and one added since can see it.
    set_admins("ada", "abe")
    as_user("adam")
    check(decide(first["id"]).status_code == 403 and client.get("/api/approvals").get_json()["approvals"] == [], "A removed Admin kept their rights.")
    as_user("abe")
    listed = client.get("/api/approvals").get_json()["approvals"]
    check([(row["id"], row["can_approve"], row["can_deny"]) for row in listed] == [(first["id"], True, True)], str(listed))
    check(hold.active_hold(group()) is not None, "A refused approval released the hold.")

    # Two people deciding at once: the one who saves second is told, and the release runs once.
    stale = approvals.get_authorized_approval(first["id"], "case", "ada", ["User"], require_approval_rights=True)
    approved = decide(first["id"])
    check(approved.status_code == 200 and approved.get_json()["execution_result"]["success"] is True, approved.get_data(as_text=True))
    for decision, person in ((approvals.approve_request, ("approver_id", "approver_email", "approver_name")),
                             (approvals.deny_request, ("denier_id", "denier_email", "denier_name"))):
        try:
            decision(approval_id=first["id"], group_id="case", comment="x", approval=deepcopy(stale), **dict.fromkeys(person, "ada"))
        except approvals.ApprovalDecisionConflict:
            pass
        else:
            raise AssertionError(f"{decision.__name__} counted after another decision.")
    as_user("ada")
    check(decide(first["id"]).status_code == 409, "An executed request was approved again.")

    # The hold moves to the group's history with both people, and the rest of the group stays.
    after = group()
    check("hold" not in after["lifecycle"] and after["lifecycle"]["note"] == "kept" and after["name"] == "Case", str(after))
    history = after["lifecycle"]["hold_history"]
    check(len(history) == 1 and history[0]["active"] is False and history[0]["case_number"] == "24-1", str(history))
    check((history[0]["release_requested_by"]["user_id"], history[0]["release_approved_by"]["user_id"]) == ("olga", "abe"), str(history))
    record = next(row for row in activity.items.values() if row["activity_type"] == "legal_hold_released")
    check((record["user_id"], record["legal_hold"]["requested_by"], record["legal_hold"]["case_number"]) == ("abe", stored["requester_email"], "24-1"), str(record))
    check(next(iter(approval_rows.items.values()))["status"] == "executed", "The request must show that it was carried out.")

    # A request is for one hold. If that hold was replaced, approving it leaves the new one.
    as_user("ada")
    check(client.post("/api/groups/case/legal-hold", json={"reason": "Second matter"}).status_code == 201, "A group can be held again.")
    check(ask("Done").status_code == 201, "The second hold can be asked about.")
    second = pending_id()
    current = group()
    current["lifecycle"]["hold"]["placed_at"] = "2027-01-01T00:00:00+00:00"
    group_rows.upsert_item(current)
    check(client.get("/api/groups/case/legal-hold").get_json()["release_request"] is None, "A request for another hold was shown.")
    as_user("root", "Admin")
    answer = decide(second, prefix="/api/admin/control-center/approvals")
    check(answer.status_code == 409 and "nothing was changed" in answer.get_json()["error"], answer.get_data(as_text=True))
    check(hold.active_hold(group())["reason"] == "Second matter", "A stale request released a newer hold.")
    check(approval_rows.read_item(second, "case")["status"] == "failed", "The request must show that it failed.")

    # An expired request can't be approved, no longer blocks a new one, and is denied later, not lost.
    as_user("ada")
    check(ask("Again").status_code == 201, "A failed request must not block a new one.")
    third = pending_id()
    approval_rows.upsert_item({**approval_rows.read_item(third, "case"), "expires_at": "2020-01-01T00:00:00"})
    as_user("olga")
    check(decide(third).status_code == 409 and hold.active_hold(group()), "An expired request was approved.")
    check(ask("Once more").status_code == 201, "An expired request must not block a new one.")
    check(approvals.auto_deny_expired_approvals() == 1 and approval_rows.read_item(third, "case")["status"] == "auto_denied", "The expired request must be closed.")

    # The requester can cancel. A Control Center administrator can ask, and an Owner then approves.
    check(decide(pending_id(), "deny").status_code == 200 and hold.active_hold(group()), "Canceling a request must keep the hold.")
    as_user("root", "Admin", "ControlCenterAdmin")
    asked = client.post("/api/v2/control-center/groups/case/legal-hold/release-request", json={"reason": "Closed"})
    check(asked.status_code == 201, asked.get_data(as_text=True))
    last = asked.get_json()["release_request"]["id"]
    check(decide(last).status_code == 403, "An administrator approved their own request.")
    as_user("olga")
    check(decide(last).status_code == 200 and hold.active_hold(group()) is None, "The Owner's approval must release the hold.")
    check(len(group()["lifecycle"]["hold_history"]) == 2, "Every released hold is kept.")
    listed = client.get("/api/groups/case/legal-hold/history").get_json()["history"]
    check(sorted((row["kind"], row["status"]) for row in listed) == [
        ("placed", "done"), ("placed", "done"), ("release", "denied"), ("release", "done"), ("release", "done"),
        ("release", "expired"), ("release", "failed"),
    ], str(listed))

    # A legal workspace's hold can't be released. New legal workspaces are off in these settings.
    check("enable_legal_workspaces" not in settings, "The rule must not need the feature to be on.")
    as_user("ada")
    check(client.post("/api/groups/case/legal-hold", json={"reason": "Third matter"}).status_code == 201, "The standard group is held again.")
    check(client.get("/api/groups/case/legal-hold").get_json()["release_possible"] is True, "A standard group's hold can be released.")
    check(ask("Done").status_code == 201, "A standard group's release can be asked for.")
    early, requests_before = pending_id(), len(approval_rows.items)
    group_rows.upsert_item({**group(), "workspace_type": "legal"})
    held = group()
    shown = client.get("/api/groups/case/legal-hold").get_json()
    check(shown["release_possible"] is False and shown["release_request"]["id"] == early, str(shown))
    # Approving a request made before the group became legal changes nothing.
    as_user("olga")
    answer = decide(early)
    check(answer.status_code == 409 and "legal workspace" in answer.get_json()["error"], answer.get_data(as_text=True))
    check(group()["lifecycle"] == held["lifecycle"], "An earlier request released a legal workspace's hold.")
    check(approval_rows.read_item(early, "case")["status"] == "failed", "The earlier request must show that it failed.")
    check(sum(row["activity_type"] == "legal_hold_released" for row in activity.items.values()) == 2, "A refused release was recorded as done.")
    # Asking is refused, by an Owner and by an administrator, and stores no request.
    answers = [ask("Closed")]
    as_user("root", "Admin", "ControlCenterAdmin")
    answers.append(client.post("/api/v2/control-center/groups/case/legal-hold/release-request", json={"reason": "Closed"}))
    for answer in answers:
        check(answer.status_code == 409 and "legal workspace" in answer.get_json()["error"], answer.get_data(as_text=True))
    check(len(approval_rows.items) == requests_before, "A refused request was stored.")

    # Other request types: the saved owner decides, and a group Admin does not.
    other = {"id": "x", "group_id": "case", "request_type": "delete_group", "group_owner_id": "olga", "requester_id": "root"}
    check([approvals._can_user_approve(other, person, ["User"]) for person in ("olga", "ada")] == [True, False], "Another type's approvers changed.")
    check([approvals._can_user_view(other, person, ["User"]) for person in ("olga", "ada")] == [True, False], "Another type's readers changed.")
    # The release itself refuses a request without a second person, however it was reached.
    for broken in ({"approved_by_id": "olga"}, {"approved_by_id": ""}, {"status": "pending"}):
        try:
            hold.release_legal_hold({"group_id": "case", "requester_id": "olga", "approved_by_id": "ada", "status": "approved", **broken})
        except PermissionError:
            continue
        raise AssertionError(f"Released with {broken}.")
    print("LEGAL_HOLD_RELEASE_OK")
'''


def test_a_hold_is_released_only_by_two_people():
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300)
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert "LEGAL_HOLD_RELEASE_OK" in result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
