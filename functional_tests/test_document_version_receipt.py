#!/usr/bin/env python3
# test_document_version_receipt.py
"""
Functional test for document version receipts: hash, person, time and way in.
Version: 1.0.384
Implemented in: 1.0.384

This test ensures that every new document version in a personal, group or public workspace
stores the SHA-256 of the exact bytes received, who brought it in, when and how; that nothing is
stored while the setting is off; that a file is read in blocks and a digest the server already
has is not calculated again; that no update can change a receipt; that every caller names how
its versions arrive; and that a held version's receipt is not shown.

Runs the real create_document, update_document and version readers with in-memory containers.
"""

import ast
import builtins
from copy import deepcopy
import hashlib
import io
import logging
from pathlib import Path
import subprocess
import sys

from azure.cosmos._cosmos_responses import CosmosDict
from azure.cosmos.exceptions import CosmosResourceNotFoundError
import pytest

APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Resolve application modules only after configuring the standalone path.
import admin_settings_fields
import functions_document_origin as document_origin
import functions_document_version_receipt as receipts
from test_support.module_imports import load_module_imports

SCOPES = {
    "personal": {},
    "group": {"group_id": "group-1"},
    "public": {"public_workspace_id": "public-1"},
}
WORKFLOW_ORIGIN = {
    "version": 1, "kind": "workflow", "workflow_id": "workflow-1",
    "workflow_scope": {"type": "personal", "id": "user-1"},
}
CHAT_ORIGIN = {"version": 1, "kind": "chat", "conversation_id": "conversation-1"}


def load_functions(file_name, names, namespace):
    tree = ast.parse((APP_ROOT / file_name).read_text(encoding="utf-8-sig"), filename=file_name)
    selected = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in selected} == set(names)
    load_module_imports(file_name, selected, namespace)
    exec(compile(ast.Module(body=selected, type_ignores=[]), file_name, "exec"), namespace)
    return namespace


class Store:
    """A scope-filtered stand-in for one Cosmos container: point reads are the SDK's CosmosDict, query rows are plain."""

    def __init__(self):
        self.records = {}

    def query_items(self, query, parameters, enable_cross_partition_query=True):
        values = {item["name"][1:]: item["value"] for item in parameters}
        return [
            deepcopy(record) for record in self.records.values()
            if all(record.get(field) == value for field, value in values.items())
        ]

    def read_item(self, item, partition_key):
        if item not in self.records:
            raise CosmosResourceNotFoundError(message="missing")
        return CosmosDict(deepcopy(self.records[item]), response_headers={})


class Workspace:
    def __init__(self):
        self.settings = {receipts.VERSION_HASHES_SETTING: True}
        self.stores = {scope: Store() for scope in SCOPES}
        self.people = Store()
        self.people.records["user-1"] = {"id": "user-1", "display_name": "Avery Example"}
        self.events = []
        self.payload = lambda document: dict(document)
        self.namespace = {
            "logging": logging,
            "SCREENING_FIELD": "content_screening",
            "cosmos_user_documents_container": self.stores["personal"],
            "cosmos_group_documents_container": self.stores["group"],
            "cosmos_public_documents_container": self.stores["public"],
            "cosmos_user_settings_container": self.people,
            "get_settings": lambda: self.settings,
            "get_current_user_info": lambda: None,
            "require_xsd_ingestion_capability": lambda *args, **kwargs: None,
            "set_document_chunk_visibility": lambda document, active: None,
            "_upsert_document_and_sync_access_index": self.upsert,
            "_get_blob_container_name": lambda **kwargs: "documents",
            "initial_document_marker": lambda metadata: None,
            "add_file_task_to_file_processing_log": lambda *args, **kwargs: None,
            "log_event": lambda message, **kwargs: self.events.append((message, kwargs)),
            "public_document_payload": lambda document: self.payload(document),
            "_get_documents_container": lambda group_id=None, public_workspace_id=None: self.stores[
                "public" if public_workspace_id else "group" if group_id else "personal"
            ],
            "_get_document_family_items_from_document": lambda target, **scope: [
                deepcopy(item) for item in self.stores["personal"].records.values()
            ],
        }
        load_functions("functions_document_revisions.py", {
            "_document_revision_sort_key", "_safe_int", "_choose_current_document",
        }, self.namespace)
        load_functions("functions_documents.py", {
            "create_document", "_build_carried_forward_metadata", "ensure_list",
            "_document_receiver_name", "_new_version_receipt_fields", "get_document_versions",
        }, self.namespace)

    def upsert(self, container, document, operation):
        container.records[document["id"]] = deepcopy(document)

    def create(self, scope, document_id, **values):
        values.setdefault("user_id", "user-1")
        self.namespace["create_document"](
            file_name="report.md", document_id=document_id, num_file_chunks=0,
            status="Queued for processing", **SCOPES[scope], **values,
        )
        return deepcopy(self.stores[scope].records[document_id])


