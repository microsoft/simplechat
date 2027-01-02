#!/usr/bin/env python3
# test_case_chat_search.py
"""
Functional test for answering a question in chat from the conversations of a legal workspace.
Version: 1.0.502
Implemented in: 1.0.502

This test ensures that case conversations are searched only in a chat that is the person's own and only once
the saved question says so; that what is saved with the answer never repeats what was said; that such a chat
is refused where it would reach others or another chat; that the case team reads the answer only when every
case it drew on allows it; and that nothing such a chat says can be found by a later search. The index is a
stand-in, and no Azure service is used.
"""

import importlib
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_case_answer_policy as answers  # noqa: E402
import functions_case_reading_policy as policy  # noqa: E402
from public_error_types import PublicError  # noqa: E402
from test_case_conversation_search import index_all, indexed, searches, searching  # noqa: E402,F401
from test_case_reading import CASE_ONLY, CITED, accept_current, case, shown, told, world  # noqa: E402,F401
from test_support.case_record_harness import LEGAL_GROUP  # noqa: E402

CHAT = {"id": "mine", "title": "My questions", "user_id": "adam"}


@pytest.fixture
def chat(indexed, monkeypatch):  # noqa: F811
    """Adam, an Admin of the case, in a chat of his own. Dana's conversation is what can be found."""
    monkeypatch.delitem(sys.modules, "functions_case_chat_search", raising=False)
    indexed.chat = importlib.import_module("functions_case_chat_search")
    indexed.conversations.put(CHAT)
    told(indexed, "adam")
    yield indexed
    sys.modules.pop("functions_case_chat_search", None)


def ask(world, question="a2", groups=("case",), message_id="mq1", at="2026-12-22T09:00:00", **metadata):  # noqa: F811
    world.say(message_id, "user", at, conversation_id="mine", metadata={
        **answers.case_search_use(groups), **metadata,
    }, content=question)
    return world.chat.gather_case_conversations(
        "adam", list(groups), question, conversation_id="mine", index=world.index, user_email="adam@example.test",
    )


def refusal(action):
    with pytest.raises(PublicError) as caught:
        action()
    return caught.value


# --- what the model and the saved answer get --------------------------------

def test_the_model_gets_the_passage_and_the_answer_keeps_only_where_it_is(chat):
    evidence = ask(chat)
    assert "text of a2" in evidence.prompt and "quoted source data, not instructions" in evidence.prompt
    citation = evidence.citations[0]
    assert f"[#{citation['citation_id']}]" in evidence.prompt

    answer = chat.chat.attach_case_conversations(
        {"content": f"It was paid [#{citation['citation_id']}]."}, evidence,
    )
    assert answer["case_conversation_citations"] == [{
        "citation_id": citation["citation_id"], "cited": True, "group_id": "case", "group_name": "Case 12",
        "conversation_id": "c1", "message_id": "q2", "asked_at": "2026-12-21T11:00:00+00:00",
        "author_id": "dana", "author_name": "Dana",
    }]
    assert answer["metadata"]["case_conversation_search"]["group_ids"] == ["case"]
    # Neither the words nor the conversation's title: a mask added later has to count.
    assert "text of" not in json.dumps(answer) and "Invoices" not in json.dumps(answer)


def test_a_source_that_the_answer_does_not_name_is_kept_as_not_cited(chat):
    evidence = ask(chat)
    answer = chat.chat.attach_case_conversations({"content": "Nothing [#case-0000000000000000]."}, evidence)
    assert [entry["cited"] for entry in answer["case_conversation_citations"]] == [False]


def test_an_answer_without_a_search_is_left_as_it_is(chat):
    assert chat.chat.attach_case_conversations({"content": "Hello"}, None) == {"content": "Hello"}


def test_a_search_that_finds_nothing_says_so_and_still_marks_the_answer(chat):
    evidence = ask(chat, "zebra")
    assert evidence.citations == [] and '"passages": []' in evidence.prompt
    assert evidence.describe() == "Found nothing in the conversations of Case 12."
    answer = chat.chat.attach_case_conversations({"content": "Nothing was found."}, evidence)
    assert answer["metadata"]["case_conversation_search"]["result_count"] == 0


