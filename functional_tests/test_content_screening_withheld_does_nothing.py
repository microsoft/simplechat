#!/usr/bin/env python3
# test_content_screening_withheld_does_nothing.py
"""
Functional test for Content Screening doing nothing while it is withheld from 1.0.
Version: 1.0.413
Implemented in: 1.0.164

This test ensures that, while ``CONTENT_SCREENING_AVAILABLE`` is False:

* a chat turn with a document held from before the release in scope completes
  (the beta failure: ``DocumentHeldError`` from the request-source fence), before
  and after the one-time release cleanup;
* the cleanup releases every hold in batches, puts a held upload's original file
  back, empties the screening queue and container, records its completion, is
  idempotent, and never deletes a document, a file or a search chunk;
* chat, search, upload, settings and startup paths make no call into screening's
  container, storage or jobs (each is a tripwire that fails the test);
* screening's container is not created, and the content-review routes answer
  "not available" without reading screening storage.

Fakes stand in for Cosmos, Blob Storage and Search; no Azure resource is used.
"""

import ast
import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import pytest

from azure.cosmos._cosmos_responses import CosmosDict
from flask import Blueprint, Flask

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(APP))

from content_screening import access, contracts, release_cleanup, repository, service  # noqa: E402
document_scans = importlib.import_module("content_screening.document_scans")
from content_screening.contracts import (  # noqa: E402
    SCREENING_FIELD,
    DocumentHeldError,
    ScreeningUnavailableError,
    hash_payload,
)


class TouchedScreening(AssertionError):
    """Raised by every tripwire: something reached screening while it is withheld."""


class TouchedScreeningAttribute(TouchedScreening, AttributeError):
    """A tripwire's attribute was read: an AttributeError, as attribute lookups expect (1.0.181)."""


# Every use of a tripwire, recorded. A lookup that swallows the AttributeError (``hasattr``,
# ``getattr`` with a default) still fails the test: see ``_no_tripwire_touched``.
TOUCHED = []


class Tripwire:
    """Any use of this object fails the test."""

    def __init__(self, name):
        object.__setattr__(self, "_name", name)

    def __getattr__(self, attribute):
        message = f"{self._name}.{attribute} was used while screening is withheld."
        TOUCHED.append(message)
        raise TouchedScreeningAttribute(message)

    def __call__(self, *args, **kwargs):
        message = f"{self._name} was called while screening is withheld."
        TOUCHED.append(message)
        raise TouchedScreening(message)


@pytest.fixture(autouse=True)
def _no_tripwire_touched():
    TOUCHED.clear()
    yield
    assert not TOUCHED, TOUCHED


def module(name, **values):
    value = ModuleType(name)
    value.__dict__.update(values)
    return value


class Conflict(Exception):
    status_code = 412


class Missing(Exception):
    status_code = 404


class PagedQuery:
    def __init__(self, items, page_size, page_log):
        self.items, self.page_size, self.page_log = items, page_size, page_log

    def by_page(self):
        for start in range(0, len(self.items), self.page_size):
            page = self.items[start:start + self.page_size]
            self.page_log.append(len(page))
            yield iter(page)

    def __iter__(self):
        return iter(self.items)


class FakeDocuments:
    """A document container that refuses deletes: the cleanup must never delete a document."""

    def __init__(self, documents=(), conflicts=()):
        self.documents = {document["id"]: dict(document, _etag="etag-1") for document in documents}
        self.conflicts = set(conflicts)
        self.page_sizes = []
        self.replaced = []

    def read_item(self, item, partition_key):
        if item not in self.documents:
            raise Missing()
        return CosmosDict(deepcopy(self.documents[item]), response_headers={})

    def query_items(self, query, parameters=None, enable_cross_partition_query=False, max_item_count=None):
        assert "IS_DEFINED(c.content_screening)" in query
        items = [deepcopy(value) for value in self.documents.values() if SCREENING_FIELD in value]
        return PagedQuery(items, max_item_count or len(items) or 1, self.page_sizes)

    def replace_item(self, item, body, etag=None, match_condition=None):
        assert match_condition is not None, "Releases are conditional writes."
        current = self.documents[item]
        if item in self.conflicts:
            self.conflicts.discard(item)
            current["_etag"] = "etag-2"
            raise Conflict()
        if etag != current["_etag"]:
            raise Conflict()
        saved = dict(deepcopy(body), _etag=f"{current['_etag']}-released")
        self.documents[item] = saved
        self.replaced.append(item)
        return CosmosDict(deepcopy(saved), response_headers={})

    def delete_item(self, *args, **kwargs):
        raise AssertionError("The release cleanup deleted a document.")


