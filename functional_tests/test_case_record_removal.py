#!/usr/bin/env python3
# test_case_record_removal.py
"""
Functional test for removing a conversation that a legal workspace has its own copy of.
Version: 1.0.461
Implemented in: 1.0.461

This test ensures that a person or retention may remove a whole conversation only when every group that
holds it is a legal workspace with a complete copy; that anything the copy lacks, a group being
archived, another hold or a check that fails refuses it; that the refusal says when files are the
reason; and that no other delete uses this rule. No Azure service is used.
"""

import importlib
import re
import sys
from pathlib import Path

import pytest
from azure.cosmos.exceptions import CosmosHttpResponseError

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.insert(0, str(ROOT / "functional_tests"))

from test_support.case_record_harness import LEGAL_GROUP, World  # noqa: E402


@pytest.fixture
def case(monkeypatch):
    """A conversation whose one turn used the case."""
    world = World().install(monkeypatch)
    for name in ("functions_workspace_conversation_usage", "functions_case_records", "functions_legal_hold"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    world.cases = importlib.import_module("functions_case_records")
    world.hold = importlib.import_module("functions_legal_hold")
    world.conversations.put({"id": "c1", "title": "Invoices", "user_id": "dana"})
    world.say("q1", "user", "2026-12-21T10:00:00")
    world.say("a1", "assistant", "2026-12-21T10:01:00")
    world.use()
    return world


def removable(world, conversation_id="c1", store="conversations"):
    conversation = dict(getattr(world, store).items[(conversation_id, conversation_id)])
    try:
        world.hold.assert_conversation_removable(conversation)
        return ""
    except world.hold.LegalHoldRefusal as refusal:
        return type(refusal).__name__


def test_a_person_may_remove_a_conversation_the_case_has_all_of(case):
    assert removable(case) == ""
    # The check itself brought the record up to date.
    assert case.kept() == ["q1", "a1"]
    # Anything less than the whole conversation is still refused.
    with pytest.raises(case.hold.ConversationHeldError):
        case.hold.assert_conversation_deletable(dict(case.conversations.items[("c1", "c1")]))


def test_it_stays_when_use_from_before_the_record_turns_up_later(case):
    assert removable(case) == ""
    case.use(at="2026-12-21T07:00:00+00:00", backfilled=True)
    assert removable(case) == "ConversationHeldError"


def test_it_stays_while_the_setting_is_off(case):
    case.settings["enable_legal_case_records"] = False
    assert removable(case) == "ConversationHeldError"


def test_it_stays_while_a_standard_group_on_hold_also_covers_it(case):
    case.groups.put({"id": "team", "name": "Team", "lifecycle": {"hold": {"active": True}}})
    case.use(group_id="team")
    assert removable(case) == "ConversationHeldError"


def test_it_stays_when_a_held_group_is_only_named_by_the_conversation(case):
    case.groups.put({**LEGAL_GROUP, "id": "other-case"})
    case.conversations.put({"id": "c1", "user_id": "dana", "context": [{"scope": "group", "id": "other-case"}]})
    assert removable(case) == "ConversationHeldError"


@pytest.mark.parametrize("container", ["case_conversation_records", "messages", "workspace_conversation_usage"])
def test_a_check_that_fails_refuses(case, container):
    getattr(case, container).error = CosmosHttpResponseError(status_code=503, message="down")
    assert removable(case) == "LegalHoldUnavailableError"


@pytest.mark.parametrize("message", [
    {"role": "file", "file_content_source": "blob", "blob_path": "dana/c1/ledger.xlsx"},
    {"role": "file", "file_content_source": "workspace", "workspace_document_id": "d1"},
    {"role": "file", "filename": "unknown.bin"},
    {"role": "image", "file_content_source": "blob", "blob_path": "dana/c1/images/x.png"},
    {"role": "image", "content": "[UPLOADED_IMAGE] site.png"},
    {"role": "assistant_artifact", "artifact_kind": "conversation_memory"},
    {"role": "assistant", "metadata": {"saved_analyses": [{"id": "s1"}]}},
    {"role": "assistant", "metadata": {"image_revisions": {"current": 1}}},
])
def test_a_conversation_with_files_stored_elsewhere_stays_and_says_why(case, message):
    # From before the case was used: deleting the conversation would delete it all the same.
    case.say("early", message.pop("role"), "2026-12-21T07:30:00", **message)
    assert removable(case) == "ConversationFilesHeldError"


def test_files_stored_on_the_message_itself_do_not_stop_it(case):
    case.say("f1", "file", "2026-12-21T09:58:00", file_content="")
    case.say("i1", "image", "2026-12-21T09:59:00", content="data:image/png;base64,AA")
    assert removable(case) == ""


def test_the_refusal_names_neither_the_group_nor_the_matter(case):
    refusal = case.hold.ConversationFilesHeldError()
    assert refusal.code == "conversation_retained" and refusal.status_code == 409
    assert "Case 12" not in refusal.public_message and "legal" not in refusal.public_message.lower()


def test_only_whole_conversation_deletes_use_the_wider_rule():
    callers = {}
    for path in APP.glob("*.py"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if "assert_conversation_removable" not in text:
            continue
        count = len(re.findall(r"^ +assert_conversation_removable\(", text, re.MULTILINE))
        if count and path.name != "functions_legal_hold.py":
            callers[path.name] = count
    assert callers == {
        "route_backend_conversations.py": 2,  # one conversation, and several at once
        "route_backend_collaboration.py": 1,  # a shared one, before participants are told
        "functions_collaboration.py": 1,  # the same delete, and retention of shared ones
        "functions_retention_policy.py": 1,
    }

@pytest.mark.parametrize("state", ["archiving", "gaps"])
def test_it_stays_while_the_group_is_being_archived(case, state):
    lifecycle = {**LEGAL_GROUP["lifecycle"], "archive": {"state": state}}
    case.groups.put({**LEGAL_GROUP, "lifecycle": lifecycle})
    assert removable(case) == "ConversationHeldError"
    case.groups.put({**LEGAL_GROUP, "lifecycle": {**lifecycle, "archive": {"state": "archived"}}})
    assert removable(case) == ""


def test_it_stays_when_the_case_was_used_before_the_group_became_legal(case):
    legal = {"since": "2026-12-21T10:00:30+00:00", "origin": "converted"}
    case.groups.put({**LEGAL_GROUP, "lifecycle": {**LEGAL_GROUP["lifecycle"], "legal": legal}})
    assert removable(case) == "ConversationHeldError"


def test_it_stays_when_a_message_is_too_large_to_copy(case):
    case.case_conversation_records.too_large = {"message|conversations:c1|a1"}
    assert removable(case) == "ConversationHeldError"


def test_a_shared_conversation_can_be_removed_with_its_hidden_source(case):
    case.conversations.put({"id": "hidden", "user_id": "dana", "collaboration_conversation_id": "s1"})
    case.collaboration_conversations.put({"id": "s1", "created_by_user_id": "ben", "source_conversation_id": "hidden"})
    case.say("h-q", "user", "2026-12-21T10:00:00", conversation_id="hidden")
    case.use("s1", conversation_kind="collaboration")
    assert removable(case, "s1", "collaboration_conversations") == ""
    assert case.kept("s1") == ["h-q"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
