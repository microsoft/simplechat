#!/usr/bin/env python3
# test_turn_follow_through.py
"""
Functional test for suggested follow-up questions and memory suggestions.
Version: 1.0.425
Implemented in: 1.0.344 (every memory change is an offer from 1.0.425)

This test ensures that one model pass after each answer (functions_turn_follow_through) returns
follow-up questions and memory changes, that every reply is checked against a closed set of typed
findings and sent back once with them, that every memory change is an offer and the pass never
writes to the memory store, that the input says what the model is shown (an excerpt, the answer's
files, the cards with their own buttons), that Save, Edit & Save, Not now and Undo work for additions,
updates and removals, that nothing runs in a conversation other people can read or when the
administrator or the person turned it off, and that normal chat, orchestration and the decision
route are wired to it in place of the old phrase-list autosave.
"""

import copy
import json
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_ROOT = os.path.join(REPO_ROOT, "application", "single_app")
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

import functions_turn_follow_through as ft  # noqa: E402


def _read(name):
    with open(os.path.join(APP_ROOT, name), encoding="utf-8") as handle:
        return handle.read()


def _response(content):
    message = types.SimpleNamespace(content=content)
    usage = types.SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)], usage=usage)


class _RecordingCompletion:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        reply = self.replies.pop(0)
        return _response(reply if isinstance(reply, str) else json.dumps(reply))


class _FakeStore:
    """The parts of FactMemoryStore the pass uses, kept in memory."""

    def __init__(self, items=()):
        self.items = {item["id"]: dict(item) for item in items}
        self.counter = 0

    def list_facts(self, scope_type, scope_id, **_kwargs):
        return [dict(item) for item in self.items.values() if item["scope_id"] == scope_id]

    def get_fact_item(self, scope_id, fact_id):
        item = self.items.get(fact_id)
        return dict(item) if item and item["scope_id"] == scope_id else None

    def set_fact(self, scope_type, scope_id, value, conversation_id=None, agent_id=None, memory_type="fact"):
        self.counter += 1
        item = {
            "id": f"m{self.counter}", "scope_type": scope_type, "scope_id": scope_id,
            "value": value, "memory_type": memory_type,
        }
        self.items[item["id"]] = item
        return dict(item)

    def update_fact(self, scope_id, fact_id, value=None, memory_type=None):
        item = self.items[fact_id]
        if value is not None:
            item["value"] = value
        if memory_type is not None:
            item["memory_type"] = memory_type
        return dict(item)

    def delete_fact(self, scope_id, fact_id):
        return self.items.pop(fact_id, None) is not None


def _counted_write(name):
    """The fake store's write of that name, counted before it runs."""
    def attempt(self, *args, **kwargs):
        self.write_attempts.append(name)
        return getattr(_FakeStore, name)(self, *args, **kwargs)
    return attempt


class _CountingStore(_FakeStore):
    """A store that counts every write attempt, so one whose error is caught still counts."""

    def __init__(self, items=()):
        super().__init__(items)
        self.write_attempts = []

    set_fact = _counted_write("set_fact")
    update_fact = _counted_write("update_fact")
    delete_fact = _counted_write("delete_fact")


ALL_ON = ft.FollowThroughOptions(follow_ups=True, memory_suggestions=True)
SAVED = [{"id": "old1", "scope_type": "user", "scope_id": "u1", "value": "Prefers tables", "memory_type": "instruction"}]


def test_version():
    assert_app_version_at_least("1.0.425")


