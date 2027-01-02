#!/usr/bin/env python3
# test_workspace_agreement.py
"""
Functional test for workspace agreements.
Version: 1.0.479
Implemented in: 1.0.440

This test ensures that a member can't read, add to or chat with a group's documents before accepting
its agreement; that a new text is a new version everyone accepts again; that an acceptance names the
exact text and is never made for someone else; that a legal workspace always has an agreement; that a
check that can't be completed refuses; that a search of everything leaves an unaccepted group out
while one the person picked is refused; and that every membership check which doesn't ask for the
agreement is listed here with the reason.
"""

import ast
import copy
import sys
from pathlib import Path

import pytest

from test_support.group_settings_harness import group_settings_environment

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
for candidate in (ROOT / "ui_tests" / "fixtures", ROOT / "ui_tests", ROOT, APP):
    sys.path.insert(0, str(candidate))

import functions_control_center_activity_display as display  # noqa: E402
import functions_workspace_agreement_policy as policy  # noqa: E402

PATH = "/api/groups/team-1/agreement"
CASE = "/api/groups/case-1/agreement"
LEGAL = {"workspace_type": "legal", "lifecycle": {"legal": {"since": "2026-09-01T00:00:00+00:00"}, "hold": {"active": True}}}
ROLES = ("Owner", "Admin", "DocumentManager", "User")


@pytest.fixture(scope="module")
def module_env():
    with group_settings_environment() as env:
        yield env


@pytest.fixture
def env(module_env):
    module_env.reset()
    module_env.settings["enable_group_workspace_agreements"] = True
    module_env.seed_group("team-1", "Team one", status="active")
    module_env.seed_group("other-1", "Other team", status="active")
    module_env.seed_group("case-1", "Case one", status="active", **copy.deepcopy(LEGAL))
    module_env.as_user("owner-1")
    yield module_env
    module_env.reset()


def read(env, path=PATH):
    response = env.call("GET", path)
    assert response.status_code == 200, response.get_json()
    assert response.headers["Cache-Control"] == "no-store"
    return response.get_json()


def save(env, path=PATH, revision=None, **changes):
    return env.call("PATCH", path, {"revision": revision or read(env, path)["revision"], **changes})


def write_agreement(env, **changes):
    response = save(env, **{"enabled": True, "text": "Be careful.", **changes})
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def accept(env, path=PATH, shown=None):
    shown = shown or read(env, path)["agreement"]
    return env.call("POST", f"{path}/accept", {"version": shown["version"], "text_sha256": shown["text_sha256"]})


def check(user_id, moment, group_id="team-1"):
    return sys.modules["functions_group"].assert_group_role(user_id, group_id, allowed_roles=ROLES, agreement=moment)


# --- who writes it ----------------------------------------------------------

def test_only_the_owner_changes_it_and_members_read_the_text(env):
    write_agreement(env)
    for user in ("admin-1", "manager-1", "member-1"):
        env.as_user(user)
        shown = read(env)
        assert shown["agreement"]["text"] == "Be careful." and shown["can_edit"] is False
        assert "editor" not in shown and "revision" not in shown
        assert save(env, revision="x", text="Mine").get_json()["error_code"] == "group_owner_required"
    env.as_user("outsider-1")
    for method, path, body in (("GET", PATH, None), ("POST", f"{PATH}/accept", {"version": 1, "text_sha256": "x"})):
        response = env.call(method, path, body) if body else env.call(method, path)
        assert response.status_code == 403 and "careful" not in response.get_data(as_text=True)


def test_an_agreement_is_off_until_an_administrator_and_the_owner_turn_it_on(env):
    assert read(env)["agreement"] is None
    assert check("member-1", "open") == "User"
    write_agreement(env)
    env.settings["enable_group_workspace_agreements"] = False
    assert read(env)["agreement"] is None and check("member-1", "open") == "User"
    assert save(env, text="New").get_json()["error_code"] == "workspace_agreements_disabled"
    env.settings["enable_group_workspace_agreements"] = True
    with pytest.raises(PermissionError):
        check("member-1", "open")


