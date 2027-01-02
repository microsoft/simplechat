#!/usr/bin/env python3
# test_case_search_index.py
"""
Functional test for the search index of legal workspaces' conversations.
Version: 1.0.502
Implemented in: 1.0.492

This test ensures that the index is created when an admin turns searching on and the setting stays off when
that fails; that a query names the searcher's workspaces and never asks for text; that no write bypasses the
lock shared with migrations and embedding changes; that the background pass indexes what changed, gets past
what fails and fills a deleted index again; and that every deployer has the same definition. Azure AI Search
is a stand-in that applies the real filters. The embedding guard and the write lock are the application's own.
"""

import copy
import importlib
import inspect
import json
import re
import sys
import types
from pathlib import Path

import pytest
from azure.core.exceptions import HttpResponseError, ResourceExistsError, ResourceNotFoundError
from azure.search.documents import SearchClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_case_reading_policy as policy  # noqa: E402
import functions_conversation_search_text as texts  # noqa: E402
from functions_case_record_policy import parse_time  # noqa: E402
from functions_embedding_profile import (  # noqa: E402
    EMBEDDING_SEARCH_INDEXES, EMBEDDING_VECTOR_PROFILE_KEY, resolve_embedding_profile,
)
from test_ai_connection_embedding_runtime import custom_settings  # noqa: E402
from test_case_conversation_search import case, find, searching, turns_found, world  # noqa: E402,F401
from test_case_reading import CASE_ONLY, GROUP, read  # noqa: E402
from test_data_management_search_write_fence import FakeGateContainer  # noqa: E402

NAME = "simplechat-case-conversations-index"
SHARED_MODULES = (
    "functions_embedding_compatibility", "functions_conversation_search_index", "functions_case_search_index",
)
SETTING = "enable_case_conversation_search"
SCHEMA = ROOT / "application" / "single_app" / "static" / "json" / "ai_search-index-case-conversations.json"
CONDITION = re.compile(r"(\w+) (eq|ge|lt) ('(?:[^']|'')*'|null|[\w:.+-]+)")


def allows(expression, document):
    """Work out an OData filter of comparisons, ``and``, ``or`` and brackets."""
    def compare(match):
        field, operator, value = match.groups()
        value = None if value == "null" else value[1:-1].replace("''", "'") if value.startswith("'") else value
        held = document.get(field)
        if operator == "eq":
            return str(held == value)
        held, value = parse_time(held), parse_time(value)
        return str(held is not None and (held >= value if operator == "ge" else held < value))

    result = CONDITION.sub(compare, expression)
    assert re.fullmatch(r"[()\s]*(?:(?:True|False|and|or)[()\s]*)+", result), result
    return eval(result)  # noqa: S307 - only True, False, and, or and brackets are left


class Azure:
    """One Azure AI Search service with at most this one index."""

    def __init__(self):
        self.index, self.documents, self.queries, self.made, self.deleted = None, {}, [], 0, 0
        self.error = self.create_error = self.unconfirmed = None

    # --- managing the index
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def get_index(self, name):
        assert name == NAME
        self._check()
        if self.index is None:
            raise ResourceNotFoundError(status_code=404)
        return self.index

    def create_index(self, index):
        if self.create_error:
            raise self.create_error
        self.made += 1
        self.index = index
        return index

    def delete_index(self, name):
        assert name == NAME
        self.index, self.documents = None, {}
        self.deleted += 1

    def get_search_client(self, name):
        assert name == NAME
        return self

    def get_document_count(self, **_options):
        return len(self.documents)

    # --- its documents
    index_name = NAME

    def _check(self):
        if self.error:
            raise self.error

    def _need_index(self):
        self._check()
        if self.index is None:
            raise ResourceNotFoundError(status_code=404)

    def get_document(self, key, selected_fields=None, **_options):
        self._need_index()
        if key not in self.documents:
            raise ResourceNotFoundError(status_code=404)
        return {name: self.documents[key][name] for name in selected_fields}

    def _results(self, documents):
        return [types.SimpleNamespace(succeeded=document["id"] != self.unconfirmed) for document in documents]

    def upload_documents(self, documents, **_options):
        self._need_index()
        fields = {field.name for field in self.index.fields}
        for document in documents:
            assert set(document) <= fields
            self.documents[document["id"]] = copy.deepcopy(document)
        return self._results(documents)

    def delete_documents(self, documents, **_options):
        self._need_index()
        for document in documents:
            self.documents.pop(document["id"], None)
        return self._results(documents)

    def search(self, **arguments):
        self._need_index()
        inspect.signature(SearchClient.search).bind(self, **arguments)
        self.queries.append(arguments)
        hidden = {field.name for field in self.index.fields if field.hidden}
        assert not hidden & set(arguments["select"])
        words = arguments["search_text"].lower().split()
        found = [
            {name: document.get(name) for name in arguments["select"]} for document in self.documents.values()
            if allows(arguments["filter"], document) and any(word in document.get("content", "").lower() for word in words)
        ][:arguments["top"]]
        return types.SimpleNamespace(by_page=lambda: iter([found]))

    @property
    def entries(self):
        return {key: document for key, document in self.documents.items() if "group_id" in document}


