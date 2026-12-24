#!/usr/bin/env python3
# test_orchestration_native_read_on_message_size.py
"""
Functional test for native read-on pages and the size of a published orchestration answer.
Version: 1.0.78
Implemented in: 1.0.78

Run 18, NASA-16: a native inventory of 119 records was read in 13 pages, and every page
carried the document's whole accessibility report again (metadata, styles, issues and the
document's audit facts). The answer that cited them was larger than 2 MB, Cosmos refused it,
and the answer was lost with no status code in the log.

This test ensures that:
1. A native report read with a cursor returns only the page being read and that page's audit
   facts. The report and the document's facts come once, with the first call. The facts of
   every page still merge into the same set as when each page repeated the report, and the
   answer step's contract sees the whole inventory.
2. An orchestrated answer whose tool citations hold more than 2 MB publishes under Cosmos's
   item limit: each full citation is stored apart from the message, and every reader rebuilds
   the citations whole.
3. A publication that fails removes the records it wrote and logs the Cosmos status code,
   sub-status and the message's size in bytes. A republished answer keeps no records its saved
   message no longer names.
"""

import ast
import hashlib
import importlib
import json
import logging
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.cosmos import exceptions

from test_orchestration_harness_execution import harness, initialized_application  # noqa: F401
from test_support.versioning import assert_app_version_at_least
from test_support.workspace_artifacts import workspace_artifact_names


APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
COSMOS_ITEM_LIMIT = 2 * 1024 * 1024
STORAGE_KEYS = ("artifact_id", "raw_payload_externalized")
# A sub-status the storage double reports, so the log can be checked for it.
DOUBLE_SUB_STATUS = 9999

SOURCE_BYTES = b"%PDF-1.7 synthetic native read-on fixture"
SOURCE_SHA256 = hashlib.sha256(SOURCE_BYTES).hexdigest()
STYLE_MARKER = "SyntheticReadOnSerif"
PROPERTIES = ("title", "author", "subject", "keywords", "creator", "producer", "language")
STRUCTURE_NODES = 100
ANNOTATIONS = 9
ISSUES = [
    {"code": "PDF_SYNTHETIC_FIRST", "severity": "low", "message": "First synthetic issue."},
    {"code": "PDF_SYNTHETIC_SECOND", "severity": "medium", "message": "Second synthetic issue."},
]
# Properties, the catalog, the tag tree, the annotations and the issues are the inventory.
TOTAL_RECORDS = len(PROPERTIES) + 1 + STRUCTURE_NODES + ANNOTATIONS + len(ISSUES)
PAGE_SIZE = 10


def synthetic_extraction(path):
    """What the PDF reader returns for a tagged document of 119 native records."""
    metadata = {
        "format": "pdf", "schema_version": "2.0", "source_sha256": SOURCE_SHA256,
        "native_inspection_status": "complete", "is_tagged": True, "has_struct_tree": True,
        "native_properties": {
            name: {"state": "present_value", "value": f"Synthetic {name}"} for name in PROPERTIES
        },
        "native_catalog": {"marked": True, "display_doc_title": True},
        "semantic_tag_tree": [
            {
                "node_id": f"pdf:structure:{index}", "page_number": 1 + index // 10, "tag": "P",
                "content_refs": [], "bound_text": {"state": "present_value", "value": f"Paragraph {index}"},
            }
            for index in range(STRUCTURE_NODES)
        ],
        "style_inventory": {
            "body_font": STYLE_MARKER, "body_size_pt": 11, "font_count": 1,
            "fonts": [{"name": STYLE_MARKER, "chars": 4096}], "coverage": "complete",
        },
        "issues": deepcopy(ISSUES),
    }
    details = {1: {"native_annotations": {"records": [
        {
            "kind": "annotation", "id": f"pdf:annotation:{index}", "page_number": 10,
            "object_ref": f"{40 + index} 0 R",
            "native_fields": {"contents": {"state": "present_value", "value": f"Reviewer note {index}"}},
        }
        for index in range(ANNOTATIONS)
    ]}}}
    return metadata, details