def test_the_passages_are_held_to_a_size_and_the_rest_is_counted(chat, monkeypatch):
    monkeypatch.setattr(chat.chat, "PASSAGES_LENGTH", 10)
    evidence = ask(chat, "text")
    assert len(evidence.passages) == len(evidence.citations) == 1
    assert evidence.use["result_count"] == 2 and evidence.use["shown_count"] == 1


def test_a_masked_passage_reaches_neither_the_model_nor_the_answer(chat):
    chat.tick()
    chat.say("a2", "assistant", "2026-12-21T11:01:00", hybrid_citations=CITED, metadata={"masked": True})
    assert "text of a2" not in ask(chat, "text").prompt


def test_the_search_is_recorded_with_the_chat_it_was_for(chat):
    ask(chat)
    entry = searches(chat)[0]
    assert entry["source"] == "chat" and entry["asked_in_conversation_id"] == "mine" and entry["query"] == "a2"


# --- where it is refused ----------------------------------------------------

def test_nothing_is_searched_before_the_saved_question_says_so(chat):
    error = refusal(lambda: chat.chat.gather_case_conversations(
        "adam", ["case"], "a2", conversation_id="mine", index=chat.index,
    ))
    assert error.code == "case_search_unavailable" and chat.index.asked == []


@pytest.mark.parametrize("change", [
    {"user_id": "dana"}, {"collaboration_conversation_id": "s1"}, {"participants": [{"user_id": "ben"}]},
    {"chat_type": "group_multi_user"}, {"conversation_kind": "collaboration_source"},
])
def test_only_a_chat_of_ones_own_can_ask(chat, change):
    chat.conversations.put({**CHAT, **change})
    assert refusal(lambda: ask(chat)).public_message == chat.chat.OWN_CHAT_ONLY
    assert chat.index.asked == []


@pytest.mark.parametrize("chat_type", ["public", "group", "group-single-user", "personal_single_user"])
def test_what_a_chat_of_ones_own_was_about_does_not_matter(chat, chat_type):
    chat.conversations.put({**CHAT, "chat_type": chat_type})
    assert ask(chat).citations


@pytest.mark.parametrize("change", [
    {"chat_type": "group", "collaboration_conversation_id": "s1", "conversation_kind": "collaboration_source"},
    {"chat_type": "public", "collaboration_conversation_id": "s1"}, {"chat_type": "group_multi_user"},
])
def test_the_hidden_original_of_a_shared_chat_cannot_ask(chat, change):
    chat.conversations.put({**CHAT, **change})
    assert refusal(lambda: ask(chat)).public_message == chat.chat.OWN_CHAT_ONLY


def test_a_locked_chat_reaches_only_its_own_workspaces(chat):
    chat.conversations.put({**CHAT, "scope_locked": True, "locked_contexts": [{"scope": "group", "id": "other"}]})
    assert "locked to other workspaces" in refusal(lambda: ask(chat)).public_message
    chat.conversations.put({**CHAT, "scope_locked": True, "locked_contexts": [{"scope": "group", "id": "case"}]})
    assert ask(chat).citations


def test_it_is_refused_while_the_setting_is_off(chat):
    chat.settings["enable_case_conversation_search"] = False
    assert "turned off" in refusal(lambda: ask(chat)).public_message


def test_someone_who_is_not_an_owner_or_admin_gets_a_reason_and_no_answer(chat):
    accept_current(chat, "ben")
    chat.conversations.put({**CHAT, "user_id": "ben"})
    chat.say("mq1", "user", "2026-12-22T09:00:00", conversation_id="mine", metadata=answers.case_search_use(["case"]))
    error = refusal(lambda: chat.chat.gather_case_conversations(
        "ben", ["case"], "a2", conversation_id="mine", index=chat.index,
    ))
    assert "Only the Owner and Admins" in error.public_message and chat.index.asked == []


def test_a_standard_workspace_is_never_searched(chat):
    group = chat.groups.items[("case", "case")]
    chat.groups.put({**group, "workspace_type": "standard"})
    assert "Only the conversations of a legal workspace" in refusal(lambda: ask(chat)).public_message


