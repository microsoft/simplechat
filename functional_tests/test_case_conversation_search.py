#!/usr/bin/env python3
# test_case_conversation_search.py
"""
Functional test for searching the conversations of a legal workspace.
Version: 1.0.504
Implemented in: 1.0.492

This test ensures that a search returns only what the same person would see by opening the conversation at
that moment, whatever the index holds; that losing a role, turning a setting off, a new mask, a withdrawn
answer or a closed turn counts in the very next search; that a standard workspace is never searched; that
every search is recorded or refused; and that the index is given only text a reader sees, with what is no
longer open taken out again. The index is a stand-in, and no Azure service is used.
"""

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_conversation_search_text as texts  # noqa: E402
from functions_case_record_policy import parse_time  # noqa: E402
from test_case_reading import (  # noqa: E402,F401
    CASE_ONLY, CITED, GROUP, accept_current, case, read, shared, told, turn, world,
)
from test_case_sources import PERSONAL, answered, selected  # noqa: E402
from test_support.case_record_harness import LEGAL_GROUP  # noqa: E402

MODULES = ("functions_case_search_entries", "functions_case_conversation_search")


class Index:
    """Finds every entry that has one of the words. It keeps what it was given until told otherwise."""

    def __init__(self):
        self.entries, self.asked, self.removed, self.error = {}, [], [], None
        self.marker = "g1"

    def generation(self):
        return self.marker

    def find(self, group_ids, query, *, limit, filters):
        self.asked.append((group_ids, query, limit, filters))
        if self.error:
            raise self.error
        words = query.lower().split()
        return [
            {"id": entry.id, "group_id": entry.group_id, "conversation_id": entry.conversation_id,
             "content_version": entry.content_version}
            for entry in self.entries.values()
            if any(word in entry.content.lower() for word in words)
        ][:limit]

    def save(self, entries):
        if self.error:
            raise self.error
        self.entries.update({entry.id: entry for entry in entries})

    def remove(self, entry_ids):
        if self.error:
            raise self.error
        self.removed.extend(entry_ids)
        for entry_id in entry_ids:
            self.entries.pop(entry_id, None)

    def text(self):
        return repr([(entry.content, entry.text) for entry in self.entries.values()])


@pytest.fixture
def searching(case, monkeypatch):  # noqa: F811
    case.settings["enable_case_conversation_search"] = True
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    case.entries, case.search = (importlib.import_module(name) for name in MODULES)
    case.index = Index()
    yield case
    for name in MODULES:
        sys.modules.pop(name, None)


def index_all(world, group_id="case"):  # noqa: F811
    group = importlib.import_module("functions_group").find_group_by_id(group_id)
    for conversation_id, header in world.entries.conversations_to_index(group, world.settings, world.index.marker):
        usage = world.workspace_conversation_usage.items[(f"group:{group_id}", f"group:{group_id}|{conversation_id}")]
        world.entries.index_case_conversation(group, usage, header, world.index, world.index.marker)


@pytest.fixture
def indexed(searching):
    read(searching)
    index_all(searching)
    searching.activity_logs.items.clear()
    return searching


def find(world, query="text", user="adam", groups=("case",), **values):  # noqa: F811
    return world.search.search_case_conversations(
        user, groups, query, index=world.index, origin={"source": "chat", "conversation_id": "asker"}, **values,
    )


def turns_found(world, *args, **values):  # noqa: F811
    return [result["message_id"] for result in find(world, *args, **values)["results"]]


def searches(world):  # noqa: F811
    return [
        entry["conversation_access"] for entry in world.activity_logs.items.values()
        if entry["activity_type"] == "case_conversations_searched"
    ]


# --- what is found ----------------------------------------------------------

def test_a_search_returns_the_turn_as_the_viewer_shows_it(indexed):
    body = find(indexed, "a2")
    assert body["refused"] == [] and body["incomplete"] is False
    assert body["coverage"] == [{"group_id": "case", "group_name": "Case 12", "conversations": 1, "not_searchable_yet": 0}]
    assert body["results"] == [{
        "group_id": "case", "group_name": "Case 12", "conversation_id": "c1", "message_id": "q2", "title": "Invoices",
        "text": "text of q2\n\ntext of a2", "asked_at": "2026-12-21T11:00:00+00:00", "author_id": "dana",
        "author_name": "Dana",
    }]