@pytest.mark.parametrize("changes", [
    {"text": ""}, {"text": 7}, {"text": "x" * 20001}, {"ask_on": []}, {"ask_on": ["later"]}, {"enabled": "yes"},
    {"version": 9}, {},
])
def test_a_bad_change_changes_nothing(env, changes):
    before = env.stored_group("team-1")
    assert save(env, **changes).status_code == 400
    assert env.stored_group("team-1") == before


def test_a_stale_save_is_refused(env):
    revision = read(env)["revision"]
    write_agreement(env)
    assert save(env, revision=revision, text="Second").get_json()["error_code"] == "group_settings_changed"


# --- accepting --------------------------------------------------------------

def test_nothing_opens_until_the_person_accepts_and_a_new_text_asks_again(env):
    write_agreement(env)
    for user in ("owner-1", "member-1"):
        for moment in policy.ASK_ON:
            with pytest.raises(policy.WorkspaceAgreementRequired) as refused:
                check(user, moment)
            assert refused.value.payload() == {
                "error": "Open Team one and accept its agreement, then try again.",
                "error_code": "workspace_agreement_required", "group_id": "team-1",
            }
    env.as_user("member-1")
    answer = accept(env)
    assert answer.status_code == 200 and answer.get_json()["agreement"]["accepted"] is True
    assert check("member-1", "open") == "User"
    with pytest.raises(PermissionError):
        check("owner-1", "open")

    env.as_user("owner-1")
    assert write_agreement(env, text="Be more careful.")["agreement"]["version"] == 2
    with pytest.raises(PermissionError):
        check("member-1", "open")
    # Changing when it is asked is not a new text.
    env.as_user("member-1")
    accept(env)
    env.as_user("owner-1")
    assert write_agreement(env, text="Be more careful.", ask_on=["chat"])["agreement"]["version"] == 2
    assert check("member-1", "chat") == "User"


def test_each_acceptance_keeps_its_version_and_its_words(env):
    write_agreement(env)
    env.as_user("member-1")
    accept(env)
    accept(env)
    record, = env.agreements.records.values()
    assert (record["group_id"], record["user_id"], record["version"], record["text"]) == ("team-1", "member-1", 1, "Be careful.")
    assert record["accepted_at"]
    assert record["text_sha256"] == policy.text_sha256("Be careful.")
    # Another server has nothing remembered, so it reads the stored acceptance.
    env.accepted_cache.clear()
    env.agreements.calls.clear()
    assert check("member-1", "open") == "User"
    assert [call[0] for call in env.agreements.calls] == ["read_item"]


def test_a_person_accepts_only_the_text_they_were_shown(env):
    shown = write_agreement(env)["agreement"]
    write_agreement(env, text="Changed.")
    assert accept(env, shown=shown).get_json()["error_code"] == "workspace_agreement_changed"
    assert not env.agreements.records
    current = read(env)["agreement"]
    refused = env.call("POST", f"{PATH}/accept", {
        "version": current["version"], "text_sha256": current["text_sha256"], "user_id": "member-1",
    })
    assert refused.status_code == 400 and not env.agreements.records