def test_options_follow_admin_person_and_conversation():
    on = {"enable_fact_memory_plugin": True, "enable_suggested_follow_ups": True, "enable_memory_suggestions": True}
    options = ft.resolve_follow_through_options(on, {}, private_conversation=True, memory_scope_available=True)
    assert options.as_dict() == {"follow_ups": True, "memory_suggestions": True, "saved_memories": True}

    shared = ft.resolve_follow_through_options(on, {}, private_conversation=False, memory_scope_available=True)
    assert not shared.any, "nothing runs in a conversation other people can read"

    no_memory = ft.resolve_follow_through_options(
        {**on, "enable_fact_memory_plugin": False}, {}, private_conversation=True, memory_scope_available=True,
    )
    assert no_memory.as_dict() == {"follow_ups": True, "memory_suggestions": False, "saved_memories": False}

    missing = ft.resolve_follow_through_options({}, {}, private_conversation=True, memory_scope_available=True)
    assert not missing.any, "a missing admin switch reads as off"

    person_off = ft.resolve_follow_through_options(
        on, {"suggestedFollowUpsEnabled": False, "memorySuggestionsEnabled": False},
        private_conversation=True, memory_scope_available=True,
    )
    assert not person_off.any, "with both off the pass is not made at all"

    admin_off = ft.resolve_follow_through_options(
        {**on, "enable_suggested_follow_ups": False, "enable_memory_suggestions": False}, {},
        private_conversation=True, memory_scope_available=True,
    )
    assert not admin_off.any

    agent_turn = ft.resolve_follow_through_options(on, {}, private_conversation=True, memory_scope_available=False)
    assert agent_turn.as_dict() == {"follow_ups": True, "memory_suggestions": False, "saved_memories": False}


ON = {"enable_fact_memory_plugin": True, "enable_suggested_follow_ups": True, "enable_memory_suggestions": True}


@pytest.mark.parametrize("admin,person", [
    ({"enable_memory_suggestions": False}, {}),
    ({}, {"memorySuggestionsEnabled": False}),
    ({"enable_memory_suggestions": False}, {"memorySuggestionsEnabled": False}),
])
def test_follow_ups_still_draw_on_saved_memories_when_suggestions_are_off(admin, person):
    options = ft.resolve_follow_through_options(
        {**ON, **admin}, person, private_conversation=True, memory_scope_available=True,
    )
    assert options.as_dict() == {"follow_ups": True, "memory_suggestions": False, "saved_memories": True}
    store = _CountingStore(SAVED)
    change = {"action": "remove", "memory_type": "instruction", "value": "", "memory_id": "old1"}
    reply = {"follow_ups": [{"text": "Show it as a table?", "basis": "memory"}], "memory_changes": [change]}
    completion = _RecordingCompletion([reply, reply])
    metadata, _usage = ft.run_turn_follow_through(
        completion, "gpt", options=options, user_message="x", answer="y", conversation_id="c1",
        scope_type="user", scope_id="u1", store=store,
    )
    told = json.loads(completion.calls[0]["messages"][1]["content"])
    assert [memory["value"] for memory in told["saved_memories"]] == ["Prefers tables"]
    assert told["allowed"] == {"follow_ups": True, "memory_changes": False}
    assert [item["basis"] for item in metadata["follow_ups"]] == ["memory"]
    assert metadata["memory"] == [] and store.write_attempts == []


@pytest.mark.parametrize("stored,on", [(True, True), (False, False), (None, True), (0, True)])
def test_the_offer_and_the_save_read_the_persons_switch_the_same_way(monkeypatch, stored, on):
    """Only a stored false is off, as the settings page reads it."""
    person = {"memorySuggestionsEnabled": stored, "suggestedFollowUpsEnabled": stored}
    options = ft.resolve_follow_through_options(ON, person, private_conversation=True, memory_scope_available=True)
    assert (options.follow_ups, options.memory_suggestions) == (on, on)
    assert ft.memory_suggestions_on(ON, person) is on
    assert ft.memory_suggestions_on({**ON, "enable_memory_suggestions": False}, person) is False
    source = _read("functions_turn_follow_through.py")
    assert source.count("'memorySuggestionsEnabled'") == 1 and source.count("memory_suggestions_on(") == 3