def test_the_index_is_told_which_groups_and_asked_for_more_than_is_wanted(indexed):
    find(indexed, limit=2)
    groups, _query, limit, _filters = indexed.index.asked[0]
    assert groups == ["case"] and limit > 2
    assert len(find(indexed, limit=1)["results"]) == 1


def test_a_search_can_be_narrowed(indexed):
    filters = indexed.search.CaseSearchFilters
    assert turns_found(indexed, filters=filters(after=parse_time("2026-12-21T10:30:00+00:00"))) == ["q2"]
    assert turns_found(indexed, filters=filters(before=parse_time("2026-12-21T11:00:00+00:00"))) == ["q1"]
    assert turns_found(indexed, filters=filters(author_ids=frozenset({"ben"}))) == []
    assert turns_found(indexed, filters=filters(conversation_ids=frozenset({"c1"}))) == ["q1", "q2"]


# --- who may search ---------------------------------------------------------

def reasons(world, **values):  # noqa: F811
    body = find(world, **values)
    assert body["results"] == [] and world.index.asked == [] and searches(world) == []
    return [entry["reason"] for entry in body["refused"]]


@pytest.mark.parametrize("person, reason", [
    ("dora", "not_owner_or_admin"), ("dana", "not_owner_or_admin"), ("stranger", "not_available"), ("", "not_available"),
])
def test_only_the_owner_and_admins_can_search(indexed, person, reason):
    if person:
        accept_current(indexed, person)
    assert reasons(indexed, user=person) == [reason]


def test_someone_who_loses_the_role_finds_nothing_from_then_on(indexed):
    assert turns_found(indexed) == ["q1", "q2"]
    indexed.index.asked.clear()
    indexed.activity_logs.items.clear()
    indexed.groups.put({**GROUP, "roles": {**GROUP["roles"], "adam": "User"}})
    assert reasons(indexed) == ["not_owner_or_admin"]


def test_the_person_searching_has_to_accept_the_agreement(indexed):
    indexed.groups.put({**GROUP, "roles": {**GROUP["roles"], "nora": "Admin"}})
    assert reasons(indexed, user="nora") == ["agreement_needed"]


@pytest.mark.parametrize("change", [
    {"enable_case_conversation_search": False}, {"enable_case_conversation_search": "true"},
    {"enable_legal_case_conversation_reading": False}, {"enable_legal_case_records": False},
])
def test_turning_a_setting_off_stops_searching_at_once(indexed, change):
    indexed.settings.update(change)
    assert reasons(indexed) == ["search_off"]


def test_a_standard_workspace_is_never_searched(indexed):
    indexed.groups.put({"id": "team", "name": "Team", "status": "active", "roles": {"adam": "Owner"}})
    assert reasons(indexed, groups=["team"]) == ["standard_workspace"]
    # Nor is one that only used to be legal, although the index still holds its entries.
    indexed.groups.put({key: value for key, value in GROUP.items() if key != "workspace_type"})
    assert reasons(indexed) == ["standard_workspace"]


def test_a_workspace_that_is_missing_and_one_the_person_is_not_in_look_the_same(indexed):
    indexed.groups.put({**LEGAL_GROUP, "id": "other", "status": "active", "roles": {"zoe": "Owner"}})
    assert reasons(indexed, groups=["other", "missing"]) == ["not_available", "not_available"]


def test_an_inactive_case_is_not_searched(indexed):
    indexed.groups.put({**GROUP, "status": "inactive"})
    assert reasons(indexed) == ["not_available"]


def test_an_allowed_case_is_searched_beside_a_refused_one(indexed):
    body = find(indexed, groups=["case", "team"])
    assert [entry["message_id"] for entry in body["results"]] == ["q1", "q2"]
    assert body["refused"] == [{"group_id": "team", "reason": "not_available"}]
    assert indexed.index.asked[0][0] == ["case"]


