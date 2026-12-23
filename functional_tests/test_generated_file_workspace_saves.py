#!/usr/bin/env python3
# test_generated_file_workspace_saves.py
"""
Functional test for saving generated files to a workspace by each person's choice.
Version: 1.0.372
Implemented in: 1.0.372

This test ensures that a file is saved automatically only for the person who asked for it and only when
they always save, that repeated saves are one save, that Owners, Admins and Document Managers save to
their group directly while other members wait for approval with one notice per conversation, and that the
state both interfaces show comes from the saves recorded on the file.
"""

import importlib.util
import json
import sys
import types
from copy import deepcopy
from pathlib import Path

import pytest

from test_analysis_artifact_publication import APP, publication  # noqa: F401 - the shared publication fixture


GROUP = "fixed-group"
MANAGERS = ("Owner", "Admin", "DocumentManager")


def _load(name):
    spec = importlib.util.spec_from_file_location(name, APP / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def saves(publication, monkeypatch):  # noqa: F811
    """The real workspace saves over the publication fixture's stores."""
    env = publication
    env.settings = {"enable_user_workspace": True, "enable_group_workspaces": True}
    env.users = {"actor": {"display_name": "Avery", "settings": {}}}
    env.approval = {"state": ""}
    env.shared = {}

    def install(name, **attributes):
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)

    monkeypatch.setitem(sys.modules, "functions_artifact_publication", env.module)
    install("functions_settings", get_settings=lambda: env.settings, get_user_settings=lambda user_id: env.users[user_id])
    participation = sys.modules["functions_collaboration_participation"]
    participation.get_collaboration_conversation_for_source = lambda conversation: env.shared
    participation.is_group_collaboration_conversation = (
        lambda conversation: conversation.get("chat_type") == "group_multi_user"
    )
    sys.modules["functions_group"].get_user_role_in_group = lambda group, user_id: env.state["group_role"]
    approvals = sys.modules["functions_generated_file_approvals"]
    approvals.APPROVAL_STATE_PENDING = "pending_approval"
    approvals.get_generated_file_approval_state = lambda message: env.approval["state"]
    def still_waiting(*, parameters, **_options):
        """The other files of one conversation that still wait in the same group."""
        values = {item["name"]: item["value"] for item in parameters}
        return [
            {"id": row["id"]} for row in env.destinations["group"].records.values()
            if row["id"] != values["@document_id"] and row.get("group_id") == values["@scope_id"]
            and row.get("generated_artifact_source_conversation_id") == values["@conversation_id"]
            and row.get("generated_artifact_promotion_status") == "pending_approval"
        ]

    monkeypatch.setattr(env.destinations["group"], "query_items", still_waiting)
    env.saves = _load("functions_workspace_saves")
    return env


def in_group(env):
    env.conversations.put({
        "id": "conversation-1", "user_id": "actor", "chat_type": "group-single-user",
        "context": [{"type": "primary", "scope": "group", "id": GROUP}],
    })


def in_personal(env, chat_type="personal_single_user"):
    env.conversations.put({"id": "conversation-1", "user_id": "actor", "chat_type": chat_type})


def always(env):
    env.users["actor"]["settings"]["artifactSaveMode"] = "always"


def automatic(env):
    env.saves._automatic_save("actor", "conversation-1", "artifact-1")


def state(env):
    return env.saves.read_workspace_saves("actor", "conversation-1", ["artifact-1"])


def save(env, scope="personal", **target):
    return env.saves.save_generated_file(
        "actor", "conversation-1", "artifact-1", {"workspace_scope": scope, **target}, requester_display_name="Avery",
    )


def documents(env, scope="personal"):
    return list(env.destinations[scope].records.values())


# --- The preference -------------------------------------------------------------------------------


@pytest.mark.parametrize("settings", [{}, {"artifactSaveMode": "ask"}, {"artifactSaveMode": "never"}, {"artifactSaveMode": "x"}])
def test_nothing_is_saved_unless_the_person_always_saves(saves, settings):
    in_personal(saves)
    saves.users["actor"]["settings"] = settings
    automatic(saves)
    assert not documents(saves)


def test_always_saves_a_ready_file_once_however_often_it_is_announced(saves):
    in_personal(saves)
    always(saves)
    automatic(saves)
    automatic(saves)
    assert len(documents(saves)) == 1
    assert len(saves.calls["queue"]) == 1
    assert state(saves)["files"]["artifact-1"]["state"] == "saved"