class FakeScreeningContainer:
    def __init__(self, records):
        self.records = {record["id"]: dict(record) for record in records}
        self.deleted = []

    def read_item(self, item, partition_key):
        if item not in self.records:
            raise Missing()
        return CosmosDict(deepcopy(self.records[item]), response_headers={})

    def query_items(self, query, parameters=None, enable_cross_partition_query=False, max_item_count=None):
        return PagedQuery([deepcopy(value) for value in self.records.values()], max_item_count or 1, [])

    def delete_item(self, item, partition_key):
        self.records.pop(item)
        self.deleted.append(item)


class FakeApprovals:
    def __init__(self, approvals):
        self.approvals = {approval["id"]: dict(approval) for approval in approvals}
        self.deleted = []

    def query_items(self, query, parameters=None, enable_cross_partition_query=False, max_item_count=None):
        wanted = {parameter["name"]: parameter["value"] for parameter in parameters or []}["@request_type"]
        items = [deepcopy(value) for value in self.approvals.values() if value["request_type"] == wanted]
        return PagedQuery(items, max_item_count or 1, [])

    def delete_item(self, item, partition_key):
        assert self.approvals[item]["group_id"] == partition_key
        self.approvals.pop(item)
        self.deleted.append(item)


class FakeStores:
    """The cleanup's storage seam. It offers no way to delete a document, file or chunk."""

    def __init__(self, scopes, screening, approvals, *, sources, private_sources, chunks):
        self.scopes, self.screening, self.approvals = scopes, screening, approvals
        self.sources, self.private_sources, self.chunks = sources, private_sources, chunks
        self.restored, self.artifacts_deleted, self.reprojected = [], [], []
        self.indexed, self.notifications_deleted = [], []

    def document_container(self, scope):
        return self.scopes.get(scope)

    def screening_container(self):
        return self.screening

    def approvals_container(self):
        return self.approvals

    def source_exists(self, document):
        return document["id"] in self.sources or bool(document.get("blob_path_mode") == release_cleanup.RELEASED_SOURCE_PATH_MODE)

    def read_private_source(self, scan, subject):
        return self.private_sources.get((scan or {}).get("source_ref"))

    def write_released_source(self, document, content):
        self.restored.append((document["id"], content))
        self.sources.add(document["id"])
        return {
            "blob_container": "user-documents", "blob_path": f"scope/{document['id']}/released/file",
            "blob_path_mode": release_cleanup.RELEASED_SOURCE_PATH_MODE, "source_file_available": True,
        }

    def delete_scan_artifacts(self, subject, scan_id):
        self.artifacts_deleted.append(scan_id)
        return 2

    def count_chunks(self, document):
        return self.chunks.get(document["id"], 0)

    def reproject_search_fields(self, document):
        self.reprojected.append(document["id"])

    def sync_access_index(self, document):
        self.indexed.append(document["id"])

    def delete_review_notifications(self, approval_id):
        self.notifications_deleted.append(approval_id)


def held_marker(scan_id, state="pending_review"):
    return {
        "schema_version": 1, "state": state, "scan_id": scan_id, "source_revision": "1",
        "content_fingerprint": None, "review_required": True, "review_id": scan_id,
        "finding_count": 2, "generation": 3, "updated_at": "2026-11-20T10:00:00+00:00",
    }


def held_upload():
    """The shape of the failing beta turn's source: a personal upload held for review."""
    return {
        "id": "doc-held", "user_id": "user-1", "version": 1, "file_name": "brief.pdf",
        "status": "Content review required", "percentage_complete": 0,
        SCREENING_FIELD: held_marker("scan-held"),
    }


def withheld():
    return patch.object(contracts, "CONTENT_SCREENING_AVAILABLE", False)


