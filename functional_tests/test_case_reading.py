#!/usr/bin/env python3
# test_case_reading.py
"""
Functional test for reading a legal workspace's case record.
Version: 1.0.479
Implemented in: 1.0.479

This test ensures that the Owner and Admins of a legal workspace can read its own copy of a conversation
only when stored facts prove that everyone in it had been told first and that nothing private had been
used; that the live conversation is never shown; that one member's acceptance never opens another
member's turn or an answer to them; that a closed turn says nothing about why; that masks and withdrawn
answers count; and that every read is recorded or refused. No Azure service is used.
"""

import importlib
import sys
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_case_reading_policy as policy  # noqa: E402
from functions_case_record_policy import parse_time  # noqa: E402
from functions_workspace_agreement_policy import CASE_TEAM_READS_CONVERSATIONS  # noqa: E402
from test_support.case_record_harness import LEGAL_GROUP, World  # noqa: E402

RELOADED = (
    "functions_workspace_conversation_usage", "functions_case_records", "functions_case_reading",
    "functions_conversation_access", "functions_conversation_access_view", "functions_workspace_agreement",
    "functions_activity_logging", "route_backend_conversation_access", "route_backend_workspace_conversation_usage",
)
GROUP = {**LEGAL_GROUP, "status": "active", "roles": {
    "olga": "Owner", "adam": "Admin", "dora": "DocumentManager", "dana": "User", "ben": "User",
}}
TOLD = "2026-12-20T12:00:00+00:00"
CASE_ONLY = {"workspace_search": {"search_enabled": True, "document_source_selection": {
    "version": 1, "mode": "selected", "sources": [{"kind": "workspace", "scope": {"kind": "group", "id": "case"}}],
}}}
CITED = [{"document_id": "ledger", "group_id": "case", "file_name": "ledger.pdf"}]


def passthrough(function):
    return function


@pytest.fixture
def world(monkeypatch):
    world = World().install(monkeypatch)
    world.settings["enable_legal_case_conversation_reading"] = True
    world.groups.put(GROUP)
    world.user = "adam"
    for name, values in {
        "functions_authentication": {
            "login_required": passthrough, "user_required": passthrough, "admin_required": passthrough,
            "control_center_required": lambda *_args: passthrough, "get_current_user_id": lambda: world.user,
        },
        "swagger_wrapper": {"get_auth_security": lambda: None, "swagger_route": lambda **_kwargs: passthrough},
        "functions_debug": {"debug_print": lambda *_args, **_kwargs: None},
    }.items():
        module = type(sys)(name)
        vars(module).update(values)
        monkeypatch.setitem(sys.modules, name, module)
    for name in RELOADED:
        monkeypatch.delitem(sys.modules, name, raising=False)
    app = Flask(__name__)
    app.secret_key = "test"
    importlib.import_module("route_backend_conversation_access").register_route_backend_conversation_access(app)
    world.client = app.test_client()
    accept_current(world, "adam", "olga")
    told(world, "dana")
    yield world
    for name in RELOADED:
        sys.modules.pop(name, None)


def accept_current(world, *people):
    """Let these people use the workspace now, through the application's own code."""
    agreement = importlib.import_module("functions_workspace_agreement")
    texts = importlib.import_module("functions_workspace_agreement_policy")
    for person in people:
        agreement.record_acceptance(GROUP, person, texts.current_agreement(GROUP, world.settings))


def told(world, person, at=TOLD, disclosures=(CASE_TEAM_READS_CONVERSATIONS,)):
    world.workspace_agreements.put({
        "id": f"told-{person}", "type": "acceptance", "group_id": "case", "user_id": person,
        "accepted_at": at, "disclosures": list(disclosures),
    })


def turn(world, number, *, question=None, answer=None, **values):
    """One question and its answer from the case's own documents, an hour after the one before."""
    hour = f"2026-12-21T{9 + number:02d}"
    world.say(f"q{number}", "user", f"{hour}:00:00", **{"metadata": dict(CASE_ONLY), **values, **(question or {})})
    world.say(f"a{number}", "assistant", f"{hour}:01:00", **{"hybrid_citations": CITED, **values, **(answer or {})})