def test_validation_returns_typed_findings_and_keeps_valid_items():
    reply = {
        "follow_ups": [
            {"text": "Who owns the Northwind renewal?", "basis": "answer"},
            {"text": "", "basis": "answer"},
            {"text": "x" * (ft.MAX_FOLLOW_UP_CHARS + 1), "basis": "answer"},
            {"text": "What changed since last week?", "basis": "memory"},
            {"text": "One more", "basis": "answer"},
        ],
        "memory_changes": [
            {"action": "add", "memory_type": "fact", "value": "Presents at the Thursday ops review",
             "memory_id": ""},
            {"action": "update", "memory_type": "instruction", "value": "Lead with risks", "memory_id": "missing"},
            {"action": "remove", "memory_type": "instruction", "value": "", "memory_id": ""},
            {"action": "add", "memory_type": "fact", "value": "Extra", "memory_id": ""},
        ],
    }
    follow_ups, changes, findings = ft.validate_follow_through_reply(
        reply, options=ALL_ON, saved_memory_ids={"old1"},
    )
    codes = [finding["code"] for finding in findings]
    assert [item["text"] for item in follow_ups] == [
        "Who owns the Northwind renewal?", "What changed since last week?",
    ]
    assert codes.count(ft.FINDING_TOO_MANY_FOLLOW_UPS) == 1
    assert ft.FINDING_FOLLOW_UP_EMPTY in codes and ft.FINDING_FOLLOW_UP_TOO_LONG in codes
    assert ft.FINDING_TOO_MANY_MEMORY_CHANGES in codes
    assert ft.FINDING_MEMORY_TARGET_UNKNOWN in codes and ft.FINDING_MEMORY_TARGET_REQUIRED in codes
    assert changes == [{
        "action": "add", "memory_type": "fact", "value": "Presents at the Thursday ops review",
        "memory_id": "",
    }]

    _f, kept, findings = ft.validate_follow_through_reply(
        reply, options=ft.FollowThroughOptions(), saved_memory_ids={"old1"},
    )
    assert [finding["code"] for finding in findings] == [
        ft.FINDING_FOLLOW_UPS_NOT_ALLOWED, ft.FINDING_MEMORY_CHANGES_NOT_ALLOWED,
    ]
    assert kept == []

    _f, _c, findings = ft.validate_follow_through_reply("not json", options=ALL_ON, saved_memory_ids=set())
    assert findings == [{"code": ft.FINDING_REPLY_NOT_JSON, "at": ""}]


def test_findings_go_back_to_the_model_once():
    first = {"follow_ups": [{"text": "", "basis": "answer"}], "memory_changes": []}
    second = {"follow_ups": [{"text": "Why is the Tailspin quote higher?", "basis": "answer"}], "memory_changes": []}
    completion = _RecordingCompletion([first, second])
    result = ft.generate_follow_through(
        completion, "gpt", user_message="Status on renewals?", answer="Three are at risk.",
        saved_memories=SAVED, options=ALL_ON,
    )
    assert len(completion.calls) == 2
    correction = completion.calls[1]["messages"][-1]["content"]
    assert ft.FINDING_FOLLOW_UP_EMPTY in correction and "follow_ups[0]" in correction
    assert completion.calls[0]["response_format"]["json_schema"]["strict"] is True
    assert result["follow_ups"] == [{"text": "Why is the Tailspin quote higher?", "basis": "answer"}]
    assert result["findings"] == []
    assert result["usage"]["total_tokens"] == 30

    # A reply still wrong after the correction keeps only its valid items; no third call.
    completion = _RecordingCompletion([first, first])
    result = ft.generate_follow_through(
        completion, "gpt", user_message="x", answer="y", saved_memories=[], options=ALL_ON,
    )
    assert len(completion.calls) == 2 and result["follow_ups"] == []
    assert [finding["code"] for finding in result["findings"]] == [ft.FINDING_FOLLOW_UP_EMPTY]


def test_input_carries_memories_history_and_work():
    completion = _RecordingCompletion([{"follow_ups": [], "memory_changes": []}])
    ft.generate_follow_through(
        completion, "gpt", user_message="Where are renewals?", answer="Answer text",
        saved_memories=SAVED, options=ALL_ON, recent_user_messages=["Earlier ask"],
        work_summary="Plan: renewals\n- Read the tracker: completed",
    )
    payload = json.loads(completion.calls[0]["messages"][1]["content"])
    assert payload["saved_memories"] == [{"id": "old1", "memory_type": "instruction", "value": "Prefers tables"}]
    assert payload["recent_user_messages"] == ["Earlier ask"]
    assert payload["work_done"].startswith("Plan: renewals")
    assert payload["allowed"] == {"follow_ups": True, "memory_changes": True}
    assert payload["answer"] == {"text": "Answer text", "text_is_excerpt": False, "total_chars": 11}
    assert payload["files"] == [] and payload["open_actions"] == []

    nothing = ft.FollowThroughOptions()
    completion = _RecordingCompletion([])
    result = ft.generate_follow_through(
        completion, "gpt", user_message="x", answer="y", saved_memories=[], options=nothing,
    )
    assert completion.calls == [] and result["follow_ups"] == []