def test_an_index_that_returns_another_groups_entry_is_not_believed(indexed):
    indexed.groups.put({**GROUP, "id": "case2", "name": "Case 13", "roles": {"adam": "User", "olga": "Owner"}})
    indexed.use(group_id="case2", user_id="dana")
    honest = indexed.index.find
    indexed.index.find = lambda *args, **values: [{**row, "group_id": "case2"} for row in honest(*args, **values)]
    assert turns_found(indexed) == []


# --- checked when searching -------------------------------------------------

def test_a_mask_counts_in_the_next_search_although_the_index_is_behind(indexed):
    indexed.tick()
    indexed.say("q1", "user", "2026-12-21T10:00:00", metadata={**CASE_ONLY, "masked": True})
    assert "text of q1" in indexed.index.text()
    body = find(indexed, "q1")
    assert body["results"] == []
    # Nothing in the answer tells the person that the words are in masked text.
    assert body["incomplete"] is False and body["coverage"][0]["not_searchable_yet"] == 0
    assert searches(indexed)[-1]["result_count"] == 0
    index_all(indexed)
    assert "text of q1" not in indexed.index.text()
    assert turns_found(indexed, "a1") == ["q1"]


def test_a_withdrawn_answer_counts_in_the_next_search(indexed):
    indexed.tick()
    indexed.say("a2", "assistant", "2026-12-21T11:01:00", hybrid_citations=CITED,
                metadata={"content_moderation": {"removed": True}})
    assert turns_found(indexed, "a2") == []
    index_all(indexed)
    assert "text of a2" not in indexed.index.text()


def test_a_turn_that_closes_afterwards_is_not_found(indexed):
    indexed.tick()
    indexed.say("q2", "user", "2026-12-21T11:00:00", **selected(("group", "case"), PERSONAL))
    shown = [entry.get("id") or entry["closed_turns"] for entry in read(indexed)["messages"]]
    assert shown == ["q1", "a1", 1]
    # The open turn is still found at once. The title may say what the closed one was about, so it is gone.
    assert [(entry["message_id"], entry["title"]) for entry in find(indexed)["results"]] == [("q1", "")]
    index_all(indexed)
    assert [entry.turn_message_id for entry in indexed.index.entries.values()] == ["q1"]


def test_an_old_or_made_up_entry_is_dropped(indexed):
    honest = indexed.index.find
    indexed.index.find = lambda *args, **values: [
        {**row, "content_version": "old"} for row in honest(*args, **values)
    ] + [{"id": "made-up", "group_id": "case", "conversation_id": "c1", "content_version": "x"},
         {"id": "made-up", "group_id": "case", "conversation_id": "c9", "content_version": "x"}, {}]
    body = find(indexed)
    assert body["results"] == [] and body["incomplete"] is False


def test_a_conversation_that_cannot_be_checked_is_left_out_and_the_search_says_so(indexed):
    indexed.workspace_agreements.error = RuntimeError("AccountKey=secret")
    body = find(indexed)
    assert body["results"] == [] and body["incomplete"] is True
    assert "secret" not in repr(body) and "secret" not in repr(indexed.logs)


def test_a_title_is_never_given_to_the_index(indexed):
    assert turns_found(indexed, "text") == ["q1", "q2"]
    assert "Invoices" not in repr(indexed.index.entries) and turns_found(indexed, "invoices") == []


def test_closed_turns_are_never_given_to_the_index(searching):
    turn(searching, 3, question=selected(("group", "case"), PERSONAL))
    read(searching)
    index_all(searching)
    assert "q3" not in searching.index.text()
    assert turns_found(searching) == ["q1", "q2"]
    # Agreed to before it was asked, so it opens to the reader and to a search alike.
    answered(searching, PERSONAL, at="2026-12-21T11:30:00+00:00")
    searching.use(user_id="dana", at="2099-01-01T00:00:00+00:00")
    index_all(searching)
    assert turns_found(searching) == ["q1", "q2", "q3"]


