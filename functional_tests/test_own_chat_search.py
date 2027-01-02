#!/usr/bin/env python3
# test_own_chat_search.py
"""
Functional test for searching the chats a person is in.
Version: 1.0.504
Implemented in: 1.0.504

This test ensures that a search returns only what the person could read by opening the chat at that moment,
whatever the index holds: a chat of their own, a shared chat they joined and haven't left, or a chat open to a
group they are in. An invitation that is pending or declined, a chat they left and a chat of someone else give
nothing. It also ensures that the background pass indexes only chats of people who use the search, takes out
what is gone, and that a chat is found by a group it used. The index is a stand-in, and no Azure service is used.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

from public_error_types import PublicError  # noqa: E402
from test_support.own_chat_harness import GROUPS, MODULES, OwnChats  # noqa: E402


@pytest.fixture
def world(monkeypatch):
    world = OwnChats().install(monkeypatch)
    yield world
    for name in MODULES:
        sys.modules.pop(name, None)


# --- which chats ------------------------------------------------------------

def test_a_chat_of_ones_own_is_found_with_its_place(world):
    world.private()
    world.run()
    body = world.find("budget")
    assert body == {
        "results": [{
            "conversation_id": "p1", "message_id": "p1-q1", "title": "Title p1",
            "text": "budget question\n\nbudget answer", "asked_at": "2026-12-21T11:00:00", "author_name": "",
            "shared": False, "others_wrote": False,
        }],
        "conversations": 1, "not_searchable_yet": 0, "refused_group_ids": [], "unavailable_count": 0, "incomplete": False,
    }


def test_someone_elses_chat_is_never_found_even_when_it_is_named(world):
    world.private("p1", "ben")
    world.run()
    assert world.found("budget", "ben") == ["p1"]
    assert world.found("budget") == []
    body = world.find("budget", choice={"conversation_ids": ["p1", "missing"]})
    # A chat that is someone else's and one that doesn't exist look the same.
    assert body["results"] == [] and body["unavailable_count"] == 2


def test_a_shared_chat_is_found_for_everyone_in_it_with_who_asked(world):
    world.shared()
    world.run()
    for person in ("ana", "ben"):
        (result,) = world.find("contract", person)["results"]
        assert (result["author_name"], result["shared"], result["others_wrote"]) == ("Ben", True, True)
    assert world.found("contract", "cy") == []


def test_a_chat_everyone_else_has_left_is_still_found(world):
    world.shared()
    world.join("s1", "ben", "removed")
    world.run()
    assert world.found("contract") == ["s1"]


@pytest.mark.parametrize("status", ["pending", "declined", "removed", "left"])
def test_an_invitation_that_is_not_accepted_and_a_chat_that_was_left_are_not_found(world, status):
    world.shared()
    world.run()
    assert world.found("contract", "ben") == ["s1"]
    world.join("s1", "ben", status)
    # In the very next search, with the index as it was.
    assert "s1" in world.index.chats()
    assert world.found("contract", "ben") == [] and world.found("contract") == ["s1"]
    assert world.find("contract", "ben", {"conversation_ids": ["s1"]})["unavailable_count"] == 1


def test_someone_who_joins_finds_it_at_once(world):
    world.shared(people=("ana",))
    world.run()
    world.join("s1", "cy")
    assert world.found("contract", "cy") == ["s1"]


def test_leaving_while_a_search_runs_counts(world):
    """The list was made while Ben was in the chat. Each result is checked again."""
    world.shared()
    world.run()
    honest = world.index.find

    def find(*args, **values):
        world.join("s1", "ben", "removed")
        return honest(*args, **values)

    world.index.find = find
    assert world.found("contract", "ben") == []


def test_a_chat_open_to_the_group_is_found_by_each_member_and_by_nobody_who_left_it(world):
    world.shared("g1", people=("ana",), group_id="team")
    world.run()
    assert world.found("contract", "cy") == ["g1"]
    roles = {"ana": "Owner", "ben": "User"}
    world.groups.put({**GROUPS[0], "roles": roles})
    assert world.found("contract", "cy") == []
    world.groups.put({**GROUPS[0], "roles": roles, "status": "inactive"})
    assert world.found("contract") == []


def test_a_group_chat_is_indexed_for_an_admin_of_the_group(world):
    """Admins are kept in a list of their own, apart from the other members."""
    world.groups.put({**GROUPS[0], "roles": {"ana": "Owner", "cy": "Admin"}})
    world.shared("g1", people=("ana",), group_id="team")
    world.run()
    assert world.found("contract", "cy") == ["g1"]


def test_a_group_chat_for_invited_people_is_not_found_by_the_rest_of_the_group(world):
    world.shared("g1", people=("ana",), group_id="team", scope={
        "type": "group", "group_id": "team", "visibility_mode": "invited_members",
    })
    world.run()
    assert world.found("contract") == ["g1"] and world.found("contract", "cy") == []
    world.join("g1", "cy", "pending")
    assert world.found("contract", "cy") == []


def test_a_group_whose_agreement_was_not_accepted_gives_nothing(world):
    world.shared("g1", people=("ana",), group_id="team")
    world.run()
    world.agreement_needed.add(("team", "ana"))
    assert world.found("contract") == []


def test_the_hidden_original_behind_a_shared_chat_is_not_found_beside_it(world):
    world.private("hidden", words="contract", collaboration_conversation_id="s1")
    world.private("source", words="contract", conversation_kind="collaboration_source")
    world.shared()
    world.run()
    assert world.index.chats() == {"s1"}
    assert world.found("contract", choice={"all": True, "conversation_ids": ["hidden", "source"]}) == ["s1"]


def test_a_chat_chosen_twice_is_searched_once(world):
    world.private(context=[{"type": "primary", "scope": "group", "id": "team"}])
    world.run()
    body = world.find("budget", choice={"all": True, "group_ids": ["team"], "conversation_ids": ["p1"]})
    assert len(body["results"]) == 1 and body["conversations"] == 1


def test_the_chat_that_asks_is_left_out(world):
    world.private("p1")
    world.private("p2")
    world.run()
    body = world.find("budget", leave_out="p1", choice={"all": True, "conversation_ids": ["p1"]})
    assert [result["conversation_id"] for result in body["results"]] == ["p2"] and body["unavailable_count"] == 0


def test_a_chat_hidden_from_the_list_is_found_only_when_it_is_named(world):
    world.private(is_hidden=True)
    world.shared()
    world.join("s1", "ana", is_hidden=True)
    world.run()
    assert world.found("budget contract") == []
    assert world.found("budget contract", choice={"conversation_ids": ["p1", "s1"]}) == ["p1", "s1"]


# --- what of a chat ---------------------------------------------------------

@pytest.mark.parametrize("store, chat", [("messages", "p1"), ("collaboration_messages", "s1")])
def test_a_mask_counts_for_everyone_in_the_next_search(world, store, chat):
    world.private(words="secret")
    world.shared(words="secret")
    world.run()
    message = world.__getattr__(store).items[(chat, f"{chat}-q1")]
    world.__getattr__(store).put({**message, "metadata": {**message["metadata"], "masked": True}})
    answer = world.__getattr__(store).items[(chat, f"{chat}-a1")]
    world.__getattr__(store).put({**answer, "content": "secret answer", "metadata": {"masked": True}})
    people = ("ana", "ben") if chat == "s1" else ("ana",)
    for person in people:
        assert chat not in world.found("secret", person)
    world.tick()
    world.state.note_chat_to_check(chat)
    world.run()
    assert all("secret" not in entry.content for entry in world.index.entries.values() if entry.conversation_id == chat)


@pytest.mark.parametrize("metadata", [
    {"content_moderation": {"removed": True}}, {"chat_content_checks": {"decision": "block"}},
])
def test_a_reply_that_was_removed_or_blocked_is_neither_found_nor_indexed(world, metadata):
    world.private()
    world.exchange("p1", "salary", 2, answer={"content": "withheld words", "metadata": metadata})
    world.run()
    assert "withheld" not in world.index.text() and world.found("withheld") == []
    assert world.found("salary") == ["p1"]


def test_a_deleted_message_is_not_found(world):
    world.private()
    world.run()
    for message_id in ("p1-q1", "p1-a1"):
        world.messages.delete(message_id, "p1")
    assert world.found("budget") == []


@pytest.mark.parametrize("role", ["user", "assistant"])
def test_a_chat_with_answers_from_a_case_is_left_out_altogether(world, role):
    world.private()
    world.run()
    assert world.found("budget") == ["p1"]
    world.say("p1-x", role, "2026-12-21T12:00:00", conversation_id="p1", metadata={
        "case_conversation_search": {"group_ids": ["case"]},
    })
    assert world.found("budget") == []
    world.state.note_chat_to_check("p1")
    world.run()
    assert world.index.entries == {}


def test_a_private_chat_that_repeats_a_shared_one_says_so(world):
    world.private(words="budget")
    world.exchange("p1", "repeated", 2, answer={"metadata": {"own_conversation_search": {"from_shared_chats": True}}})
    world.run()
    (result,) = world.find("repeated")["results"]
    assert result["shared"] is False and result["others_wrote"] is True


def test_an_index_that_is_behind_or_wrong_is_not_believed(world):
    world.private("p1")
    world.private("p2", "ben")
    world.run()
    entries = list(world.index.entries.values())
    world.index.find = lambda *_args, **_values: [
        *({"id": entry.id, "conversation_id": entry.conversation_id, "content_version": entry.content_version}
          for entry in entries if entry.conversation_id == "p2"),
        *({"id": entry.id, "conversation_id": "p1", "content_version": "old"} for entry in entries),
        {"id": "made-up", "conversation_id": "p1", "content_version": "x"}, {},
    ]
    assert world.find("budget")["results"] == []


def test_a_chat_that_cannot_be_checked_is_left_out_and_said_to_be(world):
    world.private("p1")
    world.shared(words="budget")
    world.run()
    world.messages.error = OSError("no connection")
    body = world.find("budget")
    assert [result["conversation_id"] for result in body["results"]] == ["s1"] and body["incomplete"] is True


@pytest.mark.parametrize("store", ["conversations", "collaboration_user_state", "own_conversation_search"])
def test_nothing_is_returned_when_who_is_in_what_cannot_be_read(world, store):
    world.private()
    world.run()
    if store == "collaboration_user_state":
        sys.modules["functions_collaboration"].list_personal_collaboration_conversations_for_user = (
            lambda _user_id: (_ for _ in ()).throw(OSError("private details"))
        )
    else:
        world.__getattr__(store).error = OSError("private details")
    with pytest.raises(PublicError) as caught:
        world.find("budget")
    assert caught.value.code == "own_chat_search_unavailable" and "private details" not in caught.value.public_message


def test_it_finds_nothing_while_it_is_turned_off(world):
    world.private()
    world.run()
    for value in (False, "true", None):
        world.settings["enable_own_conversation_search"] = value
        with pytest.raises(PublicError) as caught:
            world.find("budget")
        assert caught.value.code == "own_chat_search_refused"


@pytest.mark.parametrize("query", ["", "   ", "x" * 1001])
def test_a_search_needs_words(world, query):
    with pytest.raises(PublicError):
        world.find(query)


# --- by group ---------------------------------------------------------------

CITED = {"hybrid_citations": [{"document_id": "d1", "group_id": "team", "file_name": "plan.pdf"}]}


@pytest.mark.parametrize("values, answer", [
    ({"context": [{"type": "primary", "scope": "group", "id": "team"}]}, None),
    ({"locked_contexts": [{"scope": "group", "id": "team"}]}, None),
    ({"used_documents": [{"document_id": "d1", "scope": {"type": "group", "id": "team"}}]}, None),
    ({}, CITED),
])
def test_a_chat_that_used_the_group_is_found_by_it(world, values, answer):
    world.private("p1", **values)
    if answer:
        world.exchange("p1", "budget", 2, answer=answer)
    world.private("p2")
    world.run()
    assert world.found("budget", choice={"group_ids": ["team"]}) == ["p1"]


def test_a_shared_chat_of_the_group_is_found_by_it(world):
    world.shared("g1", group_id="team")
    world.shared("s1")
    world.run()
    assert world.found("contract", choice={"group_ids": ["team"]}) == ["g1"]


def test_a_group_the_person_is_not_in_gives_nothing_and_is_named(world):
    world.private(context=[{"scope": "group", "id": "other"}])
    world.run()
    body = world.find("budget", choice={"group_ids": ["other", "missing"]})
    assert body["results"] == [] and body["refused_group_ids"] == ["missing", "other"] and world.index.asked == []
    # Having left the group doesn't take the person's own chat away from them.
    assert world.found("budget") == ["p1"]


@pytest.mark.parametrize("usage_index_on", [True, False])
def test_the_groups_a_turn_read_are_kept_even_when_nothing_was_cited(world, usage_index_on):
    world.settings["enable_workspace_conversation_usage_index"] = usage_index_on
    usage = sys.modules["functions_workspace_conversation_usage"]
    world.private()
    with usage.workspace_usage_scope("ana", "p1", source="chat"):
        usage.note_document_use([{"document_id": "d1", "group_id": "team"}], "ana")
    assert world.state.read_used_groups(["p1"]) == {"p1": ["team"]}
    assert bool(world.workspace_conversation_usage.items) is usage_index_on
    world.run()
    assert world.found("budget", choice={"group_ids": ["team"]}) == ["p1"]


def test_no_group_is_kept_while_the_search_is_off(world):
    world.settings["enable_own_conversation_search"] = False
    world.state.note_used_groups("p1", ["team"])
    assert world.own_conversation_search.items == {}


def test_a_copy_of_a_chat_used_what_the_first_one_used(world):
    world.state.note_used_groups("p1", ["team"])
    world.private("p2", forked_from={"conversation_id": "p1"})
    world.run()
    assert world.found("budget", choice={"group_ids": ["team"]}) == ["p2"]


def test_a_chat_that_was_not_read_yet_is_counted_when_a_group_is_chosen(world):
    world.private("p1")
    world.run()
    world.private("p2")
    body = world.find("budget", choice={"group_ids": ["team"]})
    assert body["conversations"] == 0 and body["not_searchable_yet"] == 1


# --- the background pass ----------------------------------------------------

def test_everyones_chats_are_added_without_anyone_searching_first(world):
    world.private("p1")
    world.private("p2", "ben")
    world.shared("s1", people=("ana", "ben"))
    world.shared("s2", people=("ben", "cy"))
    world.run()
    assert world.index.chats() == {"p1", "p2", "s1", "s2"}
    assert "ana" not in world.index.text().lower()
    assert world.pieces.own_chat_index_progress("g1") == {
        "conversations": 4, "waiting": 0, "filled": True, "older_than": 1_000,
    }


def test_older_chats_are_added_newest_first_a_few_at_a_time_and_a_restart_goes_on_from_there(world, monkeypatch):
    monkeypatch.setattr(world.pieces, "OLDER_CHATS_PER_PASS", 2)
    monkeypatch.setattr(world.pieces, "OLDER_CHATS_AT_A_TIME", 2)
    for number in range(1, 6):
        world.private(f"p{number}")
        world.tick(1_000)
    world.run()
    assert world.index.chats() == {"p5", "p4"}
    progress = world.pieces.own_chat_index_progress("g1")
    assert progress["filled"] is False and progress["older_than"] == world.conversations.items[("p4", "p4")]["_ts"]
    assert world.find("budget")["not_searchable_yet"] == 3
    world.tick(1_000)
    world.run()
    assert world.index.chats() == {"p5", "p4", "p3", "p2"}
    world.run()
    world.run()
    assert len(world.index.chats()) == 5 and world.pieces.own_chat_index_progress("g1")["filled"] is True


def test_many_chats_from_the_same_second_are_all_added(world, monkeypatch):
    """An import can give thousands of chats the same time."""
    monkeypatch.setattr(world.pieces, "OLDER_CHATS_AT_A_TIME", 2)
    for number in range(7):
        world.private(f"p{number}")
    world.run()
    assert len(world.index.chats()) == 7


def test_a_pass_that_runs_out_of_time_does_not_lose_its_place(world, monkeypatch):
    for number in range(4):
        world.private(f"p{number}")
    world.tick(10_000)
    honest, done = world.pieces.index_chat, []

    def index_chat(chat, *args):
        done.append(chat.id)
        if len(done) == 2:
            monkeypatch.setattr(world.pieces._Pass, "out_of_time", True)
        return honest(chat, *args)

    monkeypatch.setattr(world.pieces, "index_chat", index_chat)
    world.run()
    assert len(world.index.chats()) == 2 and world.pieces.own_chat_index_progress("g1")["filled"] is False
    monkeypatch.setattr(world.pieces._Pass, "out_of_time", False)
    world.run()
    assert len(world.index.chats()) == 4 and sorted(done) == sorted(set(done))


def test_chats_that_always_fail_do_not_stop_the_rest_from_being_added(world, monkeypatch):
    """More of them than the number of failures in a row that ends a step."""
    for number in range(8):
        world.private(f"bad{number}")
        world.tick()
    world.private("good", at=None)
    world.conversations.items[("good", "good")]["_ts"] = 1
    honest = world.pieces.index_chat

    def index_chat(chat, *args):
        if chat.id.startswith("bad"):
            raise OSError("no")
        return honest(chat, *args)

    monkeypatch.setattr(world.pieces, "index_chat", index_chat)
    for _pass in range(3):
        world.run()
    assert world.index.chats() == {"good"} and world.pieces.own_chat_index_progress("g1")["waiting"] == 8


@pytest.mark.parametrize("store, chat", [("messages", "p1"), ("collaboration_messages", "s1")])
def test_text_that_is_masked_goes_out_of_the_index_with_the_next_pass(world, store, chat):
    """Masking changes the message and not the chat, so nothing else says that it happened."""
    world.private(words="secret")
    world.shared(words="secret")
    world.run()
    world.tick(10_000)
    world.run()
    message = getattr(world, store).items[(chat, f"{chat}-a1")]
    getattr(world, store).put({**message, "metadata": {"masked": True}})
    world.run()
    assert "secret answer" not in repr([e.content for e in world.index.entries.values() if e.conversation_id == chat])


def test_what_changed_while_the_search_was_off_is_found_when_it_is_on_again(world):
    world.private("p1")
    world.private("p2")
    world.run()
    world.settings["enable_own_conversation_search"] = False
    world.tick(1_000_000)
    world.exchange("p1", "holiday", 2)
    world.private("p3")
    world.state.note_chat_deleted("p2")
    world.conversations.delete("p2", "p2")
    world.run()
    assert world.index.chats() == {"p1", "p2"}
    world.settings["enable_own_conversation_search"] = True
    world.run()
    assert world.index.chats() == {"p1", "p3"} and world.found("holiday") == ["p1"]


def test_the_first_search_says_that_nothing_is_ready_and_the_next_pass_makes_it_so(world):
    world.private()
    body = world.find("budget")
    assert body["results"] == [] and body["not_searchable_yet"] == 1
    world.run()
    assert world.found("budget") == ["p1"]


def test_what_is_said_later_is_waiting_until_the_next_pass(world):
    world.private()
    world.run()
    world.tick()
    now = datetime.now(timezone.utc) + timedelta(seconds=5)
    world.exchange("p1", "holiday", 2)
    world.conversations.put({**world.conversations.items[("p1", "p1")], "last_updated": now.isoformat()})
    body = world.find("holiday")
    assert body["results"] == [] and body["not_searchable_yet"] == 1
    world.state.note_chat_to_check("p1")
    world.run()
    assert world.found("holiday") == ["p1"]


def test_a_deleted_chat_goes_out_of_the_index_with_its_notes(world):
    world.private()
    world.run()
    world.state.note_used_groups("p1", ["team"])
    world.conversations.delete("p1", "p1")
    assert world.found("budget") == []
    usage = sys.modules["functions_workspace_conversation_usage"]
    usage.mark_conversation_usage_state("p1", "deleted")
    world.run()
    assert world.index.entries == {} and world.index.removed
    assert not [item for _key, item in world.own_conversation_search.items if "p1" in item]


def test_a_private_chat_that_is_shared_is_held_under_the_shared_one_only(world):
    world.private()
    world.run()
    world.conversations.put({**world.conversations.items[("p1", "p1")], "collaboration_conversation_id": "s1"})
    world.shared(words="budget")
    world.state.note_chat_to_check("p1")
    world.state.note_chat_to_check("s1", create=True)
    world.run()
    assert world.index.chats() == {"s1"} and world.found("budget") == ["s1"]


def test_a_chat_that_nobody_is_in_any_more_goes_out(world):
    world.shared()
    world.run()
    for person in ("ana", "ben"):
        world.join("s1", person, "left")
    world.run()
    assert world.index.chats() == set()


def test_a_chat_that_fails_is_tried_again_and_holds_nothing_back(world, monkeypatch):
    world.private("p1")
    world.private("p2")
    honest = world.pieces.index_chat

    def index_chat(chat, *args):
        if chat.id == "p1":
            raise OSError("no connection")
        return honest(chat, *args)

    monkeypatch.setattr(world.pieces, "index_chat", index_chat)
    world.run()
    assert world.index.chats() == {"p2"}
    monkeypatch.setattr(world.pieces, "index_chat", honest)
    world.run()
    assert world.index.chats() == {"p1", "p2"}


def test_a_run_that_stops_halfway_leaves_nothing_unknown_in_the_index(world):
    world.private()
    world.run()
    world.messages.put({**world.messages.items[("p1", "p1-a1")], "content": "changed"})
    save = world.index.save
    world.index.save = lambda entries: (save(entries), (_ for _ in ()).throw(OSError("stopped")))
    world.state.note_chat_to_check("p1")
    world.run()
    world.index.save = save
    note = world.state.read_chat_state("p1")
    assert note["finished"] is False and set(world.index.entries) <= set(note["entries"])
    world.run()
    assert world.found("changed") == ["p1"]


def test_a_deleted_index_is_filled_again(world):
    world.private()
    world.run()
    world.index.entries, world.index.marker = {}, "g2"
    assert world.find("budget")["not_searchable_yet"] == 1
    world.run()
    assert world.found("budget") == ["p1"]


def test_the_pass_does_nothing_while_the_search_is_off(world):
    world.private()
    world.settings["enable_own_conversation_search"] = False
    assert world.run() is False and world.index.entries == {}


# --- the index --------------------------------------------------------------

def test_the_index_is_asked_for_the_named_chats_only_and_nothing_in_a_name_changes_that(world, monkeypatch):
    asked = []
    monkeypatch.setattr(world.azure_index, "_find", lambda self, query, **values: asked.append(values) or [])
    index = object.__new__(world.azure_index)
    index.find(["b", "a' or true"], "x", limit=3)
    assert asked == [{"limit": 3, "conditions": ("search.in(conversation_id, 'a\'\' or true|b', '|')",)}]
    with pytest.raises(ValueError):
        index.find([], "x", limit=3)


def test_an_entry_says_which_chat_it_is_from_and_not_who_is_in_it(world):
    world.shared()
    world.run()
    (entry,) = world.index.entries.values()
    assert set(object.__new__(world.azure_index).document(entry)) == {"id", "conversation_id", "content", "content_version"}


def test_every_deployer_has_the_same_definition_and_it_names_no_person():
    name = "ai_search-index-own-conversations.json"
    paths = [
        ROOT / "application/single_app/static/json" / name, ROOT / "artifacts/ai_search_index" / name,
        ROOT / "deployers/azurecli" / name, ROOT / "deployers/terraform/artifacts" / name,
    ]
    definitions = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    assert all(definition == definitions[0] for definition in definitions)
    fields = {field["name"]: field for field in definitions[0]["fields"]}
    assert definitions[0]["name"] == "simplechat-own-conversations-index"
    assert fields["conversation_id"]["filterable"] is True and fields["content"]["retrievable"] is False
    assert not {name for name in fields if "user" in name or "author" in name or "title" in name}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