def test_failed_call_delivers_nothing_and_never_raises():
    def broken(**_kwargs):
        raise TimeoutError("slow")

    metadata, usage = ft.run_turn_follow_through(
        broken, "gpt", options=ALL_ON, user_message="x", answer="y", conversation_id="c1",
        scope_type="user", scope_id="u1", store=_FakeStore(SAVED),
    )
    assert (metadata, usage) == (None, {})


def test_usage_is_returned_for_the_turn_to_count():
    reply = json.dumps({"follow_ups": [], "memory_changes": []})

    def answered(**_kwargs):
        response = _response(reply)
        response.usage = types.SimpleNamespace(prompt_tokens=12, completion_tokens=3, total_tokens=15)
        return response

    _metadata, usage = ft.run_turn_follow_through(
        answered, "gpt", options=ALL_ON, user_message="x", answer="y", conversation_id="c1",
        scope_type="user", scope_id="u1", store=_FakeStore(SAVED),
    )
    assert usage["total_tokens"] == 15 * usage["request_count"] and usage["request_count"] >= 1
    chats = _read("route_backend_chats.py")
    assert chats.count("follow_through_metadata, follow_through_usage = run_chat_turn_follow_through(") == 2
    assert chats.count("token_usage_data = _merge_chat_token_usage(token_usage_data, follow_through_usage)") == 2


def test_the_pass_offers_every_change_and_never_writes():
    store = _CountingStore(SAVED)
    # A reply that still carries the old flag changes nothing: no field of a reply can save.
    completion = _RecordingCompletion([{
        "follow_ups": [{"text": "Show me last quarter too", "basis": "answer"}],
        "memory_changes": [
            {"action": "update", "memory_type": "instruction", "value": "Prefers bullet points",
             "memory_id": "old1", "requested": True},
            {"action": "add", "memory_type": "fact", "value": "Works on the Contoso account",
             "memory_id": "", "requested": True},
        ],
    }])
    metadata, _usage = ft.run_turn_follow_through(
        completion, "gpt", options=ALL_ON, user_message="Please remember I use bullet points and I'm on Contoso.",
        answer="Will do.", conversation_id="c1", scope_type="user", scope_id="u1", store=store,
    )
    assert store.write_attempts == []
    assert metadata["version"] == ft.FOLLOW_THROUGH_VERSION
    assert [item["text"] for item in metadata["follow_ups"]] == ["Show me last quarter too"]
    update, add = metadata["memory"]
    assert {update["status"], add["status"]} == {ft.STATUS_SUGGESTED}
    assert (update["previous_value"], update["previous_memory_type"]) == ("Prefers tables", "instruction")
    assert store.items["old1"]["value"] == "Prefers tables" and len(store.items) == 1
    assert all("requested" not in entry for entry in metadata["memory"])
    assert all(entry["scope_type"] == "user" and entry["scope_id"] == "u1" for entry in metadata["memory"])

    # The person's press is what saves it, once.
    saved = ft.apply_memory_decision(add, "save", store=store, conversation_id="c1")
    assert saved["status"] == ft.STATUS_SAVED and len(store.items) == 2
    assert store.write_attempts == ["set_fact"]


def _told_by_the_pass(**facts):
    completion = _RecordingCompletion([{"follow_ups": [], "memory_changes": []}])
    metadata, _usage = ft.run_turn_follow_through(
        completion, "gpt", options=ALL_ON, user_message="x", answer="y", conversation_id="c1",
        scope_type="user", scope_id="u1", store=_FakeStore(SAVED), **facts,
    )
    return metadata, [json.loads(call["messages"][1]["content"]) for call in completion.calls]