@pytest.fixture
def case(world):
    """A conversation of Dana's with two turns that used the case and nothing else."""
    world.conversations.put({"id": "c1", "title": "Invoices", "user_id": "dana"})
    turn(world, 1)
    turn(world, 2)
    world.use(user_id="dana", user_display_name="Dana", user_email="dana@example.test")
    return world


def get(world, conversation_id="c1", group="case"):
    return world.client.get(f"/api/workspaces/group/{group}/conversation-access/conversations/{conversation_id}")


def read(world, conversation_id="c1"):
    response = get(world, conversation_id)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def shown(world, conversation_id="c1"):
    """The ids of the messages shown, and the number of turns closed at each place."""
    return [entry.get("id") or entry["closed_turns"] for entry in read(world, conversation_id)["messages"]]


# --- who may read -----------------------------------------------------------

def test_an_admin_reads_the_case_record_without_an_approval(case):
    body = read(case)
    assert shown(case) == ["q1", "a1", "q2", "a2"]
    assert body["conversation"]["title"] == "Invoices" and body["conversation"]["owner"]["display_name"] == "Dana"
    assert body["access"] == {"basis": "case_record", "grant_id": None, "expires_at": None, "can_ask": False}
    assert body["closed_turn_count"] == 0


@pytest.mark.parametrize("person", ["dora", "dana", "stranger"])
def test_nobody_else_reads_it(case, person):
    accept_current(case, person)
    case.user = person
    assert get(case).status_code == 403


@pytest.mark.parametrize("change", [
    {"enable_legal_case_conversation_reading": False}, {"enable_legal_case_conversation_reading": "true"},
    {"enable_legal_case_records": False},
])
def test_nothing_opens_while_a_setting_is_off(case, change):
    case.settings.update(change)
    assert get(case).status_code == 404


@pytest.mark.parametrize("group", [
    {key: value for key, value in GROUP.items() if key != "workspace_type"},
    {**GROUP, "workspace_type": "Legal"}, {**GROUP, "lifecycle": {}},
])
def test_a_standard_workspace_never_has_this_way_in(case, group):
    assert get(case).status_code == 200
    case.groups.put(group)
    assert get(case).status_code == 404


def test_the_reader_has_to_accept_the_agreement_too(case):
    case.groups.put({**GROUP, "roles": {**GROUP["roles"], "nora": "Admin"}})
    case.user = "nora"
    assert get(case).get_json()["error_code"] == "workspace_agreement_required"


# --- only the case's copy is shown ------------------------------------------

def test_the_live_conversation_is_never_shown(case, monkeypatch):
    """The live answer differs from the copy, and the copy can't be refreshed: the copy is what is shown."""
    read(case)
    records = sys.modules["functions_case_records"]
    header = dict(case.record()["record"])
    case.say("a1", "assistant", "2026-12-21T10:01:00", content="LIVE TEXT", hybrid_citations=CITED)
    case.conversations.put({"id": "c1", "title": "LIVE TITLE", "user_id": "dana"})
    monkeypatch.setattr(records, "sync_case_record", lambda *_args, **_kwargs: header)
    case.messages.reads.clear()
    case.messages.queries.clear()
    case.conversations.reads.clear()
    body = read(case)
    assert [entry["content"] for entry in body["messages"]] == ["text of q1", "text of a1", "text of q2", "text of a2"]
    assert "LIVE" not in repr(body)
    assert (case.messages.reads, case.messages.queries, case.conversations.reads) == ([], [], [])


def test_a_withdrawn_or_checked_answer_is_not_fetched_live(case, monkeypatch):
    called = []
    module = type(sys)("functions_chat_checked_history")
    module.refresh_checked_message = lambda message: called.append(message)
    monkeypatch.setitem(sys.modules, "functions_chat_checked_history", module)
    case.say("a2", "assistant", "2026-12-21T11:01:00", hybrid_citations=CITED, metadata={"content_moderation": {"removed": True}})
    body = read(case)
    assert body["messages"][3]["unavailable"] is True and "text of a2" not in repr(body) and called == []