@pytest.fixture
def workspace():
    return Workspace()


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.bin"
    # Longer than one read block, with bytes a text read would change.
    path.write_bytes(b"\r\n\x00\xff" * 700_000)
    return path


@pytest.mark.parametrize("scope", SCOPES)
def test_each_version_stores_the_receipt_of_its_own_bytes(workspace, source, scope):
    first = workspace.create(scope, "doc-1", source_file_path=str(source))
    assert first["version_receipt"] == {
        "schema": 1, "arrival": "upload", "received_at": first["upload_date"],
        "received_by_user_id": "user-1", "received_by_display_name": "Avery Example",
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "size_bytes": 2_800_000,
    }

    source.write_bytes(b"second")
    second = workspace.create(scope, "doc-2", source_file_path=str(source), arrival="file_sync")
    assert second["version"] == 2
    assert second["version_receipt"]["sha256"] == hashlib.sha256(b"second").hexdigest()
    assert second["version_receipt"]["arrival"] == "file_sync"
    archived = workspace.stores[scope].records["doc-1"]
    assert archived["is_current_version"] is False
    assert archived["version_receipt"] == first["version_receipt"]


@pytest.mark.parametrize("settings", [{}, {receipts.VERSION_HASHES_SETTING: False}, {receipts.VERSION_HASHES_SETTING: "true"}])
def test_nothing_is_stored_or_read_while_the_setting_is_off(workspace, source, settings, monkeypatch):
    workspace.settings = settings
    monkeypatch.setattr(receipts, "hash_file", lambda path: pytest.fail("the file was read"))
    assert "version_receipt" not in workspace.create("group", "doc-1", source_file_path=str(source))


def test_the_file_is_read_in_blocks(source, monkeypatch):
    sizes = []
    real_open = builtins.open

    class Reader:
        def __init__(self, *args):
            self.file = real_open(*args)

        def __enter__(self):
            return self

        def __exit__(self, *_error):
            self.file.close()

        def read(self, size=-1):
            sizes.append(size)
            return self.file.read(size)

    monkeypatch.setattr(builtins, "open", Reader)
    digest, size = receipts.hash_file(source)
    monkeypatch.undo()
    assert (digest, size) == (hashlib.sha256(source.read_bytes()).hexdigest(), 2_800_000)
    assert len(sizes) > 2 and set(sizes) == {1024 * 1024}


def test_a_digest_the_server_already_has_is_not_calculated_again(workspace, source, monkeypatch):
    monkeypatch.setattr(receipts, "hash_file", lambda path: pytest.fail("the file was read again"))
    digest = "a" * 64
    created = workspace.create(
        "public", "doc-1", source_file_path=str(source), source_sha256=digest, source_size=12, arrival="generated",
    )
    assert created["version_receipt"]["sha256"] == digest and created["version_receipt"]["size_bytes"] == 12