class Store:
    """The shared settings, as the embedding guard reads and writes them."""

    def __init__(self, settings):
        self.settings = settings

    def read(self, use_cosmos=True):
        return {**copy.deepcopy(self.settings), "_etag": "1"}

    def write(self, change, expected_etag=None):
        changed = change(self.read())
        self.settings.clear()
        self.settings.update({name: value for name, value in changed.items() if name != "_etag"})
        return self.read()


@pytest.fixture
def azure(searching, monkeypatch):  # noqa: F811
    searching.settings.update(custom_settings(), azure_ai_search_endpoint="https://offline.search.windows.net")
    profile = resolve_embedding_profile(searching.settings)
    searching.settings[EMBEDDING_VECTOR_PROFILE_KEY] = profile.as_state()
    embedded = []

    def vectors(texts, *, purpose="document", profile=None):
        from functions_embeddings import EmbeddingVector
        for text in texts:
            assert text and len(text.encode("utf-8")) <= profile.policy["max_input_tokens"]
        embedded.extend((purpose, text) for text in texts)
        return [(EmbeddingVector([0.1] * profile.dimensions, profile), None) for _text in texts]

    service, content = Azure(), types.ModuleType("functions_content")
    content.generate_embeddings_batch = vectors
    content.generate_embedding = lambda text, **values: vectors([text], **values)[0]
    monkeypatch.setitem(sys.modules, "functions_content", content)
    searching.config.CLIENTS = {"search_client_case_conversations": service}
    searching.config.cosmos_data_management_jobs_container = FakeGateContainer()
    searching.config.cosmos_agent_facts_container = None
    for name in SHARED_MODULES:
        monkeypatch.delitem(sys.modules, name, raising=False)
    guard = importlib.import_module("functions_embedding_compatibility")
    monkeypatch.setattr(guard, "_get_embedding_settings_store", lambda: Store(searching.settings))
    module = importlib.import_module("functions_case_search_index")
    shared = importlib.import_module("functions_conversation_search_index")
    monkeypatch.setattr(shared, "get_embedding_search_index_client", lambda _settings: service)
    searching.service, searching.module, searching.embedded, searching.profile = service, module, embedded, profile
    searching.index = module.AzureCaseSearchIndex()
    yield searching
    for name in SHARED_MODULES:
        sys.modules.pop(name, None)


@pytest.fixture
def filled(azure):
    read(azure)
    assert azure.module.run_case_search_pass_once() is False
    azure.activity_logs.items.clear()
    return azure


def turn_on(world, **values):  # noqa: F811
    before = {**world.settings, SETTING: False}
    return world.module.case_search_index_errors({SETTING: True, **values}, before)


# --- turning it on ----------------------------------------------------------

def test_turning_it_on_creates_the_index_for_the_embedding_model_in_use(azure):
    assert turn_on(azure) == {}
    size = next(field.vector_search_dimensions for field in azure.service.index.fields if field.name == "embedding")
    assert (azure.service.made, size) == (1, azure.profile.dimensions)
    assert turn_on(azure) == {} and azure.service.made == 1


@pytest.mark.parametrize("updates, before", [
    ({SETTING: False}, {}), ({"enable_legal_workspaces": True}, {}), ({SETTING: True}, {SETTING: True}), ({SETTING: True}, None),
])
def test_only_turning_it_on_looks_at_the_index(azure, updates, before):
    result = azure.module.case_search_index_errors(updates, before)
    assert azure.service.made == 0
    # Without any settings there is no embedding model, so it can't be turned on.
    assert set(result) == ({SETTING} if before is None else set())