def test_a_mask_added_after_the_copy_counts_at_the_next_read(case):
    read(case)
    case.tick()
    case.say("q1", "user", "2026-12-21T10:00:00", metadata={**CASE_ONLY, "masked": True})
    body = read(case)
    assert body["messages"][0]["masked"] == "all" and "text of q1" not in repr(body)


def test_what_the_member_removed_from_their_list_can_still_be_read(case):
    read(case)
    case.conversations.delete("c1", "c1")
    for message_id in ("q1", "a1", "q2", "a2"):
        case.messages.delete(message_id, "c1")
    case.use(user_id="dana", conversation_state="deleted")
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_a_copy_that_cannot_be_brought_up_to_date_is_not_shown(case):
    read(case)
    case.messages.error = RuntimeError("AccountKey=secret")
    response = get(case)
    assert response.status_code == 503 and "secret" not in response.get_data(as_text=True)


def test_an_older_copy_of_a_message_that_got_too_large_closes_everything(case):
    read(case)
    case.tick()
    case.case_conversation_records.too_large.add("message|conversations:c1|a1")
    case.say("a1", "assistant", "2026-12-21T10:01:00", hybrid_citations=CITED, metadata={"masked": True})
    assert shown(case) == [2]


# --- being told first -------------------------------------------------------

@pytest.mark.parametrize("at, disclosures", [
    (None, ()), (TOLD, ()), ("2026-12-21T10:30:00+00:00", (CASE_TEAM_READS_CONVERSATIONS,)),
    ("yesterday", (CASE_TEAM_READS_CONVERSATIONS,)),
])
def test_a_conversation_opens_only_if_it_began_after_the_member_was_told(case, at, disclosures):
    case.workspace_agreements.delete("told-dana", "case")
    if at:
        told(case, "dana", at, disclosures)
    body = read(case)
    assert body["messages"] == [{"closed_turns": 2}] and body["conversation"]["title"] == ""
    assert "text of" not in repr(body)


def test_what_was_said_before_the_case_was_used_keeps_a_conversation_closed_too(case):
    """The first message is from before the member was told. It is not in the record, and still counts."""
    case.say("old", "user", "2026-12-20T08:00:00")
    assert shown(case) == [2]


def test_a_conversation_whose_first_messages_were_deleted_is_closed(case):
    case.say("q1", "user", "2026-12-21T10:00:00", metadata={**CASE_ONLY, "thread_info": {"previous_thread_id": "gone"}})
    assert shown(case) == [2]


def test_a_failed_check_of_the_agreement_refuses(case, monkeypatch):
    agreement = sys.modules["functions_workspace_agreement"]
    reading = sys.modules["functions_case_reading"]

    def broken(group_id, *_args):
        raise agreement.WorkspaceAgreementUnavailable(group_id)

    monkeypatch.setattr(reading, "told_at", broken)
    assert get(case).status_code == 503


def test_a_later_time_of_becoming_legal_closes_what_came_before_it(case):
    read(case)
    case.groups.put({**GROUP, "lifecycle": {**GROUP["lifecycle"], "legal": {"since": "2026-12-21T10:30:00+00:00"}}})
    assert shown(case) == [1, "q2", "a2"]


def test_the_rule_about_older_conversations_is_in_one_place(case, monkeypatch):
    """Only ``conversation_opens`` would change to open later turns of an older conversation."""
    told(case, "dana", "2026-12-21T10:30:00+00:00")
    assert shown(case) == [2]
    monkeypatch.setattr(policy, "conversation_opens", lambda _started_at, _told: True)
    assert shown(case) == [1, "q2", "a2"]


# --- shared conversations ---------------------------------------------------