class AccessHarness:
    """The real access layer over fake Cosmos; screening's storage and settings are tripwires."""

    def __init__(self, documents):
        self.personal = FakeDocuments(documents)
        self.app = Flask(__name__)
        self.config = module(
            "config",
            cosmos_user_documents_container=self.personal,
            cosmos_group_documents_container=FakeDocuments(),
            cosmos_public_documents_container=FakeDocuments(),
            cosmos_content_screening_container=Tripwire("cosmos_content_screening_container"),
            CLIENTS=Tripwire("CLIENTS"),
        )
        self.modules = {
            "config": self.config,
            "functions_authentication": module("functions_authentication", get_current_user_id=lambda: "user-1"),
            "agent_execution_context": module("agent_execution_context", execution_user_id=lambda: None),
            "functions_group": module("functions_group", assert_group_role=Tripwire("assert_group_role")),
            "functions_public_workspaces": module("functions_public_workspaces", find_public_workspace_by_id=lambda _id: None),
            "functions_settings": Tripwire("functions_settings"),
            "content_screening.storage": Tripwire("content_screening.storage"),
            "functions_document_origin": module("functions_document_origin", document_origin_kind=lambda _doc: None),
            "functions_document_locations": module(
                "functions_document_locations",
                get_document_blob_storage_info=lambda document, **_kwargs: (
                    document.get("blob_container"), document.get("blob_path"),
                ),
            ),
        }

    def __enter__(self):
        self._patch = patch.dict(sys.modules, self.modules)
        self._patch.start()
        return self

    def __exit__(self, *exc_info):
        self._patch.stop()
        return False

    def chat_turn(self, document_id, evidence_provenance):
        """Every access step a classic chat turn takes for a workspace source, then a guarded model call."""
        with self.app.test_request_context("/api/chat/stream"):
            document = access.assert_document_available(document_id, "user-1", purpose="chat")
            results = access.filter_available_results(
                [{"document_id": document_id, "user_id": "user-1", "chunk_text": "Quarterly brief text"}],
                "user-1",
            )
            assert len(results) == 1, "The search filter removed the document."
            access.assert_evidence_available(
                [{"document_id": document_id, access.PROVENANCE_FIELD: evidence_provenance}], "user-1",
            )
            access.assert_current_request_sources_available("user-1")

            class ChatService:
                async def _inner_get_chat_message_contents(self, *args, **kwargs):
                    return ["assistant reply"]

            service_instance = access.guard_chat_service(ChatService())
            reply = asyncio.run(service_instance._inner_get_chat_message_contents())
            payload = access.public_document_payload(document)
            return document, reply, payload


def stale_provenance(document):
    """Evidence saved before the release carries the old screening generation."""
    return {
        "document_id": document["id"], "scope_type": "personal", "scope_id": "user-1",
        "source_revision": "1", "generation": hash_payload(document[SCREENING_FIELD]),
    }


def test_failing_turn_shape_held_by_screening_when_active():
    """With screening active the same shape reproduces the beta failure."""
    document = held_upload()
    with AccessHarness([document]) as harness, patch.object(contracts, "CONTENT_SCREENING_AVAILABLE", True):
        with harness.app.test_request_context("/api/chat/stream"):
            try:
                access.assert_document_available("doc-held", "user-1", purpose="chat")
            except DocumentHeldError:
                return
    raise AssertionError("The held document should fail the turn while screening is active.")


def test_failing_turn_completes_while_withheld_before_and_after_cleanup():
    document = held_upload()
    provenance = stale_provenance(document)
    with withheld(), AccessHarness([document]) as harness:
        released, reply, payload = harness.chat_turn("doc-held", provenance)
        assert reply == ["assistant reply"]
        assert SCREENING_FIELD not in payload and payload["status"] == "Content review required"

        screening = FakeScreeningContainer([{
            "id": "scan-held", "partition_key": "scan-held", "kind": "scan",
            "subject": {"scope_type": "personal", "scope_id": "user-1", "document_id": "doc-held", "source_revision": "1"},
            "source_ref": "source-held",
        }])
        stores = FakeStores(
            {"personal": harness.personal}, screening, FakeApprovals([]),
            sources=set(), private_sources={"source-held": b"%PDF original"}, chunks={},
        )
        counts = release_cleanup.run_release_cleanup(stores)
        stored = harness.personal.documents["doc-held"]
        assert SCREENING_FIELD not in stored
        assert stored["status"] == release_cleanup.UNPROCESSED_STATUS
        assert stores.restored == [("doc-held", b"%PDF original")]
        assert counts["documents_released"] == 1 and counts["sources_restored"] == 1

        released, reply, payload = harness.chat_turn("doc-held", provenance)
        assert reply == ["assistant reply"] and SCREENING_FIELD not in released