def test_the_files_and_the_open_cards_reach_the_model():
    _metadata, told = _told_by_the_pass(
        files=[{"name": "a.csv", "format": "csv", "state": ft.FILE_UNAVAILABLE}],
        open_actions=lambda: {ft.OPEN_ACTION_M365_APPROVAL, ft.OPEN_ACTION_FORM},
    )
    assert told[0]["open_actions"] == ["m365_approval", "form"]
    assert told[0]["files"] == [{"name": "a.csv", "format": "csv", "state": "unavailable"}]


def test_a_card_that_cannot_be_read_gives_no_suggestions_instead_of_a_guess():
    def unreadable():
        raise ConnectionError("The store did not answer.")

    assert _told_by_the_pass(open_actions=unreadable) == (None, [])


def test_the_schema_has_no_field_that_says_who_asked():
    item = ft.FOLLOW_THROUGH_SCHEMA["properties"]["memory_changes"]["items"]
    assert set(item["properties"]) == set(item["required"]) == {"action", "memory_type", "value", "memory_id"}


def test_the_input_says_what_the_model_is_shown():
    long_answer = "a" * (ft.MAX_ANSWER_CHARS + 1)
    for answer, excerpt in (("a" * ft.MAX_ANSWER_CHARS, False), (long_answer, True)):
        payload = ft.build_follow_through_input(
            user_message="x", answer=answer, saved_memories=[], options=ALL_ON,
        )
        assert payload["answer"]["text_is_excerpt"] is excerpt
        assert payload["answer"]["total_chars"] == len(answer)
        assert len(payload["answer"]["text"]) == ft.MAX_ANSWER_CHARS

    made = [{"name": f"{n}.csv", "format": "csv", "state": ft.FILE_READY} for n in range(ft.MAX_FILES_SHOWN + 1)]
    for files, excerpt in ((made[1:], False), (made, True)):
        payload = ft.build_follow_through_input(
            user_message="x", answer="y", saved_memories=[], options=ALL_ON, files=files,
        )
        assert (payload["files_are_excerpt"], payload["total_files"]) == (excerpt, len(files))
        assert len(payload["files"]) == ft.MAX_FILES_SHOWN

    payload = ft.build_follow_through_input(
        user_message="x", answer="y", saved_memories=[], options=ALL_ON,
        files=[{"name": "records.csv", "format": "csv", "state": ft.FILE_READY, "blob": "private"}],
        open_actions={ft.OPEN_ACTION_FORM, ft.OPEN_ACTION_WORKFLOW_PROPOSAL, "not a kind"},
    )
    assert payload["files"] == [{"name": "records.csv", "format": "csv", "state": "ready"}]
    assert payload["open_actions"] == ["workflow_proposal", "form"]


def _entry(action, status, **extra):
    return {
        "id": "e1", "action": action, "memory_type": "fact", "value": "New value", "memory_id": None,
        "scope_type": "user", "scope_id": "u1", "status": status, **extra,
    }


def test_decisions_save_edit_dismiss_and_undo():
    store = _FakeStore()
    saved = ft.apply_memory_decision(_entry("add", "suggested"), "save", store=store, conversation_id="c1")
    assert saved["status"] == "saved" and store.items[saved["memory_id"]]["value"] == "New value"
    undone = ft.apply_memory_decision(saved, "undo", store=store, conversation_id="c1")
    assert undone["status"] == "undone" and store.items == {}

    edited = ft.apply_memory_decision(
        _entry("add", "suggested"), "save", store=store, conversation_id="c1", value="Edited value",
    )
    assert edited["edited"] is True and store.items[edited["memory_id"]]["value"] == "Edited value"

    dismissed = ft.apply_memory_decision(_entry("add", "suggested"), "dismiss", store=store, conversation_id="c1")
    assert dismissed["status"] == "dismissed"

    for bad in (("dismiss", saved), ("undo", _entry("add", "suggested")), ("save", saved)):
        try:
            ft.apply_memory_decision(bad[1], bad[0], store=store, conversation_id="c1")
        except ft.MemoryChangeError as error:
            assert error.code == "memory_decision_not_allowed"
        else:
            raise AssertionError(f"{bad[0]} should be refused on status {bad[1]['status']}")

    try:
        ft.apply_memory_decision(_entry("add", "suggested"), "save", store=store, conversation_id="c1", value="  ")
    except ft.MemoryChangeError as error:
        assert error.code == "memory_value_empty"
    else:
        raise AssertionError("an empty edited value must be refused")