@pytest.mark.parametrize("error", [
    HttpResponseError(message="forbidden: private details"), OSError("private details"),
])
def test_it_stays_off_when_the_index_cannot_be_made(azure, error):
    azure.service.create_error = error
    errors = turn_on(azure)
    assert set(errors) == {SETTING} and "private details" not in errors[SETTING]


def test_it_stays_off_without_an_embedding_model(azure):
    errors = turn_on(azure, model_endpoints=[])
    assert set(errors) == {SETTING} and azure.service.made == 0


def test_another_admin_making_the_index_at_the_same_moment_is_no_error(azure):
    made = azure.service.create_index

    def race(index):
        made(index)
        raise ResourceExistsError(status_code=409)

    azure.service.create_index = race
    assert turn_on(azure) == {}


def other_size(world):  # noqa: F811
    from azure.search.documents.indexes.models import SearchIndex
    definition = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert next(field for field in definition["fields"] if field["name"] == "embedding")["dimensions"] != world.profile.dimensions
    world.service.index = SearchIndex.deserialize(definition)


def test_an_empty_index_of_another_size_is_replaced(azure):
    other_size(azure)
    assert turn_on(azure) == {}
    assert (azure.service.deleted, azure.service.made) == (1, 1)


def test_an_index_of_another_size_that_holds_something_is_left_alone(azure):
    other_size(azure)
    azure.service.documents["x"] = {"id": "x"}
    assert NAME in turn_on(azure)[SETTING]
    assert azure.service.deleted == 0 and azure.service.documents


def test_the_setting_needs_reading_only_to_be_turned_on():
    on = {SETTING: True}
    reading = {"enable_legal_workspaces": True, "enable_legal_case_records": True, "enable_legal_case_conversation_reading": True}
    assert set(policy.case_search_setting_errors(on, {})) == {SETTING}
    assert policy.case_search_setting_errors(on, reading) == {}
    assert policy.case_search_setting_errors({**on, **reading}, {}) == {}
    assert policy.case_search_setting_errors({SETTING: False}, {}) == {}


# --- searching it -----------------------------------------------------------

def test_a_search_goes_through_the_index_to_the_record(filled):
    body = find(filled, "a2")
    assert [result["text"] for result in body["results"]] == ["text of q2\n\ntext of a2"]
    assert body["coverage"] == [{"group_id": "case", "group_name": "Case 12", "conversations": 1, "not_searchable_yet": 0}]
    query = filled.service.queries[-1]
    assert query["select"] == ["id", "group_id", "conversation_id", "content_version"]
    assert query["filter"] == f"(group_id eq 'case') and embedding_profile_id eq '{filled.profile.profile_id}'"
    assert ("query", "a2") in filled.embedded


def test_the_index_gives_nothing_of_another_workspace(filled):
    filters = filled.search.CaseSearchFilters()
    assert filled.index.find(["case"], "text", limit=5, filters=filters)
    assert filled.index.find(["other"], "text", limit=5, filters=filters) == []
    assert filled.index.find(["x' or group_id eq 'case"], "text", limit=5, filters=filters) == []
    with pytest.raises(ValueError):
        filled.index.find([], "text", limit=5, filters=filters)


def test_filters_are_applied_by_the_index_too(filled):
    filters = filled.search.CaseSearchFilters
    ten_thirty = parse_time("2026-12-21T10:30:00+00:00")
    for values, expected in (
        ({"after": ten_thirty}, ["q2"]), ({"before": ten_thirty}, ["q1"]),
        ({"author_ids": frozenset({"dana"})}, ["q1", "q2"]), ({"author_ids": frozenset({"ben"})}, []),
        ({"conversation_ids": frozenset({"c1"})}, ["q1", "q2"]), ({"conversation_ids": frozenset({"c9"})}, []),
    ):
        assert len(filled.index.find(["case"], "text", limit=9, filters=filters(**values))) == len(expected)
        assert sorted(turns_found(filled, filters=filters(**values))) == expected


def test_a_search_right_after_turning_it_on_says_that_nothing_is_searchable_yet(azure):
    read(azure)
    assert turn_on(azure) == {}
    body = find(azure)
    assert body["results"] == [] and body["coverage"][0]["not_searchable_yet"] == 1


def test_a_deleted_index_says_that_nothing_is_searchable_yet(filled):
    filled.service.delete_index(NAME)
    body = find(filled)
    assert body["results"] == [] and body["coverage"][0]["not_searchable_yet"] == 1