def build_cleanup_world():
    personal = FakeDocuments([
        held_upload(),
        {"id": "doc-scanned", "user_id": "user-1", "version": 2, "file_name": "plan.docx",
         "status": "Content screening pending", "shared_user_ids": ["user-2,approved"],
         SCREENING_FIELD: held_marker("scan-scanned", "pending_scan")},
        {"id": "doc-cleared", "user_id": "user-1", "version": 1, "file_name": "notes.txt",
         "status": "Processing complete", SCREENING_FIELD: held_marker("scan-cleared", "cleared")},
        {"id": "doc-plain", "user_id": "user-1", "version": 1, "file_name": "plain.txt", "status": "Processing complete"},
    ], conflicts={"doc-scanned"})
    group = FakeDocuments([
        {"id": "doc-group", "group_id": "group-1", "user_id": "user-3", "version": 1, "file_name": "g.pdf",
         "status": "Content review in progress", SCREENING_FIELD: held_marker("scan-group", "rejected")},
    ])
    public = FakeDocuments([
        {"id": "doc-public", "public_workspace_id": "pw-1", "user_id": "user-4", "version": 1, "file_name": "p.pdf",
         "status": "Deleting screened document", SCREENING_FIELD: held_marker("scan-public", "deleting")},
    ])
    screening = FakeScreeningContainer([
        {"id": "scan-held", "partition_key": "scan-held", "kind": "scan", "source_ref": "source-held",
         "subject": {"scope_type": "personal", "scope_id": "user-1", "document_id": "doc-held", "source_revision": "1"}},
        {"id": "scan-scanned", "partition_key": "scan-scanned", "kind": "scan",
         "subject": {"scope_type": "personal", "scope_id": "user-1", "document_id": "doc-scanned", "source_revision": "2"}},
        {"id": "job-1", "partition_key": "jobs", "kind": "job"},
        {"id": "work-1", "partition_key": "jobs", "kind": "work_item"},
        {"id": "policy-global", "partition_key": "global", "kind": "policy"},
    ])
    approvals = FakeApprovals([
        {"id": "content-screening-a", "group_id": "personal:user-1", "request_type": "content_screening_review"},
        {"id": "content-screening-b", "group_id": "group:group-1", "request_type": "content_screening_review"},
        {"id": "group-delete-1", "group_id": "group-1", "request_type": "delete_group"},
    ])
    stores = FakeStores(
        {"personal": personal, "group": group, "public": public}, screening, approvals,
        sources={"doc-scanned", "doc-cleared", "doc-group", "doc-public"},
        private_sources={"source-held": b"original bytes"},
        chunks={"doc-scanned": 7, "doc-cleared": 3, "doc-group": 2, "doc-public": 4},
    )
    return stores


def test_cleanup_releases_in_batches_and_deletes_nothing_it_must_keep():
    stores = build_cleanup_world()
    personal = stores.scopes["personal"]
    before_ids = {scope: set(container.documents) for scope, container in stores.scopes.items()}
    with withheld(), patch.object(release_cleanup, "BATCH_SIZE", 2):
        counts = release_cleanup.run_release_cleanup(stores)

    # Batches of two, and the record that changed mid-release was re-read and released.
    assert personal.page_sizes == [2, 1]
    for scope, container in stores.scopes.items():
        assert set(container.documents) == before_ids[scope], "A document was deleted."
        assert all(SCREENING_FIELD not in document for document in container.documents.values())
    assert counts["documents_released"] == 5
    assert counts["held_released"] == 4 and counts["cleared_released"] == 1
    assert counts["sources_restored"] == 1 and counts["unprocessed"] == 1

    held_with_chunks = personal.documents["doc-scanned"]
    assert held_with_chunks["status"] == "Processing complete" and held_with_chunks["num_chunks"] == 7
    assert held_with_chunks["shared_user_ids"] == ["user-2,approved"]
    assert personal.documents["doc-cleared"]["status"] == "Processing complete"
    assert "doc-plain" not in personal.replaced
    # A hold kept access lists and metadata off the chunks: they are projected again.
    assert sorted(stores.reprojected) == ["doc-cleared", "doc-group", "doc-public", "doc-scanned"]

    # The queue and screening's own container are empty; other approvals stay.
    assert stores.screening.records == {}
    assert sorted(stores.artifacts_deleted) == ["scan-held", "scan-scanned"]
    assert set(stores.approvals.approvals) == {"group-delete-1"}
    assert sorted(stores.notifications_deleted) == ["content-screening-a", "content-screening-b"]
    assert counts["review_approvals_deleted"] == 2 and counts["screening_records_deleted"] == 5