def test_update_and_remove_can_be_undone():
    store = _FakeStore(SAVED)
    update = _entry("update", "suggested", memory_id="old1", memory_type="instruction", value="Use bullets")
    saved = ft.apply_memory_decision(update, "save", store=store, conversation_id="c1")
    assert store.items["old1"]["value"] == "Use bullets" and saved["previous_value"] == "Prefers tables"
    ft.apply_memory_decision(saved, "undo", store=store, conversation_id="c1")
    assert store.items["old1"]["value"] == "Prefers tables"

    remove = _entry("remove", "suggested", memory_id="old1", value="")
    removed = ft.apply_memory_decision(remove, "save", store=store, conversation_id="c1")
    assert "old1" not in store.items
    restored = ft.apply_memory_decision(removed, "undo", store=store, conversation_id="c1")
    assert store.items[restored["memory_id"]]["value"] == "Prefers tables"

    gone = _entry("update", "suggested", memory_id="nope")
    try:
        ft.apply_memory_decision(gone, "save", store=store, conversation_id="c1")
    except ft.MemoryChangeError as error:
        assert error.code == "memory_target_missing"
    else:
        raise AssertionError("an update of a memory that no longer exists must be refused")


def test_no_phrase_list_and_one_pass_wired_into_chat():
    assert not os.path.exists(os.path.join(APP_ROOT, "functions_fact_memory_autosave.py")), \
        "the phrase-list autosave is replaced by the follow-through pass"
    chats = _read("route_backend_chats.py")
    assert "functions_fact_memory_autosave" not in chats
    assert chats.count("run_chat_turn_follow_through(") == 3, "one definition and two call sites"
    assert chats.count("**({FOLLOW_THROUGH_METADATA_KEY: follow_through_metadata} if follow_through_metadata else {})") == 2
    assert "conversation_is_private(conversation_item, user_id)" in chats


def test_orchestration_finalize_runs_the_same_pass_once():
    execution = _read("functions_orchestration_execution.py")
    assert "metadata, usage = run_turn_follow_through(" in execution
    assert 'if "follow_through" in current:' in execution
    assert '**({"follow_through": follow_through} if follow_through else {}),' in execution
    assert 'self.record.get("workflow_execution") or self.record.get("workflow_replay")' in execution


def test_decision_route_and_settings_are_registered():
    route = _read("route_backend_follow_through.py")
    assert "'/api/conversations/<conversation_id>/messages/<message_id>/memory-changes/<change_id>'" in route
    decorators = route.split("def api_decide_memory_change")[0]
    assert decorators.rstrip().endswith("@user_required")
    assert "@swagger_route(security=get_auth_security())" in decorators
    app = _read("app.py")
    assert "register_route_blueprint('backend_follow_through', register_route_backend_follow_through" in app
    settings = _read("functions_settings.py")
    assert "'enable_suggested_follow_ups': True," in settings and "'enable_memory_suggestions': True," in settings
    users = _read("route_backend_users.py")
    assert "'suggestedFollowUpsEnabled', 'memorySuggestionsEnabled'," in users
    fields = _read("admin_settings_fields.py")
    assert '"follow-ups-section": [' in fields and '"key": "enable_memory_suggestions",' in fields
    pane = _read(os.path.join("templates", "admin", "_panes", "chat-experience.html"))
    assert 'id="follow-ups-section"' in pane and 'name="enable_memory_suggestions"' in pane


class _SdkContainer:
    """A Cosmos container double that answers point reads with SDK response mappings."""

    def __init__(self, items, fail_replace=False):
        self.items = {key: dict(value) for key, value in items.items()}
        self.fail_replace = fail_replace
        self.replaced = []

    def read_item(self, item, partition_key):
        from azure.cosmos._cosmos_responses import CosmosDict
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        if item not in self.items:
            raise CosmosResourceNotFoundError(message="missing")
        return CosmosDict(copy.deepcopy(self.items[item]), response_headers={})

    def replace_item(self, item, body, etag=None, match_condition=None):
        from azure.cosmos.exceptions import CosmosAccessConditionFailedError

        self.replaced.append({"item": item, "etag": etag, "match_condition": match_condition})
        if self.fail_replace:
            raise CosmosAccessConditionFailedError(message="etag")
        self.items[item] = copy.deepcopy(dict(body))
        return body


