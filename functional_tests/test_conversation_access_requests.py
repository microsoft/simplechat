#!/usr/bin/env python3
# test_conversation_access_requests.py
"""
Functional test for asking to read a group's conversations, approving it and ending the access.
Version: 1.0.440
Implemented in: 1.0.420

This test ensures that only a group's Owner or Admin can ask, that a different person approves under
the setting that says who may, that a person whose own conversation is in the request neither sees nor
decides it nor sees the access, that one approval gives one read-only grant, that people are told when
the setting or the approver says so and in the words the approver read, that a waiting request says
which conversations it covers, that a request can't open more than it named, that access can be ended
by the people who may, and that asking waits for the group's agreement while deciding and ending don't. The application modules and routes run offline in a new process with
in-memory storage.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
SETUP = r'''
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch
from test_support.offline_bootstrap import offline_app_imports
from test_support.orchestration_results import ResultContainer
from test_support.safety_review_harness import _test_client, check, sign_in

class Rows(ResultContainer):
    """In-memory storage. A query matches the named parameters the application uses."""
    def __init__(self, partition="id"):
        super().__init__()
        self.partition_field = partition
    def query_items(self, query="", parameters=(), partition_key=None, **kwargs):
        values = {entry["name"]: entry["value"] for entry in parameters or ()}
        ids = values.get("@conversation_ids")
        rows = [deepcopy(row) for row in self.items.values()
                if partition_key in (None, row.get("group_id"), row.get("scope_key"))
                and values.get("@status") in (None, row.get("status"))
                and values.get("@request_type") in (None, row.get("request_type"))
                and (ids is None or row.get("conversation_id", row["id"]) in ids)]
        for field in ("conversation_id", "accepted_participant_ids"):
            if f"SELECT VALUE c.{field} " in query:
                rows = [row.get(field) for row in rows]
        return iter(rows)

class Notices(Rows):
    def query_items(self, query="", parameters=(), **kwargs):
        values = {entry["name"].lstrip("@"): entry["value"] for entry in parameters or ()}
        return iter([deepcopy(row) for row in self.items.values()
                     if all(row.get(name) == value for name, value in values.items())
                     and ("c.scope = 'assignment'" not in query or row["scope"] == "assignment")])

def ago(days):
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

with offline_app_imports(), ExitStack() as stack:
    from flask import Blueprint, Flask
    import config
    import functions_activity_logging as activity_logging
    import functions_approvals as approvals
    import functions_authentication as auth
    import functions_conversation_access as access
    import functions_conversation_access_requests as requests_module
    import functions_conversation_access_review as review
    import functions_group as groups
    import functions_notifications as notifications
    import route_backend_control_center as control_center
    import route_backend_conversation_access_requests as request_routes

    settings = {"enable_workspace_conversation_usage_index": True, "enable_group_workspaces": True,
                "enable_group_workspace_conversation_visibility": True,
                "enable_workspace_conversation_access_requests": True, "conversation_access_max_days": 45}
    group_rows, approval_rows, activity = Rows(), Rows("group_id"), Rows("user_id")
    agreements = Rows("group_id")
    usage, grants, shared, notice_rows = Rows("scope_key"), Rows("scope_key"), Rows(), Notices("user_id")
    for target, values in (
        (config, {"cosmos_workspace_conversation_usage_container": usage,
                  "cosmos_conversation_access_grants_container": grants,
                  "cosmos_collaboration_conversations_container": shared,
                  "cosmos_workspace_agreements_container": agreements}),
        (groups, {"cosmos_groups_container": group_rows, "bump_chat_bootstrap_global_cache_version": Mock()}),
        (approvals, {"cosmos_approvals_container": approval_rows, "delete_notifications_by_metadata": Mock()}),
        (notifications, {"cosmos_notifications_container": notice_rows}),
        (activity_logging, {"cosmos_activity_logs_container": activity}),
        *((module, {"get_settings": lambda: settings}) for module in (approvals, access, requests_module, review)),
        (auth, {"get_settings": lambda: settings, "debug_print": lambda *a, **k: None,
                "check_user_access_status": lambda *a, **k: (True, None)}),
    ):
        for name, value in values.items():
            stack.enter_context(patch.object(target, name, value))

    app = Flask("conversation-access-requests")
    app.config.update(TESTING=True, SECRET_KEY="offline-test-only")
    for name, register in (("cc", control_center.register_route_backend_control_center),
                           ("requests", request_routes.register_route_backend_conversation_access_requests)):
        blueprint = Blueprint(name, __name__)
        register(blueprint)
        app.register_blueprint(blueprint)
    client = _test_client(app)
    BASE = "/api/workspaces/group/case/conversation-access"

    def as_user(user_id, *roles):
        sign_in(client, user_id, roles=roles or ("User",), name=user_id.title())

    def ask(*ids, base=BASE, **changes):
        coverage = {"mode": "conversations", "conversation_ids": list(ids)} if ids else {"mode": "workspace"}
        return client.post(f"{base}/requests", json={
            "coverage": coverage, "justification": "Payment dispute", "days": 30, "case_number": "24-1", **changes})

    def asked(*ids, **changes):
        answer = ask(*ids, **changes)
        check(answer.status_code == 201, answer.get_data(as_text=True))
        return answer.get_json()["request"]["id"]

    def decide(approval_id, action="approve", prefix="/api/approvals", **extra):
        return client.post(f"{prefix}/{approval_id}/{action}", json={"group_id": "case", "comment": "Reviewed", **extra})

    def seen():
        return [(row["id"], row["can_approve"]) for row in client.get("/api/approvals").get_json()["approvals"]]

    def overview():
        answer = client.get(BASE)
        check(answer.status_code == 200 and answer.headers["Cache-Control"] == "no-store", answer.get_data(as_text=True))
        return answer.get_json()

    def notices(user_id, *roles):
        found = notifications.get_user_notifications(user_id, user_roles=list(roles))["notifications"]
        return [row for row in found if row["notification_type"] in ("approval_request_pending", "conversation_access_approved")]

    def talk(conversation_id, owner, kind="personal", state="active", actors=()):
        usage.create_item({
            "id": f"group:case|{conversation_id}", "scope_key": "group:case", "conversation_id": conversation_id,
            "conversation_kind": kind, "conversation_state": state, "conversation_title": f"Title {conversation_id}",
            "user_id": owner, "user_display_name": owner.title(), "actor_user_ids": list(actors or [owner]), "first_used_at": ago(5)})

    group_rows.create_item({"id": "case", "name": "Case", "status": "active", "owner": {"id": "olga", "email": "olga@example.test"},
                            "admins": ["adam", "ada"], "documentManagers": ["dora"], "users": [{"userId": "uma"}]})
    talk("c1", "sam"); talk("c2", "adam"); talk("c3", "sam", "collaboration"); talk("c4", "sam", state="deleted")
    talk("c5", "sam", "workflow_run")
    shared.create_item({"id": "c3", "accepted_participant_ids": ["sam", "ada", "uma"]})
'''

ASKING = r'''
    # Only the group's Owner and Admins can ask, only here, and only for what the group's list has.
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(ask("c1").status_code == 403 and client.get(BASE).status_code == 403, f"{person} asked.")
    as_user("root", "Admin", "ControlCenterAdmin")
    check(ask("c1").status_code == 403, "An administrator who does not run the group asked.")
    as_user("olga")
    check(ask("c1", base=BASE.replace("/group/", "/public/")).status_code == 404, "A public workspace took a request.")
    for ids, changes in (
        (("c1",), {"justification": " "}), (("c1",), {"justification": "x" * 1001}), (("c1",), {"days": 46}),
        (("c1",), {"days": 0}), (("c1",), {"days": "7"}), (("c1",), {"case_number": "x" * 101}), (("c9",), {}),
        (("c1", "c4"), {}), (("c5",), {}), (tuple(f"n{index}" for index in range(201)), {}), (("c1",), {"coverage": "all"}),
    ):
        check(ask(*ids, **changes).status_code == 400, f"Accepted {ids[:2]} {changes}.")
    check(client.post(f"{BASE}/requests", data="x").status_code == 400, "A body that is not JSON was accepted.")
    settings["enable_workspace_conversation_access_requests"] = False
    check(ask("c1").status_code == 404 and client.get(BASE).status_code == 404, "The feature is off.")
    settings["enable_workspace_conversation_access_requests"] = True
    check(not approval_rows.items and not grants.items, "A refused request was stored.")
    check(overview()["options"] == {"days": [7, 30, 45], "max_conversations": 200}, str(overview()["options"]))

    # A request waits and gives nothing. The same one is not stored twice; a different one is.
    first = asked("c1")
    check(ask("c1").status_code == 409, "The same request was stored twice.")
    check(ask("c3", "c1").status_code == 201, "A request for other conversations is a different request.")
    stored = approval_rows.read_item(first, "case")
    check(stored["ttl"] == -1 and stored["expires_at"] and not grants.items, "A request must wait, expire and stay on record.")
    waiting = {row["id"]: row for row in overview()["requests"]}[first]
    check((waiting["mine"], waiting["can_decide"], waiting["conversation_count"], waiting["days"], waiting["case_number"])
          == (True, False, 1, 30, "24-1"), str(waiting))
    check(waiting["coverage"] == {"mode": "conversations", "conversation_ids": ["c1"], "as_of": None}, str(waiting["coverage"]))
    # "Everything listed" is dated by the server, whatever the browser sends.
    everything = asked(coverage={"mode": "workspace", "as_of": "2099-01-01T00:00:00+00:00"})
    metadata = approval_rows.read_item(everything, "case")["metadata"]
    check(metadata["coverage"]["as_of"] < ago(-1) and metadata["conversation_count"] == 3, str(metadata))
    row = next(row for row in overview()["requests"] if row["id"] == everything)
    check(row["coverage"] == {"mode": "workspace", "conversation_ids": [], "as_of": metadata["coverage"]["as_of"]}, str(row))
    # Adam and Sam have conversations here; Ada and Uma only take part, so they are counted, not named.
    check(metadata["people_to_tell"] == {"count": 4, "names": ["Adam", "Sam"]}, str(metadata["people_to_tell"]))
    check(ask().status_code == 409, "A second request for everything was stored.")
    print("ASKING_OK")
'''

DECIDING = r'''
    # Someone whose conversation is in the request is not told, can't see it and can't decide it: Adam
    # owns c2, and Ada only takes part in the shared c3. Being a platform administrator changes nothing.
    as_user("olga")
    about_adam, about_ada = asked("c2"), asked("c3")
    for person, own, other in (("adam", about_adam, about_ada), ("ada", about_ada, about_adam)):
        for roles in (("User",), ("Admin", "ControlCenterAdmin")):
            as_user(person, *roles)
            check(seen() == [(other, True)], f"{person} {roles} saw {seen()}.")
            check([row["id"] for row in overview()["requests"]] == [other], "The group's page showed it.")
            check([decide(own, action).status_code for action in ("approve", "deny")] == [403, 403], f"{person} decided it.")
            check(client.get(f"/api/approvals/{own}?group_id=case").status_code == 403, f"{person} opened it.")
            told = notices(person, *roles)
            check([row["metadata"]["approval_id"] for row in told] == [other], f"{person} was told: {told}")
            check(not {"user_ids", "excluded_user_ids"} & set(told[0]["assignment"]), "A notice says who else was told or left out.")
    # The person who asked can't approve, whatever roles they have. People outside see nothing.
    for roles in (("User",), ("Admin", "ControlCenterAdmin")):
        as_user("olga", *roles)
        check(decide(about_adam).status_code == 403 and not notices("olga", *roles), f"The requester decided with {roles}.")
    for person in ("dora", "uma", "stranger"):
        as_user(person)
        check(seen() == [] and decide(about_adam).status_code == 403, f"{person} saw or decided a request.")
        check(notices(person) == [], f"{person} was told about a request: a notice for named people went to the whole group.")

    # Who may be the second person. With nobody left in the group, a platform administrator can.
    subject = approval_rows.read_item(about_adam, "case")
    alone = {**subject, "metadata": {**subject["metadata"], "subject_user_ids": ["adam", "ada"]}}
    for rule, group_admin, platform, platform_alone in (
        ("either", True, True, True), ("group", True, False, True), ("platform", False, True, True), ("odd", True, True, True),
    ):
        settings["conversation_access_second_approver"] = rule
        found = (review.can_decide_access_request(subject, "ada", ["User"]), review.can_decide_access_request(subject, "root", ["Admin"]),
                 review.can_decide_access_request(alone, "root", ["ControlCenterAdmin"]))
        check(found == (group_admin, platform, platform_alone), f"{rule}: {found}")
        told = review.access_request_assignment(subject, group_rows.read_item("case", "case"), ["Admin"])
        check((bool(told["user_ids"]), bool(told["roles"])) == (group_admin, platform), f"{rule}: {told}")
        check(review.access_request_assignment(alone, group_rows.read_item("case", "case"), ["Admin"])["roles"] == ["Admin"], rule)
    settings.pop("conversation_access_second_approver")

    # Approving gives one grant, for what was asked and no more. The approver left the box ticked.
    as_user("ada")
    detail = client.get(f"/api/approvals/{about_adam}?group_id=case").get_json()["conversation_access"]
    offered = detail.pop("if_approved")
    check(detail == {"owner_notice": "approver_decides", "grant": None}, str(detail))
    check(offered["days"] == 30 and ago(-29) < offered["expires_at"] < ago(-31), str(offered))
    approved = decide(about_adam)
    check(approved.status_code == 200 and approved.get_json()["execution_result"]["success"] is True, approved.get_data(as_text=True))
    check(decide(about_adam).status_code == 409 and len(grants.items) == 1, "One approval gave access twice.")
    grant = next(iter(grants.items.values()))
    check((grant["grantee"]["user_id"], grant["approved_by"]["user_id"], grant["coverage"], grant["case_number"], grant["owner_notified"])
          == ("olga", "ada", {"mode": "conversations", "conversation_ids": ["c2"]}, "24-1", True), str(grant))
    check(approval_rows.read_item(about_adam, "case")["status"] == "executed", "The request must show that it was carried out.")
    record = next(row for row in activity.items.values() if row["activity_type"] == "conversation_access_granted")
    check(record["user_id"] == "ada", str(record))
    notice = [row for row in notices("adam") if row["notification_type"] == "conversation_access_approved"]
    check(len(notice) == 1 and "Title c2" in notice[0]["message"] and "Olga" not in repr(notice), str(notice))
    check(offered["notice"] == {"title": notice[0]["title"], "message": notice[0]["message"]}, "The approver read other words.")
    decided = client.get(f"/api/approvals/{about_adam}?group_id=case").get_json()["conversation_access"]
    check(decided["if_approved"] is None, "A decided request still says what approving it would do.")

    # Adam knows that someone may read, and still can't see who, or end it.
    path = f"{BASE}/grants/{grant['id']}/end"
    as_user("adam")
    check(overview()["grants"] == [] and client.post(path, json={}).status_code == 404, "The subject saw the access.")
    for person in ("dora", "stranger"):
        as_user(person)
        check(client.post(path, json={}).status_code == 404, f"{person} ended access.")
    as_user("root", "Admin")
    row = client.get(f"/api/approvals/{about_adam}?group_id=case").get_json()["conversation_access"]["grant"]
    check((row["status"], row["can_end"], row["grantee"]["user_id"]) == ("active", True, "olga"), str(row))

    # The approver can say nobody is told; the setting can take that choice away.
    as_user("olga")
    people = lambda: sum(row["notification_type"] == "conversation_access_approved" for row in notice_rows.items.values())
    for rule, choice, told in ((None, False, 0), ("always", False, 1), ("never", True, 0)):
        settings["conversation_access_notify_owner"] = rule
        as_user("olga")
        request_id, before = asked("c1"), people()
        as_user("adam")
        check(decide(request_id, notify_owner=choice).status_code == 200 and people() - before == told, f"{rule} {choice}")
        check(grants.read_item(f"approval:{request_id}", "group:case")["owner_notified"] is bool(told), f"{rule} was not recorded.")
    settings.pop("conversation_access_notify_owner")
    print("DECIDING_OK")
'''

CARRYING_OUT = r'''
    # What changed since the request counts. Each of these gives nothing, says so and marks it failed.
    def refused(change, undo, text, *ids, approver="adam"):
        as_user("olga")
        request_id = asked(*ids)
        change()
        as_user(approver)
        answer = decide(request_id)
        undo()
        check(answer.status_code == 409 and text in answer.get_json()["error"], answer.get_data(as_text=True))
        check(approval_rows.read_item(request_id, "case")["status"] == "failed" and not grants.items, "Access was given.")

    def set_feature(value):
        settings["enable_workspace_conversation_access_requests"] = value
    def set_state(value):
        usage.upsert_item({**usage.read_item("group:case|c1", "group:case"), "conversation_state": value})
    def set_owner(owner):
        group_rows.upsert_item({**group_rows.read_item("case", "case"), "owner": {"id": owner}})
    def take_part(*people):
        shared.upsert_item({"id": "c3", "accepted_participant_ids": list(people)})

    refused(lambda: set_feature(False), lambda: set_feature(True), "not turned on", "c1")
    refused(lambda: set_state("deleted"), lambda: set_state("active"), "deleted", "c1")
    refused(lambda: set_owner("nora"), lambda: set_owner("olga"), "Owner and Admins", "c1")
    refused(lambda: take_part("sam", "adam"), lambda: take_part("sam"), "You took part", "c3")

    # A lowered limit shortens the access instead of refusing it.
    as_user("olga")
    request_id = asked("c1")
    settings["conversation_access_max_days"] = 7
    as_user("adam")
    offered = client.get(f"/api/approvals/{request_id}?group_id=case").get_json()["conversation_access"]["if_approved"]
    check(offered["days"] == 7 and offered["expires_at"] < ago(-8), "The approver was not told about the lowered limit.")
    check(decide(request_id, prefix="/api/approvals").status_code == 200, "A lowered limit blocked the approval.")
    grant = grants.read_item(f"approval:{request_id}", "group:case")
    check(ago(-6) < grant["expires_at"] < ago(-8), grant["expires_at"])

    # Ending it: once, and it works while the feature is off, because it only takes access away.
    path = f"{BASE}/grants/{grant['id']}/end"
    set_feature(False)
    ended = client.post(path, json={"reason": "Done"})
    check(ended.status_code == 200 and ended.get_json()["grant"]["status"] == "revoked", ended.get_data(as_text=True))
    check(client.post(path, json={}).status_code == 409, "Access ended twice.")
    set_feature(True)
    row = overview()["grants"][0]
    check((row["status"], row["ended_by"], row["can_end"]) == ("revoked", "Adam", False), str(row))

    # The reader and an administrator can end it too. A grant past its date is shown as expired.
    for person, roles in (("olga", ("User",)), ("root", ("Admin",))):
        as_user("olga")
        request_id = asked("c1", days=7)
        as_user("adam")
        check(decide(request_id).status_code == 200, "The approval failed.")
        as_user(person, *roles)
        check(client.post(f"{BASE}/grants/approval:{request_id}/end", json={}).status_code == 200, f"{person} could not end access.")
    grants.upsert_item({**grant, "status": "active", "granted_at": ago(9), "expires_at": ago(2)})
    as_user("ada")
    row = next(row for row in overview()["grants"] if row["id"] == grant["id"])
    check((row["status"], row["can_end"]) == ("expired", False), str(row))

    # An expired request can't be approved and does not block a new one. A failed read is not shown.
    as_user("olga")
    late = asked("c1", days=7)
    approval_rows.upsert_item({**approval_rows.read_item(late, "case"), "expires_at": "2020-01-01T00:00:00"})
    check(ask("c1", days=7).status_code == 201, "An expired request blocked a new one.")
    as_user("adam")
    check(decide(late).status_code == 409, "An expired request was approved.")
    with patch.object(usage, "query_items", side_effect=RuntimeError("AccountKey=secret")):
        as_user("olga")
        answer = ask("c3", days=7)
    check(answer.status_code == 503 and "secret" not in answer.get_data(as_text=True), answer.get_data(as_text=True))
    print("CARRYING_OUT_OK")
'''

AGREEMENT = r'''
    import functions_workspace_agreement as agreement
    import functions_workspace_agreement_policy as policy
    settings["enable_group_workspace_agreements"] = True

    def set_text(version):
        group_rows.upsert_item({**group_rows.read_item("case", "case"), "workspace_agreement": {
            "enabled": True, "version": version, "text": f"Words {version}.", "ask_on": ["open"]}})
    def accept(person):
        group = group_rows.read_item("case", "case")
        agreement.record_acceptance(group, person, policy.current_agreement(group, settings))
    def refused(answer, status=403, code="workspace_agreement_required"):
        body = answer.get_json()
        check(answer.status_code == status and body.get("error_code") == code and body["group_id"] == "case", str(body))
        check("secret" not in str(body) and answer.headers["Cache-Control"] == "no-store", str(body))

    # Asking waits for the agreement of the person who asks, and a refused request is not stored.
    set_text(1)
    accept("ada")
    as_user("olga")
    refused(ask("c1"))
    check(not approval_rows.items, "A refused request was stored.")
    accept("olga")
    request_id = asked("c1")

    # Deciding does not: Adam never accepted, and the text changed since Olga asked.
    set_text(2)
    as_user("adam")
    check(decide(request_id).status_code == 200, "The approval waited for an agreement.")
    as_user("olga")
    refused(ask("c3"))

    # Without accepting, the group's Owner and Admins still see the access, and any of them can end it.
    row = next(row for row in overview()["grants"] if row["id"] == f"approval:{request_id}")
    check((row["status"], row["can_end"]) == ("active", True), str(row))
    ended = client.post(f"{BASE}/grants/{row['id']}/end", json={})
    check(ended.status_code == 200 and ended.get_json()["grant"]["status"] == "revoked", ended.get_data(as_text=True))

    # A check that can't be completed is a refusal, and an administrator turning agreements off ends the asking.
    with patch.object(agreements, "read_item", side_effect=RuntimeError("AccountKey=secret")):
        refused(ask("c3"), 503, "workspace_agreement_unavailable")
        settings["enable_group_workspace_agreements"] = False
        check(ask("c3").status_code == 201, "A group without an agreement was refused.")
    print("AGREEMENT_OK")
'''


@pytest.mark.parametrize("name, scenario", [("ASKING", ASKING), ("DECIDING", DECIDING), ("CARRYING_OUT", CARRYING_OUT), ("AGREEMENT", AGREEMENT)],
                         ids=["asking", "deciding", "carrying-out", "agreement"])
def test_access_needs_two_people_and_can_be_ended(name, scenario):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(APP), str(ROOT / "functional_tests")])}
    result = subprocess.run(
        [sys.executable, "-c", SETUP + scenario], cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
    assert f"{name}_OK" in result.stdout


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