def test_an_automatic_and_a_manual_save_are_the_same_save(saves):
    in_personal(saves)
    always(saves)
    automatic(saves)
    save(saves)
    assert len(documents(saves)) == 1


def test_a_first_turn_waits_until_its_workspace_is_known(saves):
    in_personal(saves, chat_type="new")
    always(saves)
    with pytest.raises(saves.saves._NotSettledYet):
        automatic(saves)
    assert not documents(saves)
    in_group(saves)
    saves.state["group_role"] = "Owner"
    automatic(saves)
    assert not documents(saves, "personal")
    assert len(documents(saves, "group")) == 1


def test_a_workflow_conversation_is_left_to_the_workflows_own_publication(saves):
    in_personal(saves, chat_type="workflow")
    always(saves)
    automatic(saves)
    assert not documents(saves)


def test_a_failed_wait_is_retried_later_and_then_given_up(saves, monkeypatch):
    started = []

    class Timer:
        def __init__(self, delay, function, args):
            started.append((delay, args[1]))

        def start(self):
            """Record only; the test calls the next attempt itself."""

    class App:
        def app_context(self):
            import contextlib
            return contextlib.nullcontext()

    monkeypatch.setattr(saves.saves.threading, "Timer", Timer)
    in_personal(saves, chat_type="new")
    always(saves)
    identity = ("actor", "conversation-1", "artifact-1")
    for attempt in range(len(saves.saves.AUTOMATIC_SAVE_WAITS) + 1):
        saves.saves._run_automatic_save(App(), attempt, identity)
    assert [delay for delay, _next in started] == list(saves.saves.AUTOMATIC_SAVE_WAITS)


# --- What stops a save ----------------------------------------------------------------------------


def test_a_file_waiting_for_download_approval_is_not_saved_and_says_why(saves):
    in_personal(saves)
    always(saves)
    saves.approval["state"] = "pending_approval"
    automatic(saves)
    assert not documents(saves)
    assert state(saves)["files"]["artifact-1"] == {"state": "blocked", "reason_code": "download_approval_pending"}


def test_a_group_that_takes_no_uploads_is_not_saved_to(saves):
    in_group(saves)
    always(saves)
    saves.state.update(group_role="Owner", workspace_status="upload_disabled")
    automatic(saves)
    assert not documents(saves, "group")
    assert state(saves)["files"]["artifact-1"]["reason_code"] == "workspace_uploads_closed"


def test_someone_with_no_workspace_is_told_so(saves):
    in_personal(saves)
    saves.settings["enable_user_workspace"] = False
    answer = state(saves)
    assert answer["destination"] is None
    assert answer["files"]["artifact-1"]["reason_code"] == "no_workspace"


def test_a_file_type_workspaces_do_not_take_is_not_offered(saves):
    in_personal(saves)
    message = saves.messages.records["artifact-1"]
    saves.messages.put({**message, "filename": "archive.bin"})
    assert state(saves)["files"]["artifact-1"]["reason_code"] == "file_type_not_allowed"


# --- Where a file goes ----------------------------------------------------------------------------


def test_a_public_workspace_conversation_saves_to_the_persons_own_workspace(saves):
    in_personal(saves, chat_type="public")
    assert state(saves)["destination"]["workspace_scope"] == "personal"


def test_a_shared_group_conversation_uses_the_shared_conversations_group(saves):
    saves.shared = {"id": "shared-1", "chat_type": "group_multi_user", "scope": {"group_id": GROUP}}
    saves.conversations.put({
        "id": "conversation-1", "user_id": "actor", "chat_type": "personal_single_user",
        "collaboration_conversation_id": "shared-1",
    })
    destination = state(saves)["destination"]
    assert (destination["workspace_scope"], destination["group_id"]) == ("group", GROUP)


# --- Group saves by role --------------------------------------------------------------------------


@pytest.mark.parametrize("role", MANAGERS)
def test_a_manager_saves_to_the_group_directly(saves, role):
    in_group(saves)
    saves.state["group_role"] = role
    assert state(saves)["destination"]["approval_required"] is False
    result = save(saves, "group", group_id=GROUP)
    assert result["publication"]["state"] == "approved"
    assert result["approval_required"] is False
    assert len(saves.calls["queue"]) == 1 and saves.calls["queue"][0]["group_id"] == GROUP
    assert not saves.calls["notify"], "nobody is asked to approve it"
    document = documents(saves, "group")[0]
    assert document["status"] == "Queued for processing"
    assert document["generated_artifact_promotion_status"] == "approved"
    save(saves, "group", group_id=GROUP)
    assert len(saves.calls["queue"]) == 1
    assert state(saves)["files"]["artifact-1"]["state"] == "saved"