def payload_reader(monkeypatch):
    """The real report function, with the document store and source access doubled."""
    inspection = importlib.import_module("functions_native_document_inspection")
    audit = importlib.import_module("functions_native_audit")
    evidence = importlib.import_module("native_document_evidence")
    monkeypatch.setattr(inspection, "extract_pdf_accessibility_metadata", synthetic_extraction)
    document = {
        "id": "read-on-document", "version": 1, "file_name": "selected.pdf",
        "blob_path": "synthetic/selected.pdf", "source_file_available": True,
        "accessibility_metadata": {"format": "pdf", "schema_version": "2.0"},
    }
    state = SimpleNamespace(audits=[], repeated_audits=[])

    def build_native_audit(payload, **kwargs):
        # What a cursor page held before 1.0.78, when it repeated the document's facts.
        state.repeated_audits.append(audit.build_native_audit(deepcopy(payload), **{**kwargs, "document_facts": True}))
        built = audit.build_native_audit(payload, **kwargs)
        state.audits.append(built)
        return built

    namespace = {
        **workspace_artifact_names(),
        "PROVENANCE_FIELD": "provenance",
        "resolve_document_context": lambda **kwargs: {
            "document": deepcopy(document), "scope": "personal", "group_id": None, "public_workspace_id": None,
        },
        "assert_document_available": lambda current, **kwargs: current,
        "document_provenance": lambda current: {"id": current.get("id")},
        "assert_evidence_available": lambda evidence_value, user_id: None,
        "screening_access": SimpleNamespace(
            read_available_document_bytes=lambda current, **kwargs: (current, SOURCE_BYTES),
        ),
        "get_ordered_document_chunks": lambda **kwargs: [],
        "_coerce_positive_int": lambda value, default_value=1: (
            max(int(value), 1) if str(value).isdigit() else default_value
        ),
        "_serialize_document": lambda current, scope: {
            "id": current.get("id"), "file_name": current.get("file_name"), "version": current.get("version"),
        },
        "has_retained_native_source": inspection.has_retained_native_source,
        "inspect_native_document": inspection.inspect_native_document,
        "build_native_audit": build_native_audit,
        "validate_native_report_request": evidence.validate_native_report_request,
    }
    tree = ast.parse((APP_ROOT / "functions_search_service.py").read_text(encoding="utf-8"))
    functions = {"_normalize_accessibility_sections", "get_document_accessibility_payload"}
    assignments = {
        "ACCESSIBILITY_REPORT_SECTIONS", "ACCESSIBILITY_REPORT_STYLE_KEY", "ACCESSIBILITY_REPORT_ISSUES_KEY",
        "NATIVE_WORD_COMMENT_EXTENSIONS",
    }
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in functions or isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id in assignments for target in node.targets
        ):
            exec(compile(ast.Module(body=[node], type_ignores=[]), "functions_search_service.py", "exec"), namespace)
    state.read = lambda **kwargs: namespace["get_document_accessibility_payload"](
        "read-on-document", "user-1", native_section="all", native_page_size=PAGE_SIZE, **kwargs,
    )
    return state


def read_inventory(state):
    pages = [state.read()]
    while pages[-1]["native_inspection"]["page"]["has_more"]:
        pages.append(state.read(native_cursor=pages[-1]["native_inspection"]["page"]["next_cursor"]))
    return pages


def facts_by_id(audits):
    merged = {}
    for audit in audits:
        for fact in audit["facts"]:
            assert merged.setdefault(fact["id"], fact) == fact, "A fact changed between pages."
    return merged