@pytest.fixture
def shared(world):
    """Dana and Ben ask at almost the same time, and Ben's question comes before Dana's answer."""
    world.conversations.put({"id": "hidden", "user_id": "dana", "collaboration_conversation_id": "s1"})
    world.collaboration_conversations.put({
        "id": "s1", "title": "Team review", "created_by_user_id": "dana", "source_conversation_id": "hidden",
        "locked_contexts": [{"scope": "group", "id": "case"}],
    })
    for name, person, asked, answered in (("d", "dana", "10:00:00", "10:02:00"), ("b", "ben", "10:01:00", "10:03:00")):
        day = "2026-12-21T"
        world.say(f"h-{name}q", "user", day + asked, conversation_id="hidden", metadata={
            **CASE_ONLY, "thread_info": {"thread_id": name}})
        world.say(f"h-{name}a", "assistant", day + answered, conversation_id="hidden", hybrid_citations=CITED,
                  metadata={"thread_info": {"thread_id": name}})
        visible = {"conversation_id": "s1", "store": "collaboration_messages"}
        world.say(f"{name}q", "user", day + asked, metadata={
            "sender": {"user_id": person, "display_name": person.title()}, "source_message_id": f"h-{name}q"}, **visible)
        world.say(f"{name}a", "assistant", day + answered, reply_to_message_id=f"{name}q", hybrid_citations=CITED,
                  metadata={"sender": {"user_id": "assistant"}, "source_message_id": f"h-{name}a"}, **visible)
    world.use("s1", conversation_kind="collaboration", user_id="dana")
    return world


def test_a_shared_conversation_opens_when_everyone_was_told(shared):
    told(shared, "ben")
    body = read(shared, "s1")
    # Each answer stands with its own question.
    assert [entry["id"] for entry in body["messages"]] == ["dq", "da", "bq", "ba"]
    assert [entry["author"] for entry in body["messages"]][::2] == ["Dana", "Ben"]


def test_one_members_acceptance_opens_nothing_while_another_was_not_told(shared):
    body = read(shared, "s1")
    assert body["messages"] == [{"closed_turns": 2}] and "text of" not in repr(body)


def test_one_members_acceptance_never_opens_another_members_turn_or_an_answer_to_them(shared, monkeypatch):
    """Even where older conversations could open, Ben's question and the answer to him stay closed."""
    monkeypatch.setattr(policy, "conversation_opens", lambda _started_at, _told: True)
    body = read(shared, "s1")
    assert [entry.get("id") or entry["closed_turns"] for entry in body["messages"]] == ["dq", "da", 1]
    assert "text of bq" not in repr(body) and "text of ba" not in repr(body)


def test_an_answer_that_names_no_question_is_closed(shared):
    told(shared, "ben")
    shared.say("ba", "assistant", "2026-12-21T10:03:00", conversation_id="s1", store="collaboration_messages",
               metadata={"source_message_id": "h-ba"})
    body = read(shared, "s1")
    assert "text of ba" not in repr(body) and body["closed_turn_count"] == 1


def test_a_shared_answer_withdrawn_in_the_original_is_not_shown(shared):
    told(shared, "ben")
    shared.say("h-ba", "assistant", "2026-12-21T10:03:00", conversation_id="hidden", hybrid_citations=CITED,
               metadata={"thread_info": {"thread_id": "b"}, "content_moderation": {"removed": True}})
    shared.say("ba", "assistant", "2026-12-21T10:03:00", conversation_id="s1", store="collaboration_messages",
               reply_to_message_id="bq", metadata={"source_message_id": "h-ba", "content_moderation": {"revision": "1"}})
    body = read(shared, "s1")
    assert body["messages"][3]["unavailable"] is True and "text of ba" not in repr(body)


# --- nothing private --------------------------------------------------------

PERSONAL_SCOPE = {"kind": "workspace", "scope": {"kind": "personal"}}