def test_everything_found_is_something_the_same_person_can_open(shared, monkeypatch):  # noqa: F811
    shared.settings["enable_case_conversation_search"] = True
    for name in MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    shared.entries, shared.search = (importlib.import_module(name) for name in MODULES)
    shared.index = Index()
    opened = {entry["id"] for entry in read(shared, "s1")["messages"] if "id" in entry}
    index_all(shared)
    assert set(turns_found(shared)) <= opened
    told(shared, "ben")
    opened = {entry["id"] for entry in read(shared, "s1")["messages"] if "id" in entry}
    shared.use("s1", at="2099-01-01T00:00:00+00:00", conversation_kind="collaboration")
    index_all(shared)
    found = set(turns_found(shared))
    assert found and found <= opened


# --- the record of a search -------------------------------------------------

def test_every_search_is_recorded_with_the_words_and_what_was_found(indexed):
    find(indexed, "a2", user_email="adam@example.test")
    (record,) = [entry for entry in indexed.activity_logs.items.values()]
    details = record["conversation_access"]
    assert (record["user_id"], record["workspace_context"]["group_id"]) == ("adam", "case")
    assert (details["query"], details["source"], details["asked_in_conversation_id"]) == ("a2", "chat", "asker")
    assert (details["result_count"], details["conversation_ids"]) == (1, ["c1"])
    assert "text of" not in repr(record)
    display = importlib.import_module("functions_control_center_activity_display").describe_activity(record)
    facts = {fact["label"]: fact["value"] for fact in display["facts"]}
    assert display["label"] == "Case conversations searched"
    assert (facts["Searched by"], facts["Searched for"], facts["Conversation IDs"]) == ("adam@example.test", "a2", "c1")


def test_a_search_that_finds_nothing_is_recorded_too(indexed):
    assert turns_found(indexed, "zebra") == []
    assert [entry["query"] for entry in searches(indexed)] == ["zebra"]


def test_a_search_that_cannot_be_recorded_returns_nothing(indexed):
    indexed.activity_logs.error = RuntimeError("AccountKey=secret")
    with pytest.raises(indexed.search.CaseSearchUnavailableError) as refused:
        find(indexed)
    assert refused.value.status_code == 503 and "secret" not in str(refused.value)


def test_a_failed_index_is_an_error_and_not_an_empty_answer(indexed):
    indexed.index.error = RuntimeError("AccountKey=secret")
    with pytest.raises(indexed.search.CaseSearchUnavailableError):
        find(indexed)


def test_a_scheduled_run_searches_as_a_person_and_is_recorded_with_its_run(indexed):
    """Nothing here has a Flask request or session."""
    body = indexed.search.search_case_conversations(
        "olga", ["case"], "a1", index=indexed.index, origin={"source": "workflow", "run_id": "run-7"},
    )
    assert [result["message_id"] for result in body["results"]] == ["q1"]
    assert [(entry["source"], entry["run_id"]) for entry in searches(indexed)] == [("workflow", "run-7")]


@pytest.mark.parametrize("values", [
    {"query": "  "}, {"query": "x" * 1001}, {"groups": []}, {"groups": [""]}, {"groups": [str(n) for n in range(21)]},
])
def test_a_search_needs_words_and_workspaces(indexed, values):
    with pytest.raises(ValueError):
        find(indexed, **values)
    assert indexed.index.asked == []


def test_a_search_has_to_say_where_it_comes_from(indexed):
    with pytest.raises(ValueError):
        indexed.search.search_case_conversations("adam", ["case"], "a1", index=indexed.index, origin={})


# --- keeping the index in step ----------------------------------------------

def test_nothing_is_given_to_the_index_while_search_is_off(searching):
    searching.settings["enable_case_conversation_search"] = False
    read(searching)
    index_all(searching)
    assert searching.index.entries == {}


def test_only_what_changed_is_sent_again(indexed):
    assert indexed.entries.conversations_to_index(GROUP, indexed.settings, "g1") == []
    before = dict(indexed.index.entries)
    indexed.tick()
    indexed.say("a2", "assistant", "2026-12-21T11:01:00", hybrid_citations=CITED, content="changed words")
    read(indexed)
    sent = []
    save = indexed.index.save
    indexed.index.save = lambda entries: (sent.extend(entries), save(entries))
    index_all(indexed)
    assert [entry.turn_message_id for entry in sent] == ["q2"] and set(indexed.index.entries) == set(before)
    assert turns_found(indexed, "changed") == ["q2"]