@pytest.mark.parametrize("enabled", [True, False])
def test_a_published_stream_is_measured_without_reading_or_moving_it(workspace, source, monkeypatch, enabled):
    workspace.settings = {receipts.VERSION_HASHES_SETTING: enabled}
    monkeypatch.setattr(receipts, "hash_file", lambda path: pytest.fail("the file was read again"))
    with source.open("rb") as raw:
        class Unread(io.BufferedReader):
            def read(self, size=-1):
                pytest.fail("the stream was read")

        stream = Unread(raw)
        stream.seek(5)
        size = receipts.content_size(stream)
        assert size == 2_800_000 and stream.tell() == 5
        stream.detach()
    created = workspace.create("group", "doc-1", arrival="generated", source_sha256="a" * 64, source_size=size)
    if enabled:
        assert created["version_receipt"]["size_bytes"] == 2_800_000
        assert created["version_receipt"]["sha256"] == "a" * 64
    else:
        assert "version_receipt" not in created


def test_a_size_that_is_not_known_is_left_out(workspace):
    class Pipe(io.RawIOBase):
        pass

    closed = io.BytesIO(b"gone")
    closed.close()
    assert receipts.content_size(b"four") == 4 and receipts.content_size(b"") == 0
    for unknown in (None, Pipe(), closed, object()):
        assert receipts.content_size(unknown) is None
    receipt = workspace.create("public", "doc-1", source_sha256="a" * 64, source_size=None)["version_receipt"]
    assert receipt["sha256"] == "a" * 64 and "size_bytes" not in receipt


def test_a_version_without_bytes_to_read_keeps_who_when_and_how(workspace, tmp_path):
    for document_id, path in (("doc-1", None), ("doc-2", str(tmp_path / "gone.md"))):
        receipt = workspace.create("personal", document_id, source_file_path=path)["version_receipt"]
        assert receipt["received_by_user_id"] == "user-1" and receipt["arrival"] == "upload"
        assert "sha256" not in receipt and "size_bytes" not in receipt


def test_an_unreadable_file_is_logged_and_never_blocks_the_version(workspace, source, monkeypatch):
    def unreadable(path):
        raise PermissionError("locked")

    monkeypatch.setattr(receipts, "hash_file", unreadable)
    receipt = workspace.create("personal", "doc-1", source_file_path=str(source))["version_receipt"]
    assert "sha256" not in receipt
    assert [details["level"] for _message, details in workspace.events] == [logging.ERROR]


@pytest.mark.parametrize("bad", [{"arrival": "email"}, {"source_sha256": "ABC"}])
def test_a_malformed_receipt_is_refused_before_a_version_is_archived(workspace, bad):
    workspace.create("group", "doc-1")
    with pytest.raises(receipts.DocumentVersionReceiptError):
        workspace.create("group", "doc-2", **bad)
    assert workspace.stores["group"].records["doc-1"]["is_current_version"] is True
    assert "doc-2" not in workspace.stores["group"].records


def test_a_workflow_origin_decides_the_way_in():
    assert receipts.resolve_arrival("generated", WORKFLOW_ORIGIN) == "workflow"
    assert receipts.resolve_arrival("generated", CHAT_ORIGIN) == "generated"
    assert receipts.resolve_arrival("chat", CHAT_ORIGIN) == "chat"
    assert receipts.resolve_arrival() == "upload"


def test_an_unknown_person_has_no_invented_name(workspace):
    receipt = workspace.create("personal", "doc-1", user_id="file-sync")["version_receipt"]
    assert receipt["received_by_user_id"] == "file-sync"
    assert "received_by_display_name" not in receipt
    assert workspace.events == []