def _decision_owner(monkeypatch, fail_replace=False, chat_type=None, memory_enabled=True,
                    suggestions_enabled=True, person_settings=None, saved_before=None):
    conversation = {"id": "c1", "user_id": "u1", "chat_type": chat_type}
    entry = {
        "id": "e1", "action": "add", "memory_type": "fact", "value": "Works on Contoso", "memory_id": None,
        "scope_type": "user", "scope_id": "u1", "status": "suggested", **(saved_before or {}),
    }
    message = {
        "id": "m1", "conversation_id": "c1", "role": "assistant", "_etag": "etag-1",
        "metadata": {"follow_through": {"version": 1, "follow_ups": [], "memory": [entry]}},
    }
    conversations = _SdkContainer({"c1": conversation})
    messages = _SdkContainer({"m1": message}, fail_replace=fail_replace)
    store = _FakeStore()
    if saved_before:
        store.items[saved_before["memory_id"]] = {
            "id": saved_before["memory_id"], "scope_type": "user", "scope_id": "u1",
            "value": entry["value"], "memory_type": "fact",
        }
    monkeypatch.setitem(sys.modules, "config", types.SimpleNamespace(
        cosmos_conversations_container=conversations, cosmos_messages_container=messages,
    ))
    monkeypatch.setitem(sys.modules, "functions_settings", types.SimpleNamespace(
        get_settings=lambda: {
            "enable_fact_memory_plugin": memory_enabled, "enable_memory_suggestions": suggestions_enabled,
        },
        get_user_settings=lambda user_id: {"id": user_id, "settings": person_settings or {}},
    ))
    monkeypatch.setitem(sys.modules, "semantic_kernel_fact_memory_store", types.SimpleNamespace(
        FactMemoryStore=lambda: store,
    ))
    return messages, store


def test_decision_owner_reads_sdk_points_and_conditionally_replaces_the_message(monkeypatch):
    from azure.core import MatchConditions

    messages, store = _decision_owner(monkeypatch)
    entry, follow_through = ft.decide_memory_change("u1", "c1", "m1", "e1", "save", value="Works on the Contoso account")
    assert entry["status"] == "saved" and entry["edited"] is True
    assert store.items[entry["memory_id"]]["value"] == "Works on the Contoso account"
    assert messages.replaced == [{"item": "m1", "etag": "etag-1", "match_condition": MatchConditions.IfNotModified}]
    stored = messages.items["m1"]["metadata"]["follow_through"]["memory"][0]
    assert stored["status"] == "saved" and follow_through["memory"][0] == stored

    entry, _ = ft.decide_memory_change("u1", "c1", "m1", "e1", "undo")
    assert entry["status"] == "undone" and store.items == {}

    for kwargs, code, status in (
        ({"user_id": "someone-else"}, "memory_context_unavailable", 403),
        ({"change_id": "nope"}, "memory_change_not_found", 404),
        ({"message_id": "missing"}, "message_not_found", 404),
    ):
        args = {"user_id": "u1", "conversation_id": "c1", "message_id": "m1", "change_id": "e1", **kwargs}
        try:
            ft.decide_memory_change(args["user_id"], args["conversation_id"], args["message_id"],
                                    args["change_id"], "dismiss")
        except ft.MemoryDecisionError as error:
            assert (error.code, error.status) == (code, status), (kwargs, error.code, error.status)
        else:
            raise AssertionError(f"{kwargs} must be refused")