def test_a_check_that_can_not_be_completed_refuses(env, monkeypatch):
    write_agreement(env)

    def broken(*args, **kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(env.agreements, "read_item", broken)
    with pytest.raises(policy.WorkspaceAgreementUnavailable) as refused:
        check("member-1", "open")
    assert refused.value.status_code == 503


@pytest.mark.parametrize("asked,refused", [
    (["open"], {"open", "upload", "chat"}), (["upload"], {"upload"}), (["chat"], {"chat"}),
])
def test_it_is_asked_when_the_owner_said(env, asked, refused):
    write_agreement(env, ask_on=asked)
    for moment in policy.ASK_ON:
        if moment in refused:
            with pytest.raises(PermissionError):
                check("member-1", moment)
        else:
            assert check("member-1", moment) == "User"
    # Someone who isn't a member is told that, and nothing about an agreement.
    with pytest.raises(PermissionError) as error:
        check("outsider-1", "open")
    assert not isinstance(error.value, policy.WorkspaceAgreementError)


# --- a legal workspace ------------------------------------------------------

def test_a_legal_workspace_always_has_one(env):
    env.settings["enable_group_workspace_agreements"] = False
    shown = read(env, CASE)
    assert shown["required"] is True and shown["can_edit"] is True
    assert (shown["agreement"]["version"], shown["agreement"]["text"]) == (
        1, f"{policy.DEFAULT_LEGAL_AGREEMENT_TEXT}\n\n{policy.CASE_READING_SENTENCE}",
    )
    assert shown["agreement"]["ask_on"] == list(policy.ASK_ON)
    with pytest.raises(PermissionError):
        check("member-1", "open", "case-1")
    for changes in ({"enabled": False}, {"ask_on": ["chat"]}):
        assert save(env, CASE, **changes).status_code == 400
    assert save(env, CASE, text="For this case.").get_json()["agreement"]["version"] == 2
    # Whatever is stored, it applies.
    group = env.stored_group("case-1")
    group["workspace_agreement"].update(enabled=False, ask_on=["chat"])
    env.groups.seed(group)
    assert read(env, CASE)["agreement"]["ask_on"] == list(policy.ASK_ON)


def test_a_changed_default_text_is_not_already_accepted():
    old = {"version": 1, "text_sha256": policy.text_sha256("old")}
    assert policy.acceptance_id("u", old) != policy.acceptance_id("u", {**old, "text_sha256": policy.text_sha256("new")})


def test_the_case_details_wait_for_the_agreement(env):
    env.as_user("member-1")
    response = env.call("GET", "/api/groups/case-1/case-details")
    assert response.status_code == 403
    assert response.get_json()["error_code"] == "workspace_agreement_required"
    accept(env, CASE)
    assert env.call("GET", "/api/groups/case-1/case-details").status_code == 200


def test_an_owners_text_is_kept_when_the_default_changes(env, monkeypatch):
    save(env, CASE, text="For this case.")
    assert read(env, CASE)["editor"]["default"] == {"text": policy.DEFAULT_LEGAL_AGREEMENT_TEXT, "changed": False}
    for module in ("functions_workspace_agreement_policy", "functions_workspace_agreement_settings"):
        monkeypatch.setattr(sys.modules[module], "DEFAULT_LEGAL_AGREEMENT_TEXT", "A newer default.")
    shown = read(env, CASE)
    assert shown["agreement"]["text"] == f"For this case.\n\n{policy.CASE_READING_SENTENCE}"
    assert shown["editor"]["default"] == {"text": "A newer default.", "changed": True}
    taken = save(env, CASE, text="A newer default.").get_json()
    assert taken["agreement"]["version"] == 3 and taken["editor"]["default"]["changed"] is False


def test_code_can_tell_whether_a_person_was_told_something(env, monkeypatch):
    agreement = sys.modules["functions_workspace_agreement"]
    code = policy.CASE_TEAM_READS_CONVERSATIONS
    monkeypatch.setattr(policy, "CASE_READING_AVAILABLE", False)
    save(env, CASE, text="For this case.")
    env.as_user("member-1")
    accept(env, CASE)
    assert agreement.told_at("case-1", "member-1", code) is None

    # Turning it on adds the sentence to the Owner's own text, and everyone accepts again.
    sentence = "The Owner and Admins of this workspace can read conversations that use it."
    assert sentence not in read(env, CASE)["agreement"]["text"] and policy.agreement_disclosures() == {}
    monkeypatch.setattr(policy, "CASE_READING_AVAILABLE", True)
    with pytest.raises(PermissionError):
        check("member-1", "open", "case-1")
    assert agreement.told_at("case-1", "member-1", code) is None
    text = read(env, CASE)["agreement"]["text"]
    assert text.startswith("For this case.") and text.endswith(sentence)
    accept(env, CASE)
    assert agreement.told_at("case-1", "member-1", code)
    assert agreement.told_at("case-1", "owner-1", code) is None
    env.as_user("owner-1")
    editor = read(env, CASE)["editor"]
    assert editor["text"] == "For this case." and editor["added"] == [sentence]

    # The Owner's own words can't take it out, and the version's record says it was there.
    saved = save(env, CASE, text="Changed.").get_json()["agreement"]
    assert saved["text"] == f"Changed.\n\n{sentence}" and saved["disclosures"] == [code]
    assert env.stored_group("case-1")["workspace_agreement"]["disclosures"] == [code]
    # Accepting the changed text later doesn't move the time the person was first told.
    first = agreement.told_at("case-1", "member-1", code)
    env.as_user("member-1")
    accept(env, CASE)
    assert len([row for row in env.agreements.records.values() if row["user_id"] == "member-1"]) == 3
    assert agreement.told_at("case-1", "member-1", code) == first
    env.as_user("owner-1")
    # A standard group's agreement never says it: nobody can read conversations there.
    standard = {"id": "g", "workspace_agreement": {"enabled": True, "version": 1, "text": "Words."}}
    assert policy.current_agreement(standard, {policy.WORKSPACE_AGREEMENTS_ENABLED_SETTING: True})["text"] == "Words."

    def broken(*args, **kwargs):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(env.agreements, "query_items", broken)
    with pytest.raises(policy.WorkspaceAgreementUnavailable):
        agreement.told_at("case-1", "member-1", code)


# --- runs with nobody present, and the system's own work --------------------

def test_only_a_run_with_no_person_uses_the_owners_acceptance(env):
    run = sys.modules["functions_group"].require_group_run_agreement
    write_agreement(env)
    with pytest.raises(policy.WorkspaceAgreementRequired) as refused:
        run("team-1", None, "upload")
    assert refused.value.user_id == "owner-1"
    accept(env)
    run("team-1", None, "upload")
    with pytest.raises(policy.WorkspaceAgreementRequired) as refused:
        run("team-1", "member-1", "upload")
    assert refused.value.user_id == "member-1"
    with pytest.raises(policy.WorkspaceAgreementRequired) as refused:
        run("team-1", "outsider-1", "upload")
    assert refused.value.user_id is None
    write_agreement(env, text="Changed.")
    with pytest.raises(PermissionError):
        run("team-1", None, "upload")


def test_the_systems_own_work_is_never_stopped(env):
    agreement = sys.modules["functions_workspace_agreement"]
    write_agreement(env)

    @agreement.system_work()
    def process():
        assert check("member-1", "open") == "User" and check("member-1", "chat") == "User"
        with pytest.raises(PermissionError):
            check("outsider-1", "open")

    process()
    with pytest.raises(PermissionError):
        check("member-1", "open")


def test_system_jobs_do_not_ask():
    """Processing runs inside ``system_work``; the other jobs never reach the check."""
    documents = ast.parse((APP / "functions_documents.py").read_text(encoding="utf-8"))
    wrapped = {
        node.name for node in documents.body if isinstance(node, ast.FunctionDef)
        and any("system_work" in ast.unparse(item) for item in node.decorator_list)
    }
    assert wrapped == {"_process_document_upload_background_impl", "process_metadata_extraction_background"}
    asking = {
        "assert_group_role", "require_active_group", "require_group_agreement", "require_group_run_agreement",
        "require_workspace_agreement", "hybrid_search", "assert_document_available", "assert_document_chunks_available",
        "read_available_document_bytes",
    }
    for name in (
        "functions_legal_hold.py", "functions_retention_policy.py", "functions_workspace_archive.py",
        "functions_workspace_archive_package.py", "functions_workspace_conversation_usage.py",
        "functions_workspace_conversation_usage_backfill.py",
    ):
        names = {
            getattr(node, "id", None) or getattr(node, "attr", None) or getattr(node, "name", None)
            for node in ast.walk(ast.parse((APP / name).read_text(encoding="utf-8")))
        }
        assert not names & asking, name


# --- chat requests ----------------------------------------------------------

def test_a_search_of_everything_leaves_the_group_out_and_a_picked_one_is_refused(env):
    write_agreement(env)
    groups = sys.modules["functions_group"]
    both = ["team-1", "other-1"]
    for data in ({}, {"doc_scope": "all"}, {"selected_group_ids": ["other-1"]}, {"selected_group_ids": "team-1"}):
        assert groups.agreed_request_groups(data, both, "member-1") == ["other-1"], data
    for data in ({"selected_group_ids": ["team-1"]}, {"doc_scope": "group"}):
        with pytest.raises(policy.WorkspaceAgreementRequired):
            groups.agreed_request_groups(data, both, "member-1")
    # A group the person isn't in is left for the membership check, which refuses it.
    assert groups.agreed_request_groups({}, ["team-1"], "outsider-1") == ["team-1"]
    env.as_user("member-1")
    accept(env)
    assert groups.agreed_request_groups({"doc_scope": "group"}, both, "member-1") == both


# --- the record -------------------------------------------------------------

def test_a_change_is_recorded_with_both_texts(env):
    write_agreement(env)
    write_agreement(env)
    write_agreement(env, text="Changed.")
    changes = [call[2] for call in env.activity.calls if call[0] == "log_workspace_agreement_changed"]
    assert [(change["before"]["text"], change["after"]["text"]) for change in changes] == [
        ("", "Be careful."), ("Be careful.", "Changed."),
    ]
    text = str(display.describe_activity({
        "activity_type": "workspace_agreement_changed",
        "agreement_change": {"from": changes[1]["before"], "to": changes[1]["after"]},
    }))
    assert "Be careful." in text and "Changed." in text


def test_the_browser_fixture_has_the_servers_shape(env):
    from ui_tests.fixtures.workspace_agreement import agreement_answer

    def shape(value):
        if isinstance(value, dict):
            return {name: shape(item) for name, item in value.items()}
        return [shape(value[0])] if isinstance(value, list) and value else type(value).__name__

    write_agreement(env)
    for user, role in (("owner-1", "Owner"), ("member-1", "User")):
        env.as_user(user)
        assert shape(read(env)) == shape(agreement_answer(role))


# --- where it is asked ------------------------------------------------------

# A membership check that doesn't ask for the agreement, by why it is safe.
NOT_ASKED = {
    "Asked just before it, at the run's admission, or in the read of each document": {
        "functions_workflow_runner.py", "functions_simplechat_operations.py", "functions_m365_runtime.py",
        "functions_m365_workflow_access.py", "functions_workflow_file_sync_sources.py",
        "functions_workflow_assist_runtime.py", "route_backend_collaboration.py", "route_backend_workflows.py",
    },
    "Agents, actions, identities, model connections, sync sources and prompts being set up, not document content": {
        "functions_action_catalog.py", "functions_action_recovery.py", "functions_agent_delegation.py",
        "functions_chat_agent_selection.py", "functions_file_sync.py", "functions_group_action_access.py",
        "functions_group_agent_access.py", "functions_group_document_access.py", "functions_group_endpoint_access.py",
        "functions_group_file_source_access.py", "functions_group_identity_access.py", "functions_group_prompt_access.py",
        "functions_group_workflows.py", "functions_model_endpoint_runtime.py", "functions_workflow_editor.py",
        "route_backend_agents.py", "route_backend_chats.py", "route_backend_conversation_export.py",
        "route_backend_file_sync.py", "route_backend_group_prompts.py", "route_backend_m365.py",
        "route_backend_model_ca_bundles.py", "route_backend_models.py", "route_backend_plugins.py",
        "route_backend_workspace_identities.py", "semantic_kernel_loader.py", "semantic_kernel_plugins/msgraph_plugin.py",
    },
    "The group itself: its members, settings, hold, archive, usage list, reviews and pages, which never hold document text": {
        "content_screening/permissions.py", "functions_group.py", "functions_notifications.py",
        "functions_workspace_context.py", "route_backend_groups.py", "route_backend_legal_hold.py",
        "route_backend_workspace_archive.py", "route_backend_workspace_conversation_usage.py", "route_frontend_chats.py", "route_frontend_group_workspaces.py",
        "functions_workflow_tag_creation.py",
    },
    "Leaving, declining, cancelling, or a status or name without content": {
        "functions_artifact_publication.py", "functions_artifact_publication_access.py", "functions_collaboration.py",
        "functions_document_provenance.py", "route_backend_group_documents.py",
    },
}
# Checked by function where one module both asks and doesn't, so a new unasked check there is noticed.
NOT_ASKED_FUNCTIONS = {
    "functions_artifact_publication.py": {"_decide_artifact_publication_with_content"},
    "functions_file_sync.py": {"get_authorized_sync_source"},
    "functions_group.py": {"require_active_group", "update_active_group_for_user"},
    "functions_group_document_access.py": {"require_group_document_management_context"},
    "functions_group_prompt_access.py": {"require_group_prompt_write_context"},
    "functions_workflow_runner.py": {
        "_build_multi_endpoint_client", "recheck", "_collect_merge_workflow_documents", "_collect_recent_workflow_documents",
        "_mirror_assistant_message_to_personal_conversation", "authorize", "_prepare_workflow_search_context",
        "_resolve_analyze_all_document_ids",
    },
    "route_backend_chats.py": {"get_streaming_model_endpoint_candidates"},
    "route_backend_group_documents.py": {"api_cancel_group_generated_artifact", "api_deny_group_generated_artifact"},
    "route_backend_workflows.py": {"_workflow_runtime_response", "_workflow_tag_creation_response", "assist_group_workflow", "m365_workflow_run_as_users"},
    "route_frontend_chats.py": {"_resolve_workflow_activity_group_id"},
}


def _membership_checks():
    def walk(node, name, relative):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else name
            if isinstance(child, ast.Call):
                called = child.func.id if isinstance(child.func, ast.Name) else getattr(child.func, "attr", "")
                if called in ("assert_group_role", "require_active_group"):
                    asks = any(keyword.arg == "agreement" for keyword in child.keywords)
                    yield relative, inner, asks
            yield from walk(child, inner, relative)

    for path in sorted([*APP.glob("*.py"), *APP.glob("content_screening/*.py"), *APP.glob("semantic_kernel_plugins/*.py")]):
        relative = path.relative_to(APP).as_posix()
        yield from walk(ast.parse(path.read_text(encoding="utf-8-sig")), "", relative)


def test_every_membership_check_asks_or_is_listed_with_the_reason():
    checks = set(_membership_checks())
    unasked = {(module, name) for module, name, asks in checks if not asks}
    listed = [module for modules in NOT_ASKED.values() for module in modules]
    assert len(listed) == len(set(listed))
    assert {module for module, _ in unasked} == set(listed)
    for module, names in NOT_ASKED_FUNCTIONS.items():
        assert {name for found, name in unasked if found == module} == names, module
    asked = {module for module, _, asks in checks if asks}
    assert {
        "content_screening/access.py", "functions_group_document_access.py", "functions_group_prompt_access.py",
        "functions_workflow_execution_access.py", "functions_collaboration_participation.py", "route_backend_workflows.py",
    } <= asked


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