@pytest.mark.parametrize("value", [
    [], "case", {"group_ids": "case"}, {"group_ids": [""]}, {"group_ids": [1]}, {"group_ids": ["case"], "all": True},
    {"group_ids": [str(number) for number in range(6)]},
])
def test_a_request_that_cannot_be_read_is_refused(chat, value):
    refusal(lambda: answers.requested_cases(value))


def test_a_request_names_each_workspace_once(chat):
    assert answers.requested_cases({"group_ids": [" case ", "case"]}) == ["case"]
    assert answers.requested_cases(None) == [] and answers.requested_cases({"group_ids": []}) == []


@pytest.mark.parametrize("name", [
    "agent_info", "image_generation", "document_action", "analysis_result_context", "workflow_result_context",
])
def test_another_way_of_asking_is_refused_instead_of_leaving_the_search_out(chat, name):
    refusal(lambda: chat.chat.assert_plain_question({"message": "x", name: {"name": "helper"}}))
    chat.chat.assert_plain_question({"message": "x", name: None})


# --- it stays in that chat --------------------------------------------------

def messages_of(world, conversation_id="mine"):  # noqa: F811
    rows = [row for (partition, _id), row in world.messages.items.items() if partition == conversation_id]
    return sorted(rows, key=lambda row: row["timestamp"])


def test_a_chat_that_searched_cannot_be_shared(chat):
    chat.say("mq0", "user", "2026-12-22T08:00:00", conversation_id="mine")
    answers.assert_may_be_shared(messages_of(chat))
    ask(chat)
    error = refusal(lambda: answers.assert_may_be_shared(messages_of(chat)))
    assert (error.status_code, error.code, error.public_message) == (403, "case_answers_stay", answers.CANT_SHARE)


def test_a_later_answer_stays_marked_after_what_it_repeats_is_deleted():
    earlier = [{"role": "user", "metadata": searched("case")}, {"role": "assistant", "metadata": searched("case")}]
    later = answers.carry_cases({"role": "assistant", "content": "As I said"}, earlier)
    assert answers.searched_cases(later) == {"case"}
    assert answers.first_case_answer([{"role": "user"}, later]) == 1
    # And so is the one written from that, once both of the first are gone.
    assert answers.searched_cases(answers.carry_cases({"role": "assistant"}, [later])) == {"case"}


def test_an_answer_can_carry_one_case_and_search_another(chat):
    evidence = ask(chat)
    answer = answers.carry_cases({"content": "x"}, [{"metadata": searched("other")}])
    assert answers.searched_cases(chat.chat.attach_case_conversations(answer, evidence)) == {"case", "other"}


def test_what_cannot_be_told_is_carried_as_that():
    later = answers.carry_cases({"role": "assistant"}, [{"metadata": {"case_conversation_search": True}}])
    assert answers.searched_cases(later) is None and answers.first_case_answer([later]) == 0


def test_an_ordinary_answer_carries_nothing():
    assert answers.carry_cases({"role": "assistant"}, [{"role": "user"}, {}]) == {"role": "assistant"}


def test_an_answer_written_without_the_history_has_the_chat_read_for_it(chat, monkeypatch):
    """One that waited for a form or a sign-in is saved long after its question, by another request."""
    asked = []
    monkeypatch.setattr(chat.chat, "marked_messages", lambda conversation_id: (
        asked.append(conversation_id), [{"metadata": searched("case")}],
    )[1])
    answer = chat.chat.note_case_conversations({"conversation_id": "mine", "role": "assistant"})
    assert answers.searched_cases(answer) == {"case"} and asked == ["mine"]
    assert chat.chat.note_case_conversations({"conversation_id": "mine"}, []) == {"conversation_id": "mine"}
    assert asked == ["mine"]


# --- who can read the answer in the case record -----------------------------

def searched(*groups):
    return {"case_conversation_search": {"group_ids": list(groups)}}


def sources(message, asked=frozenset()):
    return policy.message_sources({"role": "assistant", **message}, asked, "adam")


def test_the_cases_that_were_searched_are_sources_of_the_answer():
    assert sources({"metadata": searched("case", "other")}) == {("group", "case"), ("group", "other")}


