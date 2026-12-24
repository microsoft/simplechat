#!/usr/bin/env python3
# test_case_records.py
"""
Functional test for the case record of a legal workspace.
Version: 1.0.425
Implemented in: 1.0.425

This test ensures that only a legal workspace keeps a copy of the conversations that use it; that the
copy starts at the turn that first used the case and never before the group became legal; that it
follows later changes such as masks and keeps what was deleted; that two copies at once, a late copy
and a failed copy leave nothing wrong behind; that a turn never fails because of it; and that every
module that opens the container is listed. No Azure service is used.
"""

import importlib
import re
import sys
from pathlib import Path

import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError
from flask import Flask, g

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_case_record_policy as policy  # noqa: E402
from test_support.case_record_harness import LEGAL_GROUP, World  # noqa: E402

QUESTION, ANSWER = "2026-12-21T10:00:00", "2026-12-21T10:01:00"


@pytest.fixture
def world(monkeypatch):
    world = World().install(monkeypatch)
    for name in ("functions_workspace_conversation_usage", "functions_case_records"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    world.cases = importlib.import_module("functions_case_records")
    world.conversations.put({"id": "c1", "title": "Invoices", "user_id": "dana"})
    return world


@pytest.fixture
def case(world):
    """A conversation with one turn from before the case, and one that used it."""
    world.say("old-q", "user", "2026-12-21T08:00:00")
    world.say("old-a", "assistant", "2026-12-21T08:01:00")
    world.say("q1", "user", QUESTION)
    world.say("a1", "assistant", ANSWER, metadata={"thread_info": {"active_thread": True}})
    world.thoughts.put({"id": "t1", "user_id": "dana", "conversation_id": "c1", "message_id": "a1", "content": "Searching"})
    world.use()
    return world


# --- who keeps a record -----------------------------------------------------

@pytest.mark.parametrize("group, settings", [
    ({"id": "case", "name": "Standard"}, {}),
    ({**LEGAL_GROUP, "workspace_type": "Legal"}, {}),
    ({**LEGAL_GROUP, "lifecycle": {}}, {}),
    ({**LEGAL_GROUP, "lifecycle": {"legal": {"since": "2026-12-20"}}}, {}),
    (LEGAL_GROUP, {"enable_legal_case_records": False}),
    (LEGAL_GROUP, {"enable_legal_case_records": "true"}),
])
def test_no_other_group_ever_gets_a_record(case, group, settings):
    case.groups.items.clear()
    case.groups.put(group)
    case.settings.update(settings)
    assert case.cases.keep_turn("c1", used_workspace=True) == 0
    case.cases.run_case_record_pass_once()
    assert case.cases.sync_case_record(group, "c1") is None
    assert case.case_conversation_records.items == {}


def test_nothing_is_read_for_a_turn_while_the_setting_is_off(case):
    case.settings["enable_legal_case_records"] = False
    assert case.cases.keep_turn("c1", used_workspace=True) == 0
    assert case.case_conversation_records.reads == [] and case.workspace_conversation_usage.queries == []


def test_a_turn_in_no_case_costs_one_read(case):
    case.conversations.put({"id": "other", "user_id": "dana"})
    assert case.cases.keep_turn("other") == 0
    assert case.case_conversation_records.reads == ["cases"]
    assert case.workspace_conversation_usage.queries == []


# --- what the record holds --------------------------------------------------

def test_the_record_starts_at_the_turn_that_first_used_the_case(case):
    assert case.cases.keep_turn("c1", used_workspace=True) == 1
    record = case.record()
    assert case.kept() == ["q1", "a1"]
    header = record["record"]
    assert (header["since"], header["complete_from_first_use"]) == (f"{QUESTION}+00:00", True)
    assert (header["owner_user_id"], header["title"], header["conversation_kind"]) == ("dana", "Invoices", "personal")
    # The original, unchanged, without the storage's own fields.
    assert record["message|conversations:c1|a1"]["message"] == {
        "id": "a1", "conversation_id": "c1", "role": "assistant", "timestamp": ANSWER,
        "content": "text of a1", "metadata": {"thread_info": {"active_thread": True}},
    }
    assert record["thought|t1"]["thought"]["content"] == "Searching"
    assert record["conversation|conversations:c1"]["conversation"]["title"] == "Invoices"


def test_a_later_turn_that_searched_nothing_belongs_to_the_case(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.tick()
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.say("a2", "assistant", "2026-12-21T11:01:00")
    assert case.cases.keep_turn("c1") == 1
    assert case.kept() == ["q1", "a1", "q2", "a2"]


def test_files_attached_for_the_first_question_are_part_of_its_turn(case):
    case.say("f1", "file", "2026-12-21T09:58:00", file_content="notes")
    case.say("i1", "image", "2026-12-21T09:59:00", content="data:image/png;base64,AA", metadata={"is_user_upload": True})
    case.cases.keep_turn("c1", used_workspace=True)
    assert case.kept() == ["f1", "i1", "q1", "a1"]


def test_nothing_from_before_the_group_became_legal_is_kept(case):
    legal = {**LEGAL_GROUP, "lifecycle": {"legal": {"since": "2026-12-21T10:30:00+00:00"}, "hold": {"active": True}}}
    case.groups.put(legal)
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.cases.keep_turn("c1", used_workspace=True)
    assert case.kept() == ["q2"]
    assert case.record()["record"]["complete_from_first_use"] is False


def test_a_row_from_saved_history_starts_at_the_first_answer_that_cites_the_case(case):
    """Its date is when the conversation began, which would take in what came before the case."""
    case.say("a1", "assistant", ANSWER, hybrid_citations=[{"document_id": "ledger", "group_id": "case"}])
    case.use(at="2026-12-21T07:00:00+00:00", backfilled=True)
    case.cases.keep_turn("c1", used_workspace=True)
    assert case.kept() == ["q1", "a1"]
    assert case.record()["record"]["complete_from_first_use"] is False


def test_a_row_from_saved_history_that_no_answer_cites_gets_no_record(case):
    case.use(at="2026-12-21T07:00:00+00:00", backfilled=True)
    assert case.cases.keep_turn("c1", used_workspace=True) == 0
    assert case.record() == {}


def test_a_message_without_a_readable_time_is_kept(case):
    case.say("odd", "assistant", "yesterday")
    case.cases.keep_turn("c1", used_workspace=True)
    assert "odd" in case.kept()


def test_a_conversation_in_two_cases_is_kept_by_both_from_its_first_use_of_each(case):
    case.groups.put({**LEGAL_GROUP, "id": "other-case"})
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.say("a2", "assistant", "2026-12-21T11:01:00")
    case.use(group_id="other-case", at="2026-12-21T11:00:30+00:00")
    case.use(group_id="dana", scope_type="personal", at="2026-12-21T11:00:30+00:00")
    assert case.cases.keep_turn("c1", used_workspace=True) == 2
    assert (case.kept(), case.kept(group_id="other-case")) == (["q1", "a1", "q2", "a2"], ["q2", "a2"])
    other = case.record(group_id="other-case")["message|conversations:c1|q2"]["other_scopes"]
    assert other == [{"scope_type": "group", "scope_id": "case"}, {"scope_type": "personal", "scope_id": "dana"}]


def test_what_was_mixed_in_is_noted_when_a_message_is_first_copied(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.tick()
    case.conversations.put({"id": "c1", "title": "Invoices", "user_id": "dana", "locked_contexts": [
        {"scope": "group", "id": "case"}, {"scope": "group", "id": "team"}, {"scope": "public", "id": "handbook"},
    ]})
    case.say("a1", "assistant", ANSWER, content="changed")
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.cases.keep_turn("c1")
    record = case.record()
    assert record["message|conversations:c1|a1"]["other_scopes"] == []
    assert record["message|conversations:c1|q2"]["other_scopes"] == [{"scope_type": "group", "scope_id": "team"}]


# --- shared conversations ---------------------------------------------------

def test_a_shared_conversation_is_kept_whole_under_the_id_people_see(world):
    world.conversations.put({"id": "hidden", "user_id": "dana", "collaboration_conversation_id": "s1"})
    world.collaboration_conversations.put({
        "id": "s1", "title": "Team review", "created_by_user_id": "ben", "source_conversation_id": "hidden",
    })
    visible = {"conversation_id": "s1", "store": "collaboration_messages"}
    world.say("s-old", "user", "2026-12-21T09:00:00", **visible)
    world.say("s-q", "user", "2026-12-21T09:59:59", metadata={"source_message_id": "h-q"}, **visible)
    world.say("h-q", "user", QUESTION, conversation_id="hidden")
    # Someone else writes while the answer is being made. It isn't the question.
    world.say("s-aside", "user", "2026-12-21T10:00:20", **visible)
    world.say("h-a", "assistant", ANSWER, conversation_id="hidden")
    world.use("s1", conversation_kind="collaboration")
    # A turn knows only the hidden conversation. The answer people see is written a moment later.
    assert world.cases.keep_turn("hidden", used_workspace=True) == 1
    assert world.kept("s1") == ["s-q", "h-q", "s-aside", "h-a"]
    world.tick()
    world.say("s-a", "assistant", "2026-12-21T10:01:01", **visible)
    assert world.cases.keep_turn("s1") == 1
    assert "s-a" in world.kept("s1")
    header = world.record("s1")["record"]
    assert (header["owner_user_id"], header["title"]) == ("ben", "Team review")
    assert sorted(header["pointers"]) == ["hidden", "s1"]


# --- keeping up with changes ------------------------------------------------

def test_a_mask_reaches_the_copy_and_the_first_version_stays_traceable(case):
    case.cases.keep_turn("c1", used_workspace=True)
    first = case.record()["message|conversations:c1|q1"]
    case.tick(10_000)
    case.say("q1", "user", QUESTION, metadata={"masked": True})
    case.cases.sync_case_record(LEGAL_GROUP, "c1")
    now = case.record()["message|conversations:c1|q1"]
    assert now["message"]["metadata"] == {"masked": True}
    assert (now["copies"], now["first_sha256"]) == (2, first["sha256"]) and now["sha256"] != first["sha256"]


def test_a_change_in_the_same_second_is_not_missed(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.say("a1", "assistant", ANSWER, metadata={"masked": True})
    case.cases.sync_case_record(LEGAL_GROUP, "c1")
    assert case.record()["message|conversations:c1|a1"]["message"]["metadata"] == {"masked": True}


def test_copying_again_writes_nothing(case):
    case.cases.keep_turn("c1", used_workspace=True)
    written = len(case.case_conversation_records.log)
    case.cases.sync_case_record(LEGAL_GROUP, "c1")
    assert len(case.case_conversation_records.log) == written


def test_what_is_deleted_from_the_conversation_stays_in_the_record(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.messages.items.clear()
    case.conversations.items.clear()
    case.tick()
    header = case.cases.sync_case_record(LEGAL_GROUP, "c1")
    assert case.kept() == ["q1", "a1"] and header["title"] == "Invoices"


def test_a_copy_that_failed_is_not_forgotten_when_the_conversation_is_gone(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.messages.error = CosmosHttpResponseError(status_code=503, message="down")
    case.cases.keep_turn("c1")
    case.messages.error = None
    case.messages.items.clear()
    case.conversations.items.clear()
    assert case.cases.sync_case_record(LEGAL_GROUP, "c1")["sync"]["pending"] is True
    assert case.record()["record"]["sync"]["pending"] is True


def test_two_copies_at_once_keep_the_newer_version_and_both_ones_progress(case):
    def the_other_sync():
        case.tick()
        case.say("a1", "assistant", ANSWER, content="newer")
        case.say("q2", "user", "2026-12-21T11:00:00")
        case.cases.sync_case_record(LEGAL_GROUP, "c1")

    # This sync has read the answer as it was, and is about to write it.
    case.case_conversation_records.before_write = ("message|conversations:c1|a1", the_other_sync)
    header = case.cases.sync_case_record(LEGAL_GROUP, "c1")
    assert case.kept() == ["q1", "a1", "q2"]
    assert header["stores"] == {"conversations:c1": {"through_ts": case.clock.now}}
    assert case.record()["message|conversations:c1|a1"]["message"]["content"] == "newer"
    assert case.case_conversation_records.items[("conversation:c1", "cases")]["records"] == [
        {"group_id": "case", "conversation_id": "c1"}]


# --- failures ---------------------------------------------------------------

@pytest.mark.parametrize("container", [
    "case_conversation_records", "messages", "workspace_conversation_usage", "conversations", "thoughts",
])
def test_a_copy_that_fails_never_fails_the_turn_and_never_claims_it(case, container):
    getattr(case, container).error = CosmosHttpResponseError(status_code=429, message="busy")
    assert case.cases.keep_turn("c1", used_workspace=True) == 0
    getattr(case, container).error = None
    assert "record" not in case.record()
    assert case.cases.run_case_record_pass_once() is False
    assert case.kept() == ["q1", "a1"]
    assert "thought|t1" in case.record(), "an answer's notes were lost when the first try failed"


def test_a_failed_copy_is_noted_and_tried_again_later(case):
    case.cases.keep_turn("c1", used_workspace=True)
    case.cases.run_case_record_pass_once()
    case.tick()
    case.say("q2", "user", "2026-12-21T11:00:00")
    case.messages.error = CosmosHttpResponseError(status_code=503, message="down")
    case.cases.keep_turn("c1")
    sync = case.record()["record"]["sync"]
    assert (sync["pending"], sync["attempts"]) == (True, 1)
    case.messages.error = None
    case.cases.run_case_record_pass_once()
    assert case.kept() == ["q1", "a1"], "the wait before another try has not passed"
    key = ("group:case|c1", "record")
    case.case_conversation_records.items[key]["sync"]["failed_at"] = "2026-01-01T00:00:00+00:00"
    case.cases.run_case_record_pass_once()
    assert case.kept() == ["q1", "a1", "q2"] and case.record()["record"]["sync"]["pending"] is False


def test_a_message_too_large_to_copy_does_not_stop_the_ones_after_it(case):
    case.say("a2", "assistant", "2026-12-21T11:01:00")
    case.case_conversation_records.too_large = {"message|conversations:c1|a1"}
    case.cases.keep_turn("c1", used_workspace=True)
    assert case.kept() == ["q1", "a2"]
    assert case.record()["record"]["too_large"] == ["message|conversations:c1|a1"]


def test_a_pass_that_runs_out_of_time_carries_on(case):
    assert case.cases.run_case_record_pass_once(budget_seconds=-1) is True
    assert case.kept() == []
    assert case.cases.run_case_record_pass_once() is False
    assert case.kept() == ["q1", "a1"]


# --- when a turn ends -------------------------------------------------------

def test_a_chat_turn_is_kept_after_its_use_was_recorded(case):
    usage = sys.modules["functions_workspace_conversation_usage"]
    case.workspace_conversation_usage.items.clear()
    app = Flask(__name__)
    case.cases.register_case_record_keeping(app)
    usage.register_workspace_usage_recording(app)
    case.messages.delete("q1", "c1")
    case.messages.delete("a1", "c1")
    with app.app_context():
        g.conversation_id = "c1"
        case.say("q9", "user", "2026-12-22T10:00:00")
        usage.note_document_use([{"document_id": "ledger", "group_id": "case"}], "dana", active_group_ids=["case"])
        case.say("a9", "assistant", "2026-12-22T10:00:05")
        # The page already has the answer, and the next question arrives before this turn is closed.
        used_at = g.workspace_usage_collector.first_used_at
        case.say("q10", "user", "2999-01-01T00:00:00")
    assert case.workspace_conversation_usage.items[("group:case", "group:case|c1")]["first_used_at"] == used_at
    assert case.kept() == ["q9", "a9", "q10"]


def test_a_run_is_kept_once_when_its_scope_ends(case):
    usage = sys.modules["functions_workspace_conversation_usage"]
    case.workspace_conversation_usage.items.clear()
    with usage.workspace_usage_scope("dana", source="workflow", run_id="r1", after=case.cases.keep_collected_turn):
        usage.set_workspace_usage_conversation("c1")
        with usage.workspace_usage_scope("dana", "c1", source="workflow", after=lambda _collector: pytest.fail("joined")):
            usage.note_document_use([{"document_id": "ledger", "group_id": "case"}], "dana")
        assert case.record() == {}
    assert case.kept() == ["q1", "a1"]


def test_every_way_a_turn_ends_keeps_it():
    def source(name):
        return (APP / name).read_text(encoding="utf-8")

    app = source("app.py")
    assert app.index("register_case_record_keeping(app)") < app.index("register_workspace_usage_recording(app)")
    execution = source("functions_orchestration_execution.py")
    published = execution.index("publication = self.lease.publish_message(document)")
    assert published < execution.index("self._mirror_to_shared_thread(saved)", published) < execution.index(
        'keep_turn(self.record["conversation_id"], used_workspace=True)')
    assert "after=keep_collected_turn" in source("functions_workflow_runner.py")
    assert "run_case_record_loop)" in source("background_tasks.py")


# --- settings and reach -----------------------------------------------------

def test_the_setting_needs_legal_workspaces_only_to_be_turned_on():
    on = {"enable_legal_case_records": True}
    assert set(policy.case_record_setting_errors(on, {})) == {"enable_legal_case_records"}
    assert policy.case_record_setting_errors(on, {"enable_legal_workspaces": True}) == {}
    assert policy.case_record_setting_errors({**on, "enable_legal_workspaces": True}, {}) == {}
    assert policy.case_record_setting_errors({"enable_legal_workspaces": False}, on) == {}
    assert "case_record_setting_errors(normalized" in (APP / "route_backend_v2.py").read_text(encoding="utf-8")


# A copy of what people said. A module added here has to say why it opens it.
CONTAINER_READERS = {
    "config.py": "creates it",
    "functions_case_records.py": "writes it",
    "functions_data_management.py": "backs it up and restores it",
    "functions_workspace_archive.py": "names it among what an archive package leaves out; never opens it",
}


def test_every_module_that_opens_the_record_is_listed():
    found = {
        str(path.relative_to(APP)).replace("\\", "/") for path in APP.rglob("*.py")
        if "case_conversation_records" in path.read_text(encoding="utf-8", errors="replace")
    }
    assert found == set(CONTAINER_READERS)


def test_every_deployer_creates_the_container_with_the_same_paths_left_out_of_the_index():
    paths = ("/conversation/*", "/message/*", "/thought/*")
    config = (APP / "config.py").read_text(encoding="utf-8")
    block = config[config.index("CASE_CONVERSATION_RECORDS_INDEXING_POLICY = {"):]
    assert all(f'"{path}"' in block[:600] for path in paths)
    bicep = (ROOT / "deployers/bicep/modules/cosmosDb.bicep").read_text(encoding="utf-8")
    entry = bicep[bicep.index("name: 'case_conversation_records'"):][:400]
    assert "partitionKeyPath: '/record_key'" in entry and all(f"'{path}'" in entry for path in paths)
    terraform = (ROOT / "deployers/terraform/main.tf").read_text(encoding="utf-8")
    assert re.search(r'case_conversation_records\s+= \{ partition_key_path = "/record_key"', terraform)
    assert all(f'"{path}"' in terraform for path in paths)
    assert '"case_conversation_records"' in (ROOT / "deployers/bicep/main.json").read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