def test_another_member_waits_for_approval_with_a_notice(saves):
    in_group(saves)
    assert state(saves)["destination"]["approval_required"] is True
    result = save(saves, "group", group_id=GROUP)
    assert result["publication"]["state"] == "pending_approval"
    assert not saves.calls["queue"]
    assert sorted(note["notification_type"] for note in saves.calls["notify"]) == [
        "approval_request_pending", "approval_request_pending_submitter",
    ]
    assert state(saves)["files"]["artifact-1"] == {
        "state": "waiting_approval", "own": True, "workspace_scope": "group", "group_id": GROUP,
        "document_id": documents(saves, "group")[0]["id"],
    }


def test_a_workflow_publication_by_a_manager_still_waits_for_approval(saves):
    saves.state["group_role"] = "Owner"
    result = saves.module.publish_generated_chat_artifact_for_user(
        "actor", conversation_id="conversation-1", message_id="artifact-1",
        destination={"workspace_scope": "group", "group_id": GROUP}, request_id="workflow:1",
    )
    assert result["publication"]["state"] == "pending_approval"


def test_a_role_gained_later_does_not_release_a_waiting_request(saves):
    in_group(saves)
    save(saves, "group", group_id=GROUP)
    saves.state["group_role"] = "Owner"
    assert save(saves, "group", group_id=GROUP)["publication"]["state"] == "pending_approval"
    assert not saves.calls["queue"]


def _second_file(env):
    message = deepcopy(env.messages.records["artifact-1"])
    message["id"] = "artifact-2"
    message["metadata"].pop(env.module.RECEIPTS_FIELD, None)
    env.messages.put(message)


def test_files_of_one_conversation_share_one_notice_until_all_are_decided(saves):
    in_group(saves)
    save(saves, "group", group_id=GROUP)
    _second_file(saves)
    saves.saves.save_generated_file("actor", "conversation-1", "artifact-2", {"workspace_scope": "group", "group_id": GROUP})
    assert len(saves.calls["notify"]) == 2, "one for the group and one for the person, not one per file"
    waiting = [note for note in saves.notifications.records.values() if note["notification_type"] == "approval_request_pending"]
    assert "document_id" not in waiting[0]["metadata"]

    first, second = documents(saves, "group")
    saves.state["group_role"] = "Owner"
    saves.module.decide_artifact_publication("manager", first, "approved")
    pending = {"approval_request_pending", "approval_request_pending_submitter"}
    assert pending <= {note["notification_type"] for note in saves.notifications.records.values()}
    saves.module.decide_artifact_publication("manager", second, "approved")
    assert not pending & {note["notification_type"] for note in saves.notifications.records.values()}


# --- After a decision -----------------------------------------------------------------------------


@pytest.fixture
def deletable(saves):
    """The delete the publication calls for a rejected or cancelled request."""
    def delete_document_revision(*, user_id, document_id, delete_mode, **scope):
        saves.destinations["group"].records.pop(document_id)

    sys.modules["functions_documents"].delete_document_revision = delete_document_revision
    return saves


def test_a_rejected_file_can_still_go_to_the_persons_own_workspace(deletable):
    in_group(deletable)
    save(deletable, "group", group_id=GROUP)
    deletable.state["group_role"] = "Owner"
    deletable.module.decide_artifact_publication("manager", documents(deletable, "group")[0], "rejected")
    answer = state(deletable)
    assert answer["files"]["artifact-1"]["state"] == "rejected"
    assert answer["personal_available"] is True
    assert save(deletable, "group", group_id=GROUP)["publication"]["state"] == "rejected", "the group's answer stands"
    save(deletable)
    assert state(deletable)["files"]["artifact-1"]["state"] == "saved"


def test_a_cancelled_request_can_be_made_again(deletable):
    in_group(deletable)
    save(deletable, "group", group_id=GROUP)
    assert deletable.saves.cancel_save_request("actor", "conversation-1", "artifact-1") == {"state": "not_saved"}
    assert not documents(deletable, "group")
    assert save(deletable, "group", group_id=GROUP)["publication"]["state"] == "pending_approval"
    assert len(documents(deletable, "group")) == 1


