#!/usr/bin/env python3
# test_workspace_artifact_records.py
"""
Functional test for workspace artifacts among ordinary documents.
Version: 1.0.367
Implemented in: 1.0.367

This test ensures that a record standing for a map is never treated as an extracted file: no blob is
derived from its title, an upload with the same name starts its own document, its system tag survives
every tag edit, an ordinary edit can't change what it points to, a rename reaches the map before
anything is saved, and deleting it stops the map before its record goes.
"""

import sys
from copy import deepcopy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "functional_tests"))
sys.path.insert(0, str(ROOT / "application" / "single_app"))

import functions_document_locations as locations  # noqa: E402
import functions_workspace_artifacts as artifacts  # noqa: E402
from test_document_provenance_versions_and_guards import SCOPES, documents, load_functions  # noqa: E402,F401
from test_support.workspace_artifacts import workspace_artifact_names  # noqa: E402

MAP_RECORD = {
    "id": "map-doc", "type": "document_metadata", "document_kind": "artifact", "artifact_type": "map",
    "artifact_ref": {"kind": "shared_map", "map_id": "map-" + "a" * 20}, "file_name": "report.md", "title": "report.md",
    "user_id": "user-1", "tags": ["map", "field"], "system_tags": ["map"], "version": 1, "is_current_version": True,
    "revision_family_id": "map-doc",
}


@pytest.fixture
def handler():
    """A stand-in for the module that owns maps. The real one is tested in test_map_artifacts.py."""
    calls = []
    saved = dict(artifacts._handlers)

    def rename(document, user_id, title):
        calls.append(("rename", document["id"], user_id, title))
        return {"title": title, "file_name": title, "artifact_version": 4}

    artifacts.register_artifact_handler(
        "map", on_delete=lambda document, user_id: calls.append(("delete", document["id"], user_id)), on_rename=rename,
    )
    yield calls
    artifacts._handlers.clear()
    artifacts._handlers.update(saved)


def test_no_file_is_ever_derived_from_a_maps_title():
    ordinary = {"id": "f", "user_id": "user-1", "file_name": "report.md"}
    assert locations.get_document_blob_storage_info(ordinary, user_id="user-1")[1]
    for scope in SCOPES.values():
        assert locations.get_document_blob_storage_info({**MAP_RECORD, **scope}, user_id="user-1") == (None, None)


@pytest.mark.parametrize("title, expected", [
    ("Case 42", "Case 42"), ("survey.pdf", "survey.pdf (map)"), ("Survey.PDF", "Survey.PDF (map)"),
    ("v1.2 plan", "v1.2 plan"), ("notes.xyz", "notes.xyz"), ("", "Untitled"),
])
def test_a_map_never_has_the_name_an_upload_could_have(title, expected):
    assert artifacts.build_artifact_file_name(title, {"pdf", "docx"}) == expected


@pytest.mark.parametrize("scope", SCOPES)
def test_an_upload_with_a_maps_name_starts_its_own_document(documents, scope):  # noqa: F811
    store = documents.stores[scope]
    record = {**deepcopy(MAP_RECORD), **SCOPES[scope]}
    store.records["map-doc"] = deepcopy(record)
    upload = documents.create(scope, "upload-1")
    assert (upload["version"], upload["tags"]) == (1, [])
    assert upload["revision_family_id"] != record["revision_family_id"]
    assert store.records["map-doc"] == record, "the map's record is left as it was"
    assert documents.create(scope, "upload-2")["version"] == 2


def test_a_maps_family_is_the_map_alone():
    def refuse(*args, **kwargs):
        raise AssertionError("A map's versions were looked up by name.")

    container = type("Container", (), {"query_items": staticmethod(refuse)})
    namespace = load_functions("functions_documents.py", {"_get_document_family_items_from_document"}, {
        **workspace_artifact_names(), "cosmos_user_documents_container": container,
        "cosmos_group_documents_container": container, "cosmos_public_documents_container": container,
    })
    assert namespace["_get_document_family_items_from_document"](MAP_RECORD, "user-1") == [MAP_RECORD]


def test_two_maps_with_one_title_stay_two_documents():
    other = {**MAP_RECORD, "id": "map-doc-2"}
    assert artifacts.document_name_identity(MAP_RECORD) != artifacts.document_name_identity(other)
    assert artifacts.document_name_identity({"id": "f", "file_name": "report.md"}) == "report.md"


# --- Tags -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("requested, saved", [
    ([], ["map"]), (["field"], ["map", "field"]), (["field", "map"], ["map", "field"]), (None, ["map"]),
])
def test_the_system_tag_survives_any_requested_tags(requested, saved):
    assert artifacts.apply_system_tags(MAP_RECORD, requested) == saved


def test_ordinary_documents_keep_exactly_the_tags_asked_for():
    for document in ({"id": "f"}, {"id": "f", "system_tags": None}, {"id": "f", "system_tags": "map"}):
        assert artifacts.apply_system_tags(document, ["map", "b"]) == ["map", "b"]
        assert artifacts.apply_system_tags(document, []) == []


# --- Edits ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("changes", [
    {"system_tags": []}, {"artifact_ref": {"map_id": "map-" + "b" * 20}}, {"artifact_version": 9},
    {"derived_from": {"document_id": "x"}}, {"document_kind": "file"}, {"blob_path": "user-1/other.pdf"},
    {"file_name": "other.pdf"}, {"artifact_anything_new": 1},
])
def test_an_edit_cannot_change_what_a_map_is(changes):
    with pytest.raises(artifacts.ArtifactOperationError):
        artifacts.check_artifact_update(MAP_RECORD, changes)


def test_an_ordinary_document_cannot_be_made_into_a_map():
    plain = {"id": "f", "file_name": "a.pdf"}
    for changes in ({"document_kind": "artifact"}, {"artifact_ref": MAP_RECORD["artifact_ref"]}, {"system_tags": ["map"]}):
        with pytest.raises(artifacts.ArtifactOperationError):
            artifacts.check_artifact_update(plain, changes)
    artifacts.check_artifact_update(plain, {"title": "New", "file_name": "b.pdf", "tags": ["map"]})


def test_a_type_nobody_registered_is_never_half_deleted():
    with pytest.raises(RuntimeError):
        artifacts.delete_artifact_source({**MAP_RECORD, "artifact_type": "hologram"}, "user-1")


def test_the_map_is_stopped_or_renamed_through_its_own_module(handler):
    artifacts.delete_artifact_source(MAP_RECORD, "user-1")
    assert artifacts.rename_artifact_source(MAP_RECORD, "user-1", "New")["title"] == "New"
    assert handler == [("delete", "map-doc", "user-1"), ("rename", "map-doc", "user-1", "New")]


def test_file_operations_are_not_offered_for_a_map():
    offered = ["chat", "download", "edit_metadata", "extract_metadata", "reprocess", "share"]
    assert artifacts.without_file_operations(MAP_RECORD, offered) == ["chat", "edit_metadata", "share"]
    assert artifacts.without_file_operations({"id": "f"}, offered) == offered


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