def test_a_failed_write_stays_visible_and_is_made_good(searching):
    read(searching)
    searching.index.error = RuntimeError("down")
    with pytest.raises(RuntimeError):
        index_all(searching)
    assert searching.entries.count_waiting("case", "g1") == (1, 1)
    searching.index.error = None
    assert find(searching)["coverage"] == [{"group_id": "case", "group_name": "Case 12", "conversations": 1, "not_searchable_yet": 1}]
    index_all(searching)
    assert searching.entries.count_waiting("case", "g1") == (1, 0)
    assert turns_found(searching) == ["q1", "q2"]


def test_an_entry_that_arrived_before_a_failure_can_still_be_taken_out(searching):
    """The index took the entries, and then the note about them could not be finished."""
    read(searching)
    notes = searching.entries
    finish = notes.save_index_state

    def failing(state):
        if state["finished"]:
            raise RuntimeError("down")
        return finish(state)

    notes.save_index_state = failing
    with pytest.raises(RuntimeError):
        index_all(searching)
    notes.save_index_state = finish
    assert len(searching.index.entries) == 2
    searching.tick()
    searching.say("q2", "user", "2026-12-21T11:00:00", **selected(("group", "case"), PERSONAL))
    read(searching)
    index_all(searching)
    assert [entry.turn_message_id for entry in searching.index.entries.values()] == ["q1"]


def test_a_note_about_another_index_does_not_count(indexed):
    """An index that was deleted, or a case record restored beside a new one."""
    for marker in ("g2", None):
        indexed.index.marker = marker
        assert find(indexed)["coverage"][0]["not_searchable_yet"] == 1
    indexed.index.marker = "g2"
    indexed.index.entries.clear()
    index_all(indexed)
    assert turns_found(indexed) == ["q1", "q2"]
    assert find(indexed)["coverage"][0]["not_searchable_yet"] == 0


def test_what_is_said_while_the_index_is_written_is_still_waiting(indexed):
    indexed.use(user_id="dana", at="2099-01-01T00:00:00+00:00")
    assert indexed.entries.count_waiting("case", "g1") == (1, 1)


# --- the text of an entry ---------------------------------------------------

def test_a_mask_is_marked_for_the_reader_and_left_out_of_what_is_searched(searching):
    searching.say("q1", "user", "2026-12-21T10:00:00", content="Call Smith today",
                  metadata={**CASE_ONLY, "masked_ranges": [{"start": 5, "end": 10}]})
    read(searching)
    index_all(searching)
    assert "Smith" not in searching.index.text()
    entry = next(entry for entry in searching.index.entries.values() if entry.turn_message_id == "q1")
    assert entry.content.startswith("Call today") and "\u27e6masked\u27e7" in entry.text


def test_an_attached_file_is_found_by_its_name_only(searching):
    searching.say("f1", "file", "2026-12-21T10:30:00", filename="ledger-2026.xlsx", file_content="CELLS 12345")
    shown = read(searching)["messages"]
    assert [entry["id"] for entry in shown] == ["q1", "a1", "f1", "q2", "a2"]
    assert (shown[2]["file_name"], shown[2]["content_shown"]) == ("ledger-2026.xlsx", False)
    index_all(searching)
    assert turns_found(searching, "ledger-2026.xlsx") == ["f1"]
    assert "12345" not in searching.index.text() and turns_found(searching, "cells") == []


def test_a_long_turn_is_split_without_losing_or_repeating_words(searching):
    words = " ".join(f"word{number}" for number in range(3000))
    pieces = texts._pieces(words)
    assert len(pieces) > 1 and "".join(pieces) == words
    assert all(len(piece) <= texts.ENTRY_LENGTH for piece in pieces)
    assert all(piece.endswith(" ") for piece in pieces[:-1])
    marker = "\u27e6masked\u27e7"
    unbroken = "x" * (texts.ENTRY_LENGTH - 3) + marker + "y" * 50
    assert any(marker in piece for piece in texts._pieces(unbroken))


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