def test_a_deleted_document_is_reported_and_saved_again_only_when_asked(saves):
    in_personal(saves)
    always(saves)
    automatic(saves)
    saves.destinations["personal"].records.clear()
    assert state(saves)["files"]["artifact-1"]["state"] == "removed"
    automatic(saves)
    assert not documents(saves), "an automatic save never brings a deleted document back"
    save(saves)
    assert state(saves)["files"]["artifact-1"]["state"] == "saved"


# --- What the browser is told ---------------------------------------------------------------------


def test_the_state_names_no_storage_and_nobody_elses_personal_save(saves):
    in_personal(saves)
    save(saves)
    text = json.dumps(state(saves))
    assert "blob" not in text and "actor/conversation-1" not in text
    message = saves.messages.records["artifact-1"]
    for receipt in message["metadata"][saves.module.RECEIPTS_FIELD].values():
        receipt["actor_user_id"] = "someone-else"
    assert state(saves)["files"]["artifact-1"] == {"state": "not_saved"}


def test_a_conversation_the_person_cannot_open_answers_nothing(saves):
    with pytest.raises(PermissionError):
        saves.saves.read_workspace_saves("stranger", "conversation-1", ["artifact-1"])


@pytest.mark.parametrize("names", [None, "artifact-1", [1], [""], ["a"] * 101])
def test_the_files_asked_for_are_bounded(saves, names):
    with pytest.raises(ValueError):
        saves.saves.read_workspace_saves("actor", "conversation-1", names)


# --- The group's list of requests -----------------------------------------------------------------


def _requests(monkeypatch, role, rows):
    queries = []

    class Documents:
        def query_items(self, *, query, parameters, **_options):
            values = {item["name"]: item["value"] for item in parameters}
            queries.append((query, values))
            return [
                row for row in rows
                if "@user_id" not in values or row["generated_artifact_requested_by_user_id"] == values["@user_id"]
            ]

    for name, attributes in {
        "config": {"cosmos_group_documents_container": Documents()},
        "functions_group": {"assert_group_role": lambda user_id, group_id, allowed_roles: role},
    }.items():
        module = types.ModuleType(name)
        module.__dict__.update(attributes)
        monkeypatch.setitem(sys.modules, name, module)
    return _load("functions_group_save_requests"), queries


def _row(document_id, conversation, user, at):
    return {
        "id": document_id, "_etag": f"etag-{document_id}", "file_name": f"{document_id} (artifact abc).docx",
        "generated_artifact_original_file_name": f"{document_id}.docx",
        "generated_artifact_source_conversation_id": conversation,
        "generated_artifact_requested_by_user_id": user,
        "generated_artifact_requested_by_display_name": user.title(), "generated_artifact_requested_at": at,
    }


ROWS = [
    _row("b", "conversation-a", "avery", "2026-12-22T10:01:00"),
    _row("a", "conversation-a", "avery", "2026-12-22T10:00:00"),
    _row("c", "conversation-b", "blake", "2026-12-22T10:02:00"),
]


def test_a_manager_sees_every_request_grouped_by_conversation(monkeypatch):
    module, _queries = _requests(monkeypatch, "DocumentManager", ROWS)
    answer = module.list_group_save_requests("manager", GROUP)
    assert answer["can_decide"] is True
    assert [[file["file_name"] for file in group["files"]] for group in answer["groups"]] == [["a.docx", "b.docx"], ["c.docx"]]
    assert "conversation-a" not in json.dumps(answer), "an approver may not be able to open the conversation"


def test_a_member_sees_only_their_own_requests(monkeypatch):
    module, queries = _requests(monkeypatch, "User", ROWS)
    answer = module.list_group_save_requests("blake", GROUP)
    assert answer["can_decide"] is False
    assert [file["document_id"] for group in answer["groups"] for file in group["files"]] == ["c"]
    assert queries[0][1]["@user_id"] == "blake"


# --- Routes ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("file_name, path", [
    ("route_enhanced_citations.py", "/api/chat_artifacts/saves"),
    ("route_enhanced_citations.py", "/api/chat_artifacts/saves/cancel"),
    ("route_backend_group_documents.py", "/api/groups/<group_id>/documents/save-requests"),
])
def test_each_new_route_is_documented_and_needs_a_signed_in_user(file_name, path):
    source = (Path(APP) / file_name).read_text(encoding="utf-8")
    start = source.index(next(quoted for quoted in (f'"{path}"', f"'{path}'") if quoted in source))
    decorators = source[start:source.index("def ", start)]
    assert decorators.index("@swagger_route(security=get_auth_security())") < decorators.index("@login_required")
    assert "@user_required" in decorators


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