@pytest.mark.parametrize("answer", [
    {"hybrid_citations": [{"document_id": "diary", "file_name": "SECRET.pdf"}]},
    {"hybrid_citations": [{"document_id": "x", "group_id": "team"}]},
    {"m365_citations": [{"title": "SECRET mail"}]},
    {"citations": ["old"]},
    {"agent_name": "helper"},
    {"agent_citations": [{"plugin_name": "fact_memory", "function_name": "search_facts"}]},
    {"agent_citations": [{"plugin_name": "sql", "function_name": "query"}]},
    {"metadata": {"m365_source_policies": {"email": "x"}}},
    {"metadata": {"conversation_references": [{"id": "c7"}]}},
    {"metadata": {"saved_analysis": {"id": "s"}}},
    {"metadata": {"workflow_result_contexts": [{"id": "w"}]}},
    {"metadata": {"a_source_added_next_year": True}},
    {"metadata": {"orchestration": {"status": "completed"}}},
    {"metadata": {"orchestration": {"plan_summary": {"capabilities_used": ["conversation_read", "compose"]}}}},
    {"metadata": {"screening_sources": [{"screening_provenance": {"scope_type": "personal", "scope_id": "dana"}}]}},
])
def test_a_private_or_unknown_source_closes_its_turn_and_every_later_one(case, answer):
    turn(case, 2, answer=answer)
    turn(case, 3)
    body = read(case)
    assert [entry.get("id") or entry["closed_turns"] for entry in body["messages"]] == ["q1", "a1", 2]
    # Nothing says what it was, or that it was a source at all.
    text = repr({**body, "messages": body["messages"][2:]})
    assert "SECRET" not in text and "source" not in text and "personal" not in text.replace("'kind': 'personal'", "")


def test_a_workflows_message_names_nobody_and_closes(case):
    turn(case, 3, answer={"metadata": {"source": "workflow", "workflow": {"run_id": "r"}}})
    turn(case, 4)
    # The member's own question is theirs. What the workflow posted, and all that follows, is not shown.
    assert shown(case) == ["q1", "a1", "q2", "a2", "q3", 2]


@pytest.mark.parametrize("search", [
    {"search_enabled": True, "document_scope": "all", "active_group_ids": ["case"]},
    {"search_enabled": True, "document_scope": "group", "active_group_ids": ["case", "team"]},
    {"search_enabled": True, "document_scope": "personal"},
    {"document_source_selection": {"version": 1, "mode": "all", "sources": []}},
    {"document_source_selection": {"version": 1, "mode": "selected", "sources": [
        PERSONAL_SCOPE, *CASE_ONLY["workspace_search"]["document_source_selection"]["sources"]]}},
    {"search_enabled": True, "document_scope": "group", "active_group_ids": ["case"], "assigned_knowledge": {"enabled": True}},
])
def test_a_question_that_could_reach_other_documents_is_closed(case, search):
    turn(case, 2, question={"metadata": {"workspace_search": search}})
    assert shown(case) == ["q1", "a1", 1]


@pytest.mark.parametrize("answer", [
    {"agent_citations": [{"plugin_name": "fact_memory", "function_name": "apply_instructions"}]},
    {"agent_citations": [{"plugin_name": "document_search", "function_name": "search_documents"}]},
    {"agent_citations": [{"function_name": "azure_ai_foundry_web_search"}], "web_search_citations": [{"url": "https://x"}]},
    {"hybrid_citations": [*CITED, {"document_id": "law", "public_workspace_id": "library"}]},
    {"metadata": {"orchestration": {"plan_summary": {"capabilities_used": ["document_search", "compose"]}}}},
    {"metadata": {"screening_sources": [{"screening_provenance": {"scope_type": "group", "scope_id": "case"}}]}},
])
def test_the_case_public_workspaces_the_web_and_saved_instructions_are_not_private(case, answer):
    turn(case, 2, answer=answer)
    assert shown(case) == ["q1", "a1", "q2", "a2"]


def test_another_workspace_in_the_usage_index_closes_from_the_turn_that_used_it(case):
    """The answers name nothing. The index alone says that personal documents were used."""
    case.use(group_id="dana", scope_type="personal", at="2026-12-21T11:00:30+00:00")
    assert shown(case) == ["q1", "a1", 1]
    case.use(group_id="dana", scope_type="personal", at="2026-12-21T11:00:30+00:00", backfilled=True)
    assert shown(case) == [2]


