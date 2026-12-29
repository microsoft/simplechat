#!/usr/bin/env python3
# test_memory_offer_saved_cases.py
"""
Functional test for memory changes a test run saved without being asked.
Version: 1.0.421
Implemented in: 1.0.421

This test ensures that the memory changes a 30-case test run saved on 1.0.419 are offers now. The
eleven saved changes (six nobody asked for, two the person asked for, three that were only offered)
go through the application's own after-answer step and decision code: the step writes nothing for
any of them, the two the person asked for still take effect with one press each, and for the answers
whose follow-ups called them cut off the step is told that it reads an excerpt, and of how much. The saved results stand in for the model's
reply, so no model is called. Ids, names and text in the fixture are replaced.
"""

import json
import os
import sys
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_turn_follow_through import ALL_ON, _CountingStore, _FakeStore, ft  # noqa: E402

FIXTURE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "memory_offer_saved_cases.json")
with open(FIXTURE, encoding="utf-8") as handle:
    SAVED = json.load(handle)
CHANGES = {change["case"]: change for change in SAVED["memory_changes"]}


def _memory_before(change):
    """What the store held when the change was made: the memory a removal named, or nothing."""
    if change["action"] == "add":
        return []
    return [{
        "id": "memory-1", "scope_type": "user", "scope_id": "u1",
        "value": change["previous_value"], "memory_type": change["memory_type"],
    }]


def _offered(change, store):
    """The after-answer step for one saved change, whose reply is the one that was saved."""
    reply = json.dumps({"follow_ups": [], "memory_changes": [{
        "action": change["action"], "memory_type": change["memory_type"], "value": change["value"],
        "memory_id": "" if change["action"] == "add" else "memory-1", "requested": change["requested"],
    }]})

    def saved_reply(**_kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply))], usage=None)

    metadata, _usage = ft.run_turn_follow_through(
        saved_reply, "model", options=ALL_ON, user_message=change["message"], answer="The answer.",
        conversation_id="c1", scope_type="user", scope_id="u1", store=store,
    )
    assert len(metadata["memory"]) == 1
    return metadata["memory"][0]


def test_the_fixture_holds_what_the_run_saved():
    assert_app_version_at_least("1.0.421")
    saved = [change for change in CHANGES.values() if change["status"] == "saved"]
    assert len(CHANGES) == 11 and len(saved) == 8
    assert sum(1 for change in saved if not change["asked"]) == 6


@pytest.mark.parametrize("case", CHANGES)
def test_every_saved_change_is_an_offer_now(case):
    change = CHANGES[case]
    store = _CountingStore(_memory_before(change))
    before = json.dumps(store.items)
    entry = _offered(change, store)
    assert entry["status"] == ft.STATUS_SUGGESTED
    assert (entry["action"], entry["memory_type"], entry["value"]) == (
        change["action"], change["memory_type"], change["value"],
    )
    assert store.write_attempts == [] and json.dumps(store.items) == before


def test_what_the_person_asked_for_takes_one_press_each():
    store = _FakeStore()
    add = ft.apply_memory_decision(_offered(CHANGES["asked-add"], store), "save", store=store, conversation_id="c1")
    assert add["status"] == ft.STATUS_SAVED
    assert [item["value"] for item in store.items.values()] == [CHANGES["asked-add"]["value"]]

    remove = CHANGES["asked-remove"]
    store = _FakeStore(_memory_before(remove))
    offer = _offered(remove, store)
    assert offer["previous_value"] == remove["previous_value"] and len(store.items) == 1
    removed = ft.apply_memory_decision(offer, "save", store=store, conversation_id="c1")
    assert removed["status"] == ft.STATUS_SAVED and store.items == {}


@pytest.mark.parametrize("answer", SAVED["answers_called_cut_off"], ids=lambda answer: answer["case"])
def test_an_answer_called_cut_off_is_marked_as_an_excerpt(answer):
    payload = ft.build_follow_through_input(
        user_message="x", answer="a" * answer["reply_chars"], saved_memories=[], options=ALL_ON,
    )
    assert payload["answer"]["text_is_excerpt"] is True
    assert payload["answer"]["total_chars"] == answer["reply_chars"]
    assert len(payload["answer"]["text"]) == ft.MAX_ANSWER_CHARS == 8000


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