def test_a_native_read_on_carries_the_report_once_plus_the_pages(monkeypatch):
    print("Testing a 119-record native read-on...")
    state = payload_reader(monkeypatch)
    pages = read_inventory(state)
    first, continuations = pages[0], pages[1:]
    inventory = [page["native_inspection"]["page"] for page in pages]

    assert TOTAL_RECORDS == 119
    assert len(pages) == 12 and inventory[0]["total_records"] == TOTAL_RECORDS
    assert sum(len(page["records"]) for page in inventory) == TOTAL_RECORDS
    # The report comes once, with the first call.
    assert first["sections"] == ["accessibility", "style", "issues"]
    assert first["style_inventory"]["body_font"] == STYLE_MARKER and first["issues"] == ISSUES
    assert first["accessibility_metadata"]["native_properties"]["title"]["value"] == "Synthetic title"
    assert "report_on_first_page" not in first
    for page in continuations:
        assert not {"accessibility_metadata", "style_inventory", "issues"} & set(page)
        assert page["sections"] == [] and page["report_on_first_page"] is True
        assert STYLE_MARKER not in json.dumps(page)
    assert sum(STYLE_MARKER in json.dumps(page) for page in pages) == 1

    # The document's facts are on the first page only; a cursor page holds its own records' facts.
    first_ids = {fact["id"] for fact in first["native_audit"]["facts"]}
    fields = {fact["field"] for page in continuations for fact in page["native_audit"]["facts"]}
    assert fields <= {"native_annotation", "contents", "coverage"}, fields
    assert all(not first_ids & {fact["id"] for fact in page["native_audit"]["facts"]} for page in continuations)

    # Merged by id, the pages hold the same facts as when every page repeated the report.
    assert len(state.audits) == len(state.repeated_audits) == len(pages)
    assert not any(audit["facts_omitted"] for audit in [*state.audits, *state.repeated_audits])
    merged = facts_by_id(page["native_audit"] for page in pages)
    assert merged == facts_by_id(state.repeated_audits)
    repeated_count = sum(len(audit["facts"]) for audit in state.repeated_audits)
    assert sum(len(page["native_audit"]["facts"]) for page in pages) < repeated_count / 5

    # The answer step's contract sees the whole inventory, read to its end.
    audit = importlib.import_module("functions_native_audit")
    contract = audit.native_audit_contract({"inspect": {"value": {
        "capability_id": "action_invoke",
        "citations": [
            {"function_name": "get_document_accessibility_report", "function_result": deepcopy(page)}
            for page in pages
        ],
    }}})
    assert {fact["id"]: fact for fact in contract["facts"]} == merged
    assert contract["inventory_coverage"] == [{
        "file_name": "selected.pdf", "section": "all", "returned_chain_complete": True,
        "inventory_complete": True, "total_records": TOTAL_RECORDS,
        "returned_records_from_start": TOTAL_RECORDS,
    }]
    assert not any("continuation" in limitation for limitation in contract["limitations"])
    print("Native read-on test passed!")


def test_a_cursor_read_without_the_report_sections_is_still_a_page_read(monkeypatch):
    state = payload_reader(monkeypatch)
    first = state.read(sections="style")
    assert first["sections"] == ["style"] and "native_audit" not in first
    page = state.read(sections="style", native_cursor=first["native_inspection"]["page"]["next_cursor"])
    assert page["native_inspection"]["page"]["start_record"] == PAGE_SIZE
    assert "style_inventory" not in page and page["report_on_first_page"] is True


# --- Publication ------------------------------------------------------------------------


def json_size(value):
    return len(json.dumps(value, ensure_ascii=False).encode("utf-8"))


def oversized_error(index=None):
    message = "Request size is too large (storage double)."
    headers = {"x-ms-substatus": str(DOUBLE_SUB_STATUS)}
    if index is None:
        return exceptions.CosmosHttpResponseError(status_code=413, message=message, sub_status=DOUBLE_SUB_STATUS)
    return exceptions.CosmosBatchOperationError(
        error_index=index, headers=headers, status_code=413, message=message,
        operation_responses=[{"statusCode": 424}, {"statusCode": 413}],
    )


def enforce_item_limit(container, monkeypatch):
    """Refuse, as Cosmos does, an item or a batch operation body over 2 MB."""
    save, batch = container._save, container.execute_item_batch

    def limited_save(body):
        if json_size(body) > COSMOS_ITEM_LIMIT:
            raise oversized_error()
        return save(body)

    def limited_batch(batch_operations, partition_key, **kwargs):
        for index, operation in enumerate(batch_operations):
            if any(isinstance(value, dict) and json_size(value) > COSMOS_ITEM_LIMIT for value in operation[1]):
                raise oversized_error(index)
        return batch(batch_operations, partition_key, **kwargs)

    monkeypatch.setattr(container, "_save", limited_save)
    monkeypatch.setattr(container, "execute_item_batch", limited_batch)