def test_a_service_that_is_down_is_a_failure_and_not_an_empty_answer(filled):
    filled.service.error = HttpResponseError(message="down")
    with pytest.raises(filled.search.CaseSearchUnavailableError):
        find(filled)


# --- filling it -------------------------------------------------------------

def test_the_pass_makes_what_is_missing_and_then_only_sends_changes(filled):
    assert filled.service.made == 1 and len(filled.service.entries) == 2
    noted = filled.settings[EMBEDDING_VECTOR_PROFILE_KEY]["indexes"][NAME]
    assert noted == {"exists": True, "dimensions": filled.profile.dimensions, "provenance": True}
    assert all(entry["embedding_profile_id"] == filled.profile.profile_id for entry in filled.service.entries.values())
    filled.embedded.clear()
    filled.module.run_case_search_pass_once()
    assert filled.embedded == []


def test_words_masked_in_an_unused_conversation_leave_the_index_within_a_day(filled):
    """Nobody uses, reads or finds the conversation after the mask."""
    filled.tick()
    filled.say("q1", "user", "2026-12-21T10:00:00", content="text of q1",
               metadata={**CASE_ONLY, "masked_ranges": [{"start": 8, "end": 10}]})
    filled.module.run_case_search_pass_once()
    assert "q1" in repr([entry["content"] for entry in filled.service.entries.values()])
    note = filled.record()["index"]
    filled.case_conversation_records.put({**note, "indexed_at": "2026-12-21T12:00:00+00:00"})
    filled.embedded.clear()
    filled.module.run_case_search_pass_once()
    assert "q1" not in repr([entry["content"] for entry in filled.service.entries.values()])
    assert len(filled.embedded) == 1 and turns_found(filled) == ["q1", "q2"]


def test_an_index_made_by_a_deployer_is_noted_before_it_is_filled(azure):
    read(azure)
    assert turn_on(azure) == {}
    assert "indexes" not in azure.settings[EMBEDDING_VECTOR_PROFILE_KEY]
    azure.module.run_case_search_pass_once()
    assert azure.service.made == 1 and turns_found(azure) == ["q1", "q2"]


@pytest.mark.parametrize("lose", ["index", "documents"])
def test_an_index_that_was_deleted_or_emptied_is_filled_again(filled, lose):
    if lose == "index":
        filled.service.delete_index(NAME)
    else:
        filled.service.documents.clear()
    first = {entry["id"] for entry in filled.service.entries.values()}
    filled.module.run_case_search_pass_once()
    assert not first and turns_found(filled) == ["q1", "q2"]


@pytest.mark.parametrize("off", [SETTING, "enable_legal_case_conversation_reading", "enable_legal_case_records"])
def test_nothing_is_indexed_or_created_while_it_is_off(azure, off):
    read(azure)
    azure.settings[off] = False
    assert azure.module.run_case_search_pass_once() is False
    assert azure.service.made == 0 and azure.embedded == []


def test_a_standard_workspace_is_never_indexed(azure):
    azure.groups.put({**GROUP, "id": "team", "workspace_type": "standard", "lifecycle": {}})
    azure.conversations.put({"id": "c7", "user_id": "dana", "title": "Team talk"})
    azure.say("t1", "user", "2026-12-21T10:00:00", conversation_id="c7")
    azure.use("c7", group_id="team", user_id="dana")
    read(azure)
    azure.module.run_case_search_pass_once()
    assert {entry["group_id"] for entry in azure.service.entries.values()} == {"case"}


def test_one_conversation_that_fails_does_not_stop_the_others(azure, monkeypatch):
    read(azure)
    waiting = [(f"bad{number}", {}) for number in range(4)] + [("c1", {})]
    monkeypatch.setattr(azure.module, "conversations_to_index", lambda *_args: waiting)
    monkeypatch.setattr(azure.module, "random", types.SimpleNamespace(shuffle=lambda _values: None))
    assert azure.module.run_case_search_pass_once() is False
    assert len(azure.service.entries) == 2
    failed = [fields for message, fields in azure.logs if "could not be indexed" in message]
    assert len(failed) == 4 and "text of" not in repr(failed)


def test_the_pass_stops_when_everything_fails(azure, monkeypatch):
    tried = []

    def fail(group_id, conversation_id):
        tried.append(conversation_id)
        raise RuntimeError("down")

    monkeypatch.setattr(azure.module, "conversations_to_index", lambda *_args: [(str(n), {}) for n in range(50)])
    monkeypatch.setattr(azure.module, "read_case_usage", fail)
    assert azure.module.run_case_search_pass_once() is False
    assert len(tried) == azure.module.FAILURES_IN_A_ROW