def test_decision_owner_refuses_shared_conversations_disabled_memory_and_changed_messages(monkeypatch):
    _decision_owner(monkeypatch, chat_type="group_multi_user")
    try:
        ft.decide_memory_change("u1", "c1", "m1", "e1", "save")
    except ft.MemoryDecisionError as error:
        assert error.status == 403
    else:
        raise AssertionError("a shared conversation must be refused")

    _decision_owner(monkeypatch, memory_enabled=False)
    try:
        ft.decide_memory_change("u1", "c1", "m1", "e1", "save")
    except ft.MemoryDecisionError as error:
        assert (error.code, error.status) == ("memory_disabled", 403)
    else:
        raise AssertionError("decisions need Fact Memory on")

    messages, _store = _decision_owner(monkeypatch, fail_replace=True)
    try:
        ft.decide_memory_change("u1", "c1", "m1", "e1", "dismiss")
    except ft.MemoryDecisionError as error:
        assert (error.code, error.status) == ("message_changed", 409)
    else:
        raise AssertionError("a message changed since it was read must be refused")
    assert messages.items["m1"]["metadata"]["follow_through"]["memory"][0]["status"] == "suggested"


def test_offer_left_from_before_suggestions_were_turned_off_is_not_saved(monkeypatch):
    for off in ({"suggestions_enabled": False}, {"person_settings": {"memorySuggestionsEnabled": False}}):
        _messages, store = _decision_owner(monkeypatch, **off)
        try:
            ft.decide_memory_change("u1", "c1", "m1", "e1", "save")
        except ft.MemoryDecisionError as error:
            assert (error.code, error.status) == ("memory_suggestions_off", 403), off
        else:
            raise AssertionError(f"{off}: an old offer must not be saved")
        assert store.items == {}
        entry, _ = ft.decide_memory_change("u1", "c1", "m1", "e1", "dismiss")
        assert entry["status"] == "dismissed"

        # A change saved before 1.0.425, when the pass still saved some at once, can be undone
        # whatever the switches say, and is not saved again while they are off.
        _messages, store = _decision_owner(monkeypatch, saved_before={
            "status": "saved", "requested": True, "memory_id": "m-old",
        }, **off)
        assert len(store.items) == 1
        entry, _ = ft.decide_memory_change("u1", "c1", "m1", "e1", "undo")
        assert entry["status"] == "undone" and store.items == {}
        try:
            ft.decide_memory_change("u1", "c1", "m1", "e1", "save")
        except ft.MemoryDecisionError as error:
            assert error.code == "memory_suggestions_off"
        else:
            raise AssertionError("no save while suggestions are off")


def test_both_interfaces_honor_the_switches_and_turn_off_from_chat():
    v2 = os.path.join(APP_ROOT, os.pardir, "v2_ui", "src")

    def read_v2(*parts):
        with open(os.path.join(v2, *parts), encoding="utf-8") as handle:
            return handle.read()

    message_list = read_v2("components", "chat", "MessageList.tsx")
    assert "features?.enable_memory_suggestions !== false" in message_list
    assert "memorySuggestionsOn || change.status !== 'suggested'" in message_list
    assert "turnOffSuggestions('suggestedFollowUpsEnabled')" in read_v2("components", "chat", "FollowUpPills.tsx")
    assert "turnOffSuggestions('memorySuggestionsEnabled')" in read_v2("components", "chat", "MemoryChangeLines.tsx")

    profile = _read(os.path.join("templates", "profile.html"))
    assert "{% if follow_ups_available or memory_suggestions_available %}" in profile
    chats = _read(os.path.join("templates", "chats.html"))
    block = chats.split("window.chatSuggestions = {")[1].split("};")[0]

    from jinja2 import Environment

    template = Environment(autoescape=True).from_string(block)

    def shown(settings, person):
        return " ".join(template.render(settings=settings, user_settings={"settings": person}).split())

    on = {"enable_suggested_follow_ups": True, "enable_memory_suggestions": True, "enable_fact_memory_plugin": True}
    assert shown(on, {}) == "followUps: true, memoryChanges: true, memoryOffers: true"
    assert shown(on, {"suggestedFollowUpsEnabled": False}).startswith("followUps: false")
    assert shown(on, {"memorySuggestionsEnabled": False}).endswith("memoryOffers: false")
    assert shown({}, {}) == "followUps: false, memoryChanges: false, memoryOffers: false"


if __name__ == "__main__":
    tests = [value for name, value in sorted(globals().items()) if name.startswith("test_") and callable(value)]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"PASS {test.__name__}")
        except Exception as error:
            failed += 1
            print(f"FAIL {test.__name__}: {error}")
    sys.exit(1 if failed else 0)