def test_sanitized_release_never_exposes_the_original_excel_metadata():
    """A sanitized release serves a clean copy; the original's metadata stays hidden, then is removed."""
    original = {"format": "xlsx", "comments": [{"text": "original-private-canary"}],
                "inventory_storage": {"source_sha256": "a" * 64}}
    marker = dict(held_marker("scan-clean", "cleared"), sanitized=True,
                  active_blob={"container": "user-documents", "path": "user-1/doc-xlsx/book.xlsx",
                               "etag": "etag-clean", "content_hash": "b" * 64})
    matching = dict(held_marker("scan-match", "cleared"),
                    active_blob={"container": "user-documents", "path": "user-1/doc-match/book.xlsx",
                                 "etag": "etag-match", "content_hash": "a" * 64})
    documents = FakeDocuments([
        {"id": "doc-xlsx", "user_id": "user-1", "version": 1, "file_name": "book.xlsx",
         "status": "Processing complete", "accessibility_metadata": deepcopy(original), SCREENING_FIELD: marker},
        {"id": "doc-match", "user_id": "user-1", "version": 1, "file_name": "match.xlsx",
         "status": "Processing complete", "accessibility_metadata": deepcopy(original), SCREENING_FIELD: matching},
    ])
    with withheld():
        # Before the cleanup, the record's own marker still hides the stale metadata.
        payload = access.public_document_payload(documents.documents["doc-xlsx"])
        assert "accessibility_metadata" not in payload
        assert payload["native_inspection_status"] == "requires_active_source_inspection"
        stores = FakeStores(
            {"personal": documents, "group": FakeDocuments(), "public": FakeDocuments()},
            FakeScreeningContainer([]), FakeApprovals([]),
            sources={"doc-xlsx", "doc-match"}, private_sources={}, chunks={"doc-xlsx": 2, "doc-match": 2},
        )
        counts = release_cleanup.run_release_cleanup(stores)
        released = documents.documents["doc-xlsx"]
        assert "accessibility_metadata" not in released and SCREENING_FIELD not in released
        assert released["native_inspection_status"] == "requires_active_source_inspection"
        assert "original-private-canary" not in str(access.public_document_payload(released))
        # Metadata that describes the served file is kept.
        assert documents.documents["doc-match"]["accessibility_metadata"] == original
    assert counts["excel_metadata_cleared"] == 1


def test_cleanup_is_idempotent():
    stores = build_cleanup_world()
    with withheld():
        release_cleanup.run_release_cleanup(stores)
        snapshot = {scope: deepcopy(container.documents) for scope, container in stores.scopes.items()}
        second = release_cleanup.run_release_cleanup(stores)
    assert all(value == 0 for value in second.values()), second
    assert {scope: container.documents for scope, container in stores.scopes.items()} == snapshot


def test_cleanup_records_completion_once_under_the_lock_then_never_runs_again():
    stores = build_cleanup_world()
    settings = {}
    locks = []
    writes = []

    def acquire(name, lease):
        locks.append((name, lease))
        return {"id": name}

    def write(updates):
        writes.append(updates)
        settings.update(updates)
        return True

    with withheld():
        result = release_cleanup.run_release_cleanup_once(
            acquire_lock=acquire, release_lock=lambda lock: locks.append(("released", lock["id"])),
            settings_reader=lambda: dict(settings), settings_writer=write, stores=stores,
        )
        assert result["status"] == "complete"
        assert writes == [{release_cleanup.CLEANUP_COMPLETED_SETTING: result["completed_at"]}]
        assert locks == [(release_cleanup.LOCK_NAME, release_cleanup.LOCK_LEASE_SECONDS), ("released", release_cleanup.LOCK_NAME)]

        # After completion nothing touches screening's storage, not even the lock.
        again = release_cleanup.run_release_cleanup_once(
            acquire_lock=Tripwire("acquire_lock"), release_lock=Tripwire("release_lock"),
            settings_reader=lambda: dict(settings), settings_writer=Tripwire("settings_writer"),
            stores=Tripwire("stores"),
        )
        assert again == {"status": "not_due"}