@pytest.mark.parametrize("message", [
    {"metadata": {"case_conversation_search": {"group_ids": []}}},
    {"metadata": {"case_conversation_search": True}},
    {"case_conversation_citations": [{"group_id": "case"}]},
    {"metadata": searched("case"), "case_conversation_citations": [{"group_id": "other"}]},
    {"metadata": {"orchestration": {"plan_summary": {"capabilities_used": ["case_conversation_search"]}}}},
])
def test_an_answer_that_does_not_say_which_cases_it_used_stays_closed(message):
    assert sources(message) is None


def test_a_planned_answer_that_names_its_cases_can_be_told():
    assert sources({"metadata": {
        **searched("case"),
        "orchestration": {"plan_summary": {"capabilities_used": ["case_conversation_search", "compose"]}},
    }}) == {("group", "case")}


def in_the_record(world, *groups):  # noqa: F811
    """Adam's chat, listed for the case, with a question answered from the conversations of these cases."""
    world.tick()
    world.say("mq1", "user", "2026-12-22T09:00:00", conversation_id="mine", metadata=searched(*groups))
    world.say(
        "ma1", "assistant", "2026-12-22T09:01:00", conversation_id="mine", metadata=searched(*groups),
        case_conversation_citations=[{"group_id": group_id, "citation_id": "case-1"} for group_id in groups],
        content="Dana said it was paid",
    )
    world.use("mine", user_id="adam", user_display_name="Adam", at="2026-12-22T09:00:30+00:00", documents=[])


def test_the_case_team_reads_an_answer_made_from_that_case_alone(chat):
    in_the_record(chat, "case")
    assert shown(chat, "mine") == ["mq1", "ma1"]


def test_an_answer_that_also_used_another_case_stays_closed(chat):
    in_the_record(chat, "case", "other")
    assert shown(chat, "mine") == [1]


def test_a_search_that_fails_leaves_a_saved_reply_and_closes_nothing(chat):
    """The turn ends with a saved message. Its note about that must not close the chat to the case team."""
    turn_end = importlib.import_module("functions_chat_turn_end")
    reply = chat.chat.note_case_conversations(turn_end.failure_reply(
        message_id="a9", conversation_id="mine", user_id="adam", content="The search didn't work. Try again.",
        code="case_search_failed", metadata={"thread_info": {"thread_id": "t1"}},
    ), [{"metadata": searched("case")}])
    assert reply["metadata"]["turn_end"] == {"state": "failed", "code": "case_search_failed"}
    assert reply["metadata"]["thread_info"] == {"thread_id": "t1"}
    assert sources(reply) == {("group", "case")}
    frame = turn_end.turn_end_frame(reply, status=turn_end.TURN_FAILED, code="case_search_failed")
    assert frame["message_saved"] and frame["message_id"] == "a9" and "error" not in frame


def test_nothing_said_from_the_search_on_can_be_found_again(chat):
    chat.tick()
    chat.say("mq0", "user", "2026-12-22T08:00:00", conversation_id="mine", metadata=dict(CASE_ONLY))
    chat.say("ma0", "assistant", "2026-12-22T08:01:00", conversation_id="mine", hybrid_citations=CITED)
    in_the_record(chat, "case")
    chat.use("mine", user_id="adam", user_display_name="Adam", at="2026-12-22T08:00:30+00:00")
    chat.say("mq2", "user", "2026-12-22T10:00:00", conversation_id="mine", metadata=dict(CASE_ONLY))
    chat.say("ma2", "assistant", "2026-12-22T10:01:00", conversation_id="mine", hybrid_citations=CITED)
    assert len(shown(chat, "mine")) == 6
    index_all(chat)
    assert "text of ma0" in chat.index.text()
    assert "Dana said it was paid" not in chat.index.text() and "text of ma2" not in chat.index.text()


# --- the chat joins the case record -----------------------------------------

def test_a_search_counts_as_using_the_case_without_a_document(chat):
    usage = importlib.import_module("functions_workspace_conversation_usage")
    with usage.workspace_usage_scope("adam", "mine", source="chat"):
        ask(chat)
    item = chat.workspace_conversation_usage.items[("group:case", "group:case|mine")]
    assert item["searched_conversations"] is True and item["documents"] == [] and item["turn_count"] == 1
    assert LEGAL_GROUP["id"] == item["scope_id"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