def test_a_workspace_only_an_old_copy_remembers_still_counts(case):
    read(case)
    case.use(group_id="dana", scope_type="personal", at="2026-12-21T12:00:30+00:00")
    case.tick()
    turn(case, 3)
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]
    case.workspace_conversation_usage.delete("personal:dana|c1", "personal:dana")
    assert shown(case) == ["q1", "a1", "q2", "a2", 1]


@pytest.mark.parametrize("conversation", [
    {"locked_contexts": [{"scope": "group", "id": "case"}, {"scope": "personal", "id": "dana"}]},
    {"forked_from": {"conversation_id": "c0"}}, {"used_m365_items": [{"id": "m"}]},
])
def test_what_the_conversation_itself_says_counts_from_its_start(case, conversation):
    case.conversations.put({"id": "c1", "title": "Invoices", "user_id": "dana", **conversation})
    assert shown(case) == [2]


def test_a_private_source_from_before_the_record_closes_everything(case):
    case.say("p-q", "user", "2026-12-21T08:00:00")
    assert shown(case) == ["q1", "a1", "q2", "a2"]
    case.case_conversation_records.items.clear()
    case.say("p-a", "assistant", "2026-12-21T08:01:00", metadata={"conversation_references": [{"id": "c7"}]})
    assert shown(case) == [2]


def test_a_title_from_before_the_case_was_used_is_not_shown(case):
    case.say("p-q", "user", "2026-12-21T08:00:00")
    assert read(case)["conversation"]["title"] == ""


# --- what stays closed can be asked for -------------------------------------

def test_a_closed_turn_can_be_asked_for_and_a_grant_reads_the_conversation(case, monkeypatch):
    turn(case, 2, answer={"agent_name": "helper"})
    case.settings.update(
        enable_group_workspace_conversation_visibility=True, enable_workspace_conversation_access_requests=True,
    )
    assert read(case)["access"]["can_ask"] is True
    access = sys.modules["functions_conversation_access"]
    case.conversation_access_grants.put({
        "id": "g1", "type": "conversation_access_grant", "scope_key": "group:case", "scope_type": "group",
        "scope_id": "case", "status": "active", "coverage": {"mode": "conversations", "conversation_ids": ["c1"]},
        "grantee": {"user_id": "adam"}, "approved_by": {"user_id": "olga"},
        "granted_at": access.utc_now().isoformat(), "expires_at": "2099-01-01T00:00:00+00:00",
    })
    resolved = access.resolve_conversation_content_access("adam", "group", "case", "c1")
    assert (resolved["basis"], resolved["grant"]["id"]) == ("grant", "g1")


# --- the record of each read ------------------------------------------------

def test_every_read_is_recorded_without_what_was_said(case):
    turn(case, 2, answer={"agent_name": "helper"})
    read(case)
    records = list(case.activity_logs.items.values())
    assert len(records) == 1 and records[0]["activity_type"] == "conversation_content_viewed"
    details = records[0]["conversation_access"]
    assert (details["basis"], details["message_count"], details["closed_turn_count"]) == ("case_record", 2, 1)
    assert details["conversation_owner_id"] == "dana" and "text of" not in repr(records)


def test_a_read_that_cannot_be_recorded_is_refused(case):
    case.activity_logs.error = RuntimeError("unavailable")
    response = get(case)
    assert response.status_code == 503 and "text of" not in response.get_data(as_text=True)


# --- the setting ------------------------------------------------------------

def test_reading_needs_the_case_record_setting():
    on = {policy.CASE_READING_ENABLED_SETTING: True}
    assert set(policy.case_reading_setting_errors(on, {})) == set(on)
    assert policy.case_reading_setting_errors(on, {"enable_legal_case_records": True}) == {}
    assert policy.case_reading_setting_errors({}, {}) == {}


def test_a_message_without_a_readable_time_closes_the_conversation():
    assert policy.split_turns([{"id": "a", "role": "user", "timestamp": "soon"}], shared=False, owner_user_id="d") is None
    assert not policy.conversation_opens(None, [parse_time(TOLD)])
    assert not policy.conversation_opens(parse_time(TOLD), [])


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