def test_cleanup_waits_for_another_workers_lock():
    with withheld():
        result = release_cleanup.run_release_cleanup_once(
            acquire_lock=lambda name, lease: None, release_lock=Tripwire("release_lock"),
            settings_reader=lambda: {}, settings_writer=Tripwire("settings_writer"), stores=Tripwire("stores"),
        )
    assert result == {"status": "locked"}


def test_cleanup_never_runs_while_screening_is_active():
    with patch.object(contracts, "CONTENT_SCREENING_AVAILABLE", True):
        assert release_cleanup.run_release_cleanup_once(
            acquire_lock=Tripwire("acquire_lock"), release_lock=Tripwire("release_lock"),
            settings_reader=lambda: {}, stores=Tripwire("stores"),
        ) == {"status": "not_due"}


def test_search_filter_and_blob_reads_ignore_old_markers_without_screening_storage():
    cleared = {
        "id": "doc-cleared", "user_id": "user-1", "version": 1, "file_name": "notes.txt",
        "blob_container": "user-documents", "blob_path": "user-1/notes.txt",
        SCREENING_FIELD: {**held_marker("scan-cleared", "cleared"), "canonical_ref": {"name": "units"},
                          "active_blob": {"container": "content-screening", "path": "private"}},
    }
    with withheld(), AccessHarness([cleared]):
        kept = access.filter_available_results(
            [{"document_id": "doc-cleared", "user_id": "user-1", "chunk_text": "anything", "title": "kept"}],
            "user-1", cached=True,
        )
        assert kept[0]["title"] == "kept" and kept[0][access.PROVENANCE_FIELD]["generation"] is None
        document, container, path = access.get_available_blob_reference("doc-cleared", "user-1")
        assert (container, path) == ("user-documents", "user-1/notes.txt")


def test_upload_settings_and_chat_checks_make_no_screening_calls():
    stores = {
        "functions_settings": Tripwire("functions_settings"),
        "functions_documents": Tripwire("functions_documents"),
        "config": Tripwire("config"),
        "content_screening.jobs": Tripwire("content_screening.jobs"),
        "content_screening.storage": Tripwire("content_screening.storage"),
    }
    with withheld(), patch.dict(sys.modules, stores):
        assert document_scans.prepare_document_upload("doc-held", "user-1", "upload.tmp", "brief.pdf") is None
        assert service.document_requires_screening(held_upload(), {"enable_content_screening": True}) is False
        assert service.initial_document_marker({"id": "new", "user_id": "user-1"}, {"enable_content_screening": True}) is None
        try:
            repository.ScreeningRepository().container
        except ScreeningUnavailableError:
            pass
        else:
            raise AssertionError("The screening repository opened its container while withheld.")
        restored = repository.preserve_screening_on_transfer(held_upload(), operation="restore")
        assert SCREENING_FIELD not in restored and restored["file_name"] == "brief.pdf"
        # Deleting an ordinary (non-Excel) document with an old marker reads no screening state.
        service.prepare_document_deletion(held_upload(), "user-1", storage=Tripwire("ScreeningStorage"))

    import functions_chat_content_checks as chat_checks

    with withheld():
        scanners = chat_checks.enabled_chat_scanners({
            "enable_content_screening": True, "enable_content_screening_chat_input": True,
            "enable_content_safety": True,
        }, "chat_input")
    assert scanners == ["content_safety"]