def test_no_update_can_set_a_receipt():
    namespace = load_functions("functions_documents.py", {"update_document"}, {
        "SCREENING_FIELD": "content_screening", "ScreeningValidationError": ValueError,
        "ORIGIN_FIELD_NAMES": document_origin.ORIGIN_FIELD_NAMES,
        "DocumentOriginError": document_origin.DocumentOriginError,
    })
    guarded = []
    with pytest.raises(receipts.DocumentVersionReceiptError):
        namespace["update_document"](
            document_id="doc-1", user_id="user-1", version_receipt={"sha256": "b" * 64},
            operation_guard=lambda: guarded.append(True),
        )
    assert guarded == []


def test_the_personal_version_list_carries_each_receipt_and_hides_a_held_one(workspace, source):
    workspace.create("personal", "doc-1", source_file_path=str(source))
    workspace.settings = {}
    workspace.create("personal", "doc-2")
    versions = workspace.namespace["get_document_versions"]("user-1", "doc-2")
    assert [(item["version"], item["is_current_version"]) for item in versions] == [(2, True), (1, False)]
    assert versions[0]["version_receipt"] is None
    assert versions[1]["version_receipt"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    assert "content_screening" not in versions[1]

    workspace.payload = lambda document: {"status": "Held", "content_screening": {"available": False}}
    held = workspace.namespace["get_document_versions"]("user-1", "doc-2")[1]
    assert held["version_receipt"] is None and held["content_screening"] == {"available": False}


def test_the_group_and_public_payload_shows_a_receipt_only_when_the_document_is_available():
    from content_screening import access

    assert receipts.VERSION_RECEIPT_FIELD not in access.HELD_PUBLIC_FIELDS
    assert receipts.VERSION_RECEIPT_FIELD not in access.GENERATED_ARTIFACT_REQUEST_FIELDS
    assert access.is_public_document_field(receipts.VERSION_RECEIPT_FIELD)


def test_every_caller_that_is_not_an_upload_names_how_its_versions_arrive():
    expected = {
        "functions_document_intake.py": ["ARRIVAL_CHAT", "ARRIVAL_CHAT"],
        "functions_file_sync.py": ["ARRIVAL_FILE_SYNC"],
        "functions_simplechat_operations.py": ["ARRIVAL_GENERATED", "ARRIVAL_GENERATED"],
        "functions_artifact_publication.py": ["ARRIVAL_GENERATED"],
        "route_backend_documents.py": [None],
        "route_backend_group_documents.py": [None],
        "route_backend_public_documents.py": [None],
        "route_external_public_documents.py": [None],
        "functions_group_document_management.py": [None],
        "functions_public_document_management.py": [None],
    }
    found = {}
    for path in APP_ROOT.glob("*.py"):
        text = path.read_text(encoding="utf-8-sig")
        if "create_document(" not in text:
            continue
        for call in ast.walk(ast.parse(text)):
            if isinstance(call, ast.Call) and getattr(call.func, "id", None) == "create_document":
                keywords = {item.arg: ast.unparse(item.value) for item in call.keywords}
                assert "source_file_path" in keywords, path.name
                found.setdefault(path.name, []).append(keywords.get("arrival"))
    assert found == expected


def test_the_setting_is_off_by_default_and_offered_only_in_the_new_admin_pages():
    fields = [
        field for section in admin_settings_fields.ADMIN_SETTINGS_FIELDS.values()
        for field in section if field.get("key") == receipts.VERSION_HASHES_SETTING
    ]
    assert [field["default"] for field in fields] == [False]
    assert receipts.VERSION_HASHES_SETTING in admin_settings_fields.V2_ONLY_FIELDS
    settings_source = (APP_ROOT / "functions_settings.py").read_text(encoding="utf-8-sig")
    assert "'enable_document_version_hashes': False," in settings_source


def test_the_interface_reads_a_receipt_without_filling_gaps():
    script = Path(__file__).with_name("test_v2_document_version_receipt_logic.mjs")
    try:
        result = subprocess.run(
            ["node", str(script)], cwd=str(APP_ROOT.parents[1]), capture_output=True, text=True, check=False,
        )
    except FileNotFoundError:
        pytest.skip("Node is not installed; it runs the V2 TypeScript directly")
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