def native_sources(tag, count=13, size=170_000, large=420_000):
    """Native report citations of more than 2 MB together; the last one spans three chunks."""
    def citation(index, characters):
        return {
            "plugin_name": "document_search", "function_name": "get_document_accessibility_report",
            "function_arguments": {"document_id": f"{tag}-document", "native_cursor": f"{tag}-cursor-{index}"},
            "function_result": {
                "document": {"id": f"{tag}-document", "file_name": "selected.pdf"},
                "native_inspection": {"page": {
                    "start_record": index * 10,
                    "records": [{"id": f"{tag}:{index}:text", "text": (f"{tag} record {index} " * characters)[:characters]}],
                }},
            },
            "timestamp": "2026-12-07T10:00:00+00:00", "success": True,
        }
    sources = [citation(index, size) for index in range(count)]
    sources.append(citation(count, large))
    return sources


def without_storage_keys(citations):
    return [{key: value for key, value in citation.items() if key not in STORAGE_KEYS} for citation in citations]


def artifact_records(harness, message_id):
    return [
        item for item in harness.messages.items.values()
        if str(item.get("id") or "").startswith(f"{message_id}_artifact_")
    ]


def answer_document(harness, citations, content="The answer from the selected sources."):
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    return {
        "id": checkpoints.orchestration_answer_message_id(harness.run_id),
        "conversation_id": "conversation-1", "role": "assistant", "content": content,
        "timestamp": "2026-12-07T10:00:05+00:00", "agent_citations": deepcopy(citations),
        "metadata": {"orchestration": {"run_id": harness.run_id}},
    }


@pytest.fixture
def publication_log(monkeypatch):
    telemetry = importlib.import_module("functions_appinsights")
    logger = logging.getLogger("test.orchestration.publication.size")
    monkeypatch.setattr(telemetry, "get_appinsights_logger", lambda: logger)
    return logger


def test_an_answer_with_more_than_2_mb_of_citations_publishes_and_reads_back_whole(harness, monkeypatch):
    print("Testing an orchestrated answer with more than 2 MB of citations...")
    enforce_item_limit(harness.messages, monkeypatch)
    sources = native_sources("whole")
    assert json_size(sources) > COSMOS_ITEM_LIMIT
    with pytest.raises(exceptions.CosmosHttpResponseError) as refused:
        harness.messages.create_item({"id": "oversized", "conversation_id": "conversation-1", "agent_citations": sources})
    assert refused.value.status_code == 413
    original = harness.recovery.ExecutionLease.publish_message

    def publish_with_sources(lease, document):
        # The answer step's tool citations, as a native read-on of a large document returns them.
        if document.get("role") == "assistant":
            document["agent_citations"] = [*deepcopy(sources), *(document.get("agent_citations") or [])]
        return original(lease, document)

    monkeypatch.setattr(harness.recovery.ExecutionLease, "publish_message", publish_with_sources)
    harness.create(replies=["The answer from the selected sources."])
    list(harness.prepare().execute())
    assert harness.read()["status"] == "completed", harness.read().get("failure")

    answer_id = answer_document(harness, [])["id"]
    stored = next(message for message in harness.stored_assistant_messages() if message["id"] == answer_id)
    assert json_size(stored) < 64 * 1024
    assert all(citation["raw_payload_externalized"] is True for citation in stored["agent_citations"])
    records = artifact_records(harness, answer_id)
    assert len([record for record in records if record["role"] == "assistant_artifact"]) == len(sources)
    assert any(record["role"] == "assistant_artifact_chunk" for record in records)
    assert all(json_size(record) < COSMOS_ITEM_LIMIT for record in records)

    # Every reader rebuilds the citations whole: the conversation readers and the run's own.
    read_back = next(message for message in harness.assistant_messages() if message["id"] == answer_id)
    assert without_storage_keys(read_back["agent_citations"])[:len(sources)] == sources
    artifacts = importlib.import_module("functions_message_artifacts")
    assert artifacts.hydrate_stored_message_agent_citations(harness.messages, stored)[:len(sources)] == sources
    payloads = artifacts.build_message_artifact_payload_map(list(harness.messages.items.values()))
    assert [payloads[citation["artifact_id"]]["citation"] for citation in stored["agent_citations"]][:len(sources)] == sources
    print("Large answer publication test passed!")