def _load_functions(path, names, namespace):
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert {node.name for node in nodes} == set(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def test_startup_runs_only_the_cleanup_and_stops_once_recorded():
    calls = []
    namespace = _load_functions(
        APP / "background_tasks.py",
        {"run_content_screening_scheduler_loop", "run_content_screening_release_cleanup_loop"},
        {
            "screening_active": contracts.screening_active,
            "check_due_scan_jobs_once": Tripwire("check_due_scan_jobs_once"),
            "run_release_cleanup_once": lambda **kwargs: calls.append(kwargs) or {"status": "not_due"},
            "acquire_distributed_task_lock": Tripwire("acquire_distributed_task_lock"),
            "release_distributed_task_lock": Tripwire("release_distributed_task_lock"),
            "catalog_scope": __import__("contextlib").nullcontext,
            "nullcontext": __import__("contextlib").nullcontext,
            "log_event": Tripwire("log_event"),
            "logging": __import__("logging"),
            "time": SimpleNamespace(sleep=Tripwire("sleep")),
        },
    )
    with withheld():
        assert namespace["run_content_screening_scheduler_loop"]() == {"status": "not_due"}
    assert len(calls) == 1


def test_screening_container_is_not_created_while_withheld():
    tree = ast.parse((APP / "config.py").read_text(encoding="utf-8-sig"))
    nodes = [
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(getattr(target, "id", "").startswith("cosmos_content_screening_container") for target in node.targets)
    ]
    assert len(nodes) == 2
    created = []
    database = SimpleNamespace(create_container_if_not_exists=lambda **kwargs: created.append(kwargs) or "container")

    def run():
        namespace = {"cosmos_database": database, "PartitionKey": lambda path: path, "screening_active": contracts.screening_active}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "config.py", "exec"), namespace)
        return namespace["cosmos_content_screening_container"]

    with withheld():
        assert run() is None and created == []
    with patch.object(contracts, "CONTENT_SCREENING_AVAILABLE", True):
        assert run() == "container" and created[0]["id"] == "content_screening"


def _load_route(filename, name):
    spec = importlib.util.spec_from_file_location(name, APP / filename)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_content_review_routes_answer_not_available():
    passthrough = lambda function: function  # noqa: E731
    stubs = {
        "functions_authentication": module(
            "functions_authentication", login_required=passthrough, user_required=passthrough,
            admin_required=passthrough, user_required_blueprint=lambda: (lambda: None),
            get_current_user_id=lambda: "user-1",
        ),
        "functions_settings": module(
            "functions_settings", get_settings=Tripwire("get_settings"), sanitize_settings_for_user=Tripwire("sanitize"),
            cosmos_settings_container=Tripwire("cosmos_settings_container"), update_settings=Tripwire("update_settings"),
            validate_content_screening_settings=Tripwire("validate_content_screening_settings"),
        ),
        "functions_appinsights": module("functions_appinsights", log_event=lambda *args, **kwargs: None),
        "swagger_wrapper": module("swagger_wrapper", swagger_route=lambda **kwargs: passthrough, get_auth_security=lambda: []),
        "content_screening.repository": module("content_screening.repository", get_repository=Tripwire("get_repository")),
        "content_screening.storage": Tripwire("content_screening.storage"),
        "content_screening.jobs": Tripwire("content_screening.jobs"),
        "content_screening.engine": Tripwire("content_screening.engine"),
    }
    with withheld(), patch.dict(sys.modules, stubs):
        backend = _load_route("route_backend_content_screening.py", "withheld_screening_backend")
        frontend = _load_route("route_frontend_content_screening.py", "withheld_screening_frontend")
        app = Flask(__name__)
        backend_bp, frontend_bp = Blueprint("backend_cs", __name__), Blueprint("frontend_cs", __name__)
        backend.register_route_backend_content_screening(backend_bp)
        frontend.register_route_frontend_content_screening(frontend_bp)
        app.register_blueprint(backend_bp)
        app.register_blueprint(frontend_bp)
        client = app.test_client()
        for path in (
            "/api/content-screening/configuration", "/api/content-screening/reviews",
            "/api/content-screening/status?scope_type=personal&scope_id=user-1&document_id=doc-held",
        ):
            response = client.get(path)
            assert response.status_code == 404, path
            assert response.get_json()["code"] == ScreeningUnavailableError.code
        response = client.post("/api/content-screening/scans", json={"document_ids": ["doc-held"]})
        assert response.status_code == 404
        page = client.get("/content-review")
        assert page.status_code == 404 and b"not available" in page.data


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