def test_a_pass_that_runs_out_of_time_says_that_more_is_waiting(azure, monkeypatch):
    read(azure)
    monkeypatch.setattr(azure.module, "conversations_to_index", lambda *_args: [("c1", {}), ("c2", {})])
    times = iter([0, 0, 500])
    monkeypatch.setattr(azure.module, "time", types.SimpleNamespace(monotonic=lambda: next(times)))
    monkeypatch.setattr(azure.module, "random", types.SimpleNamespace(shuffle=lambda _values: None))
    monkeypatch.setattr(azure.module, "ready_index", lambda _index, _settings: "g")
    monkeypatch.setattr(azure.module, "index_case_conversation", lambda *_args: (0, 0))
    assert azure.module.run_case_search_pass_once() is True


def test_an_unconfirmed_write_is_tried_again(azure):
    read(azure)
    assert turn_on(azure) == {}
    group = importlib.import_module("functions_group").find_group_by_id("case")
    view = importlib.import_module("functions_case_reading").open_case_conversation(
        group, importlib.import_module("functions_conversation_access").read_case_usage("case", "c1"))
    azure.service.unconfirmed = azure.entries.case_search_entries("case", "c1", view)[0].id
    azure.module.run_case_search_pass_once()
    assert find(azure)["coverage"][0]["not_searchable_yet"] == 1
    azure.service.unconfirmed = None
    azure.module.run_case_search_pass_once()
    assert find(azure)["coverage"][0]["not_searchable_yet"] == 0


def test_nothing_is_written_while_a_migration_holds_the_search_service(filled):
    fence = importlib.import_module("functions_data_management_search_write_fence")
    held = fence.acquire_data_management_search_write_fence(
        filled.config.cosmos_data_management_jobs_container, "migration", lease_seconds=600)
    before = copy.deepcopy(filled.service.documents)
    with pytest.raises(fence.DataManagementSearchWritesFrozenError):
        filled.index.remove(list(before))
    assert filled.service.documents == before
    fence.release_data_management_search_write_fence(filled.config.cosmos_data_management_jobs_container, held)


def test_a_long_turn_in_any_script_fits_the_embedding_model(azure):
    text = "\u8acb\u6c42\u66f8" * 3000
    pieces = texts._pieces(text)
    assert "".join(pieces) == text and all(len(piece.encode("utf-8")) <= texts.ENTRY_LENGTH for piece in pieces)
    small = types.SimpleNamespace(policy={"max_input_tokens": 100, "document_prefix": "passage: "})
    kept = importlib.import_module("functions_conversation_search_index")._for_embedding(text, small, "document")
    assert text.startswith(kept) and 80 < len(("passage: " + kept).encode("utf-8")) <= 100
    assert texts._pieces("a\ud800b") == ["ab"]


# --- where it is defined ----------------------------------------------------

def test_the_definition_never_gives_text_back_and_every_deployer_has_it():
    definition = json.loads(SCHEMA.read_text(encoding="utf-8"))
    fields = {field["name"]: field for field in definition["fields"]}
    assert definition["name"] == NAME and NAME in EMBEDDING_SEARCH_INDEXES
    assert [name for name, field in fields.items() if field["searchable"]] == ["content", "embedding"]
    assert not fields["content"]["retrievable"] and not fields["embedding"]["retrievable"]
    assert "title" not in fields and "semantic" not in definition
    for folder in ("artifacts/ai_search_index", "deployers/azurecli", "deployers/terraform/artifacts"):
        assert json.loads((ROOT / folder / SCHEMA.name).read_text(encoding="utf-8")) == definition


def test_the_index_is_opened_in_one_place_and_left_out_of_backups():
    app = ROOT / "application" / "single_app"
    users = {
        path.name for path in app.glob("*.py")
        if "CASE_CONVERSATIONS_INDEX" in path.read_text(encoding="utf-8")
        or "search_client_case_conversations" in path.read_text(encoding="utf-8")
    }
    # The list that names it, the search itself, and what an admin can do with it.
    assert users == {
        "functions_search_indexes.py", "functions_case_search_index.py", "functions_conversation_index_management.py",
    }
    assert NAME not in (app / "functions_data_management.py").read_text(encoding="utf-8")
    assert "run_case_search_loop)" in (app / "background_tasks.py").read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