def test_a_failed_publication_removes_its_records_and_logs_the_cosmos_status(harness, monkeypatch, caplog, publication_log):
    harness.create(replies=["unused"])
    _record, lease = harness.claim()
    lease.start()
    try:
        document = answer_document(harness, native_sources("failed"))
        assert json_size(document["agent_citations"]) > COSMOS_ITEM_LIMIT

        def refuse(batch_operations, partition_key, **kwargs):
            raise oversized_error(1)

        monkeypatch.setattr(harness.messages, "execute_item_batch", refuse)
        with caplog.at_level(logging.INFO, logger=publication_log.name), pytest.raises(exceptions.CosmosBatchOperationError):
            lease.publish_message(document)
    finally:
        lease.close(release=True)
    assert not artifact_records(harness, document["id"])
    with pytest.raises(exceptions.CosmosResourceNotFoundError):
        harness.messages.read_item(document["id"], "conversation-1")
    failures = [
        record for record in caplog.records
        if getattr(record, "sc_message", None) == "[ORCHESTRATION_RUNS] The answer could not be published."
    ]
    assert len(failures) == 1
    failure = failures[0]
    assert failure.sc_cosmos_status_code == 413 and failure.sc_cosmos_sub_status == DOUBLE_SUB_STATUS
    assert failure.sc_batch_error_index == 1 and failure.sc_batch_operation_status_code == 413
    assert failure.sc_exception_type == "CosmosBatchOperationError"
    assert failure.sc_failure_code == "answer_publication_failed"
    assert 0 < failure.sc_message_bytes < 64 * 1024
    assert failure.sc_artifact_record_count > len(native_sources("failed"))
    assert failure.sc_artifact_bytes > COSMOS_ITEM_LIMIT
    assert failure.sc_publication_attempt == 1
    # Codes and sizes only: never the message or its sources.
    assert "failed record" not in json.dumps({
        name: value for name, value in failure.__dict__.items() if name.startswith("sc_")
    }, default=str)


def test_a_republished_answer_keeps_only_the_records_it_names(harness, monkeypatch):
    enforce_item_limit(harness.messages, monkeypatch)
    harness.create(replies=["unused"])
    _record, lease = harness.claim()
    lease.start()
    try:
        first_sources, second_sources = native_sources("first", count=2), native_sources("second", count=3)
        lease.publish_message(answer_document(harness, first_sources))
        message_id = answer_document(harness, [])["id"]
        # A map in the answer that was edited keeps its versions beside its record, however large (#2276).
        edited = next(record["id"] for record in artifact_records(harness, message_id) if record["role"] == "assistant_artifact")
        for suffix, role, parent in (
            ("map_history", "assistant_artifact", message_id), ("map_v1", "assistant_artifact", message_id),
            ("map_v1_chunk_1", "assistant_artifact_chunk", f"{edited}_map_v1"),
        ):
            harness.messages.create_item({
                "id": f"{edited}_{suffix}", "conversation_id": "conversation-1", "role": role, "parent_message_id": parent,
                "artifact_kind": "map_history" if suffix == "map_history" else "map_version", "content": "{}", "metadata": {},
            })
        first_records = {record["id"] for record in artifact_records(harness, message_id)}
        assert {f"{edited}_map_history", f"{edited}_map_v1", f"{edited}_map_v1_chunk_1"} <= first_records
        # The same citations published again name the same records and write none.
        lease.publish_message(answer_document(harness, first_sources))
        assert {record["id"] for record in artifact_records(harness, message_id)} == first_records
        lease.publish_message(answer_document(harness, second_sources, content="A corrected answer."))
    finally:
        lease.close(release=True)
    remaining = {record["id"] for record in artifact_records(harness, message_id)}
    assert remaining and not remaining & first_records
    stored = harness.messages.read_item(message_id, "conversation-1")
    named = set(importlib.import_module("functions_message_artifacts").agent_citation_artifact_ids(stored))
    assert {record["id"] for record in artifact_records(harness, message_id) if record["role"] == "assistant_artifact"} == named
    read_back = next(message for message in harness.assistant_messages() if message["id"] == message_id)
    assert read_back["content"] == "A corrected answer."
    assert without_storage_keys(read_back["agent_citations"]) == second_sources


def test_version():
    assert_app_version_at_least("1.0.78")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
