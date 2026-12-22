#!/usr/bin/env python3
# test_knowledge_graph_measure_run.py
"""
Functional test for the knowledge graph measurement run.
Version: 1.0.340
Implemented in: 1.0.340

This test ensures that a measurement run records tokens, time, counts, size and cost per document
and for the run, keeps going after a document fails, stops when it is cancelled or when the model
can never answer, reuses a baseline's documents and ontology, only covers workspaces the admin can
read, and is served by admin-only routes that do not depend on the knowledge graph being on. The
model, the chunk reader, the tabular loader and Blob storage are stand-ins.
"""

import ast
import importlib.util
import io
import json
import sys
import types
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from unittest.mock import patch

import pytest
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
from flask import Blueprint, Flask, jsonify, request

APP_ROOT = Path(__file__).resolve().parents[1] / "application" / "single_app"
sys.path.insert(0, str(APP_ROOT))

import functions_knowledge_graph_measure as measure  # noqa: E402
from functions_knowledge_graph_extraction import KnowledgeGraphExtractionError  # noqa: E402


ROUTE_FILE = APP_ROOT / "route_backend_knowledge_graph_measure.py"
ONTOLOGY = {"entity_types": [{"name": "Person", "description": ""}],
            "relationship_types": [{"name": "knows", "description": ""}], "origin": "proposed"}
MODELS = [
    {"endpoint_id": "e1", "model_id": "m1", "provider": "aoai", "label": "Model one", "endpoint_name": "East"},
    {"endpoint_id": "e1", "model_id": "m2", "provider": "aoai", "label": "Model two", "endpoint_name": "East"},
]
DOCUMENTS = [
    {"id": "d1", "file_name": "a.docx", "num_chunks": 4, "number_of_pages": 4, "group_id": "g1"},
    {"id": "d2", "file_name": "b.pdf", "num_chunks": 2, "number_of_pages": 0, "group_id": "g1"},
    {"id": "d3", "file_name": "c.xlsx", "num_chunks": 1, "number_of_pages": 1, "group_id": "g1"},
]


class MemoryBlobService:
    """The parts of BlobServiceClient the run store uses; the container starts out missing."""

    def __init__(self):
        self.data, self.created = {}, False

    def _require_container(self):
        if not self.created:
            error = ResourceNotFoundError("missing container")
            error.error_code = "ContainerNotFound"
            raise error

    def get_blob_client(self, container, blob):
        assert container == measure.MEASURE_CONTAINER_NAME

        def upload(data, overwrite=False):
            self._require_container()
            self.data[blob] = bytes(data)

        def download():
            self._require_container()
            if blob not in self.data:
                raise ResourceNotFoundError("missing blob")
            return types.SimpleNamespace(readall=lambda: self.data[blob])

        return types.SimpleNamespace(
            upload_blob=upload, download_blob=download, exists=lambda: blob in self.data,
        )

    def get_container_client(self, container):
        assert container == measure.MEASURE_CONTAINER_NAME

        def create(**_kwargs):
            self.created = True

        def list_blobs(name_starts_with=""):
            self._require_container()
            return [types.SimpleNamespace(name=name) for name in sorted(self.data) if name.startswith(name_starts_with)]

        return types.SimpleNamespace(
            create_container=create, list_blobs=list_blobs, delete_blob=lambda name: self.data.pop(name),
        )


def _call(code=None, prompt=1000, completion=100):
    return {"code": code, "status": "failed" if code else "succeeded", "dropped_entities": 0,
            "dropped_relationships": 1, "token_usage": {"prompt_tokens": prompt, "completion_tokens": completion}}


def _extraction(codes=(None,)):
    calls = [_call(code) for code in codes]
    refs = [{"chunk_id": "c1", "page_number": 1}]
    return {
        "entities": [
            {"local_id": "g1-e1", "name": "Ada", "type": "Person", "description": "é", "source_refs": refs},
            {"local_id": "g2-e1", "name": "ADA", "type": "Person", "description": "", "source_refs": refs},
        ],
        "relationships": [{"source_local_id": "g1-e1", "target_local_id": "g2-e1", "type": "knows",
                           "description": "", "weight": 3, "source_refs": refs}],
        "token_usage": {"prompt_tokens": 1000 * len(calls), "completion_tokens": 100 * len(calls)},
        "calls": calls,
    }


def _service(blobs=None, *, extract=None, start=lambda work: work(), documents=DOCUMENTS, **overrides):
    seen = {"extract": [], "propose": [], "tokens": []}

    def default_extract(units, ontology, *, on_call, **kwargs):
        seen["extract"].append({"units": units, "ontology": ontology, **kwargs})
        result = extract(units) if extract else _extraction()
        for call in result["calls"]:
            on_call(call)
        return result

    def propose(samples, **kwargs):
        seen["propose"].append(samples)
        return {"ontology": ONTOLOGY, "call": _call()}

    collaborators = {
        "scope_name": lambda scope_type, scope_id, user_id: "Team" if (scope_id, user_id) == ("g1", "admin") else None,
        "list_documents": lambda *_scope: documents,
        "list_models": lambda _settings: MODELS,
        "load_units": lambda document_id, **_scope: [
            {"chunk_id": f"{document_id}_{n}", "page_number": n, "text": f"text {n}"} for n in (1, 2)
        ],
        "propose": propose, "extract": default_extract,
        "measure_tabular": lambda *_args: {"row_count": 10, "column_count": 3, "dataframe_bytes": 999},
        "log_tokens": lambda report, document, usage: seen["tokens"].append(
            (document and document["document_id"], usage["prompt_tokens"])),
        **overrides,
    }
    service = measure.KnowledgeGraphMeasureService(
        measure.MeasureRunStore(blobs if blobs is not None else MemoryBlobService()), {"setting": 1},
        tabular_extensions={"csv", "xlsx"}, start=start, **collaborators,
    )
    return service, seen


def _request(**changes):
    return {"scope_type": "group", "scope_id": "g1", "model_selection": {"endpoint_id": "e1", "model_id": "m1"},
            "pricing": {"input_per_million": 2, "output_per_million": 10}, **changes}


def _run(service, **changes):
    started = service.start_run(_request(**changes), "admin")
    return service.get_run(started["run_id"], "admin")


def test_a_run_reports_each_document_and_the_totals():
    blobs = MemoryBlobService()
    service, seen = _service(blobs)
    report = _run(service)

    assert report["status"] == "succeeded" and report["finished_at"]
    assert report["ontology"] == ONTOLOGY and len(seen["propose"]) == 1
    assert report["progress"] == {
        "completed": 3, "total": 3, "current_document_id": None, "current_calls_completed": 0,
    }
    records = {item["document_id"]: item for item in report["documents"]}
    first = records["d1"]
    assert (first["entity_count"], first["distinct_entity_count"], first["relationship_count"]) == (2, 1, 1)
    assert first["token_usage"] == {"prompt_tokens": 1000, "completion_tokens": 100}
    assert first["cost"] == pytest.approx(0.003)
    assert (first["page_count"], records["d2"]["page_count"]) == (4, 2), "chunk pages stand in for a missing page count"
    stored = service.get_extraction(report["run_id"], "d1", "admin")
    raw = json.dumps({key: stored[key] for key in ("entities", "relationships")}, ensure_ascii=False)
    assert first["extraction_bytes"] == len(raw.encode("utf-8"))
    assert stored["text_units"][0] == {"chunk_id": "d1_1", "page_number": 1}
    assert "text 1" not in json.dumps(stored), "a run does not store another copy of the document's text"

    table = records["d3"]
    assert table["kind"] == "tabular" and table["tabular"]["row_count"] == 10
    assert len(seen["extract"]) == 2, "no model call is made for a tabular file"

    totals = report["totals"]
    assert totals["token_usage"] == {"prompt_tokens": 2000, "completion_tokens": 200}
    assert totals["cost"] == pytest.approx(0.006)
    assert totals["averages"]["cost_per_document"] == pytest.approx(0.003)
    assert totals["averages"]["cost_per_page"] == pytest.approx(0.001)
    assert totals["averages"]["cost_per_1000_documents"] == pytest.approx(3)
    assert seen["tokens"] == [(None, 1000), ("d1", 1000), ("d2", 1000)]
    assert seen["extract"][0]["unit_size"] == measure.DEFAULT_UNIT_SIZE


def test_cost_is_empty_without_prices_and_bad_prices_are_refused():
    service, _ = _service()
    report = _run(service, pricing=None)
    assert report["totals"]["cost"] is None and report["totals"]["averages"]["cost_per_page"] is None
    for price in (-1, "2", None, True, float("nan")):
        with pytest.raises(measure.MeasureRequestError):
            service.start_run(_request(pricing={"input_per_million": price, "output_per_million": 1}), "admin")


def test_a_failing_document_is_recorded_and_left_out_of_the_averages():
    replies = [_extraction((None, "truncated")), _extraction()]
    service, _ = _service(extract=lambda _units: replies.pop(0))
    report = _run(service)
    first, second = report["documents"][:2]
    assert report["status"] == "succeeded"
    assert (first["status"], first["failed_call_count"], first["failure_codes"]) == ("partial", 1, {"truncated": 1})
    totals = report["totals"]
    assert totals["failed_call_rate"] == pytest.approx(1 / 3)
    assert totals["token_usage"]["prompt_tokens"] == 3000, "tokens of a partial document are still spent"
    assert totals["averages"]["document_count"] == 1
    assert totals["averages"]["prompt_tokens_per_document"] == 1000

    def unreadable(document_id, **_scope):
        if document_id == second["document_id"]:
            raise RuntimeError("search is unavailable")
        return [{"chunk_id": "c", "page_number": 1, "text": "text"}]

    service, _ = _service(load_units=unreadable, measure_tabular=lambda *_args: 1 / 0)
    report = _run(service)
    assert report["totals"]["failures_by_code"] == {"document_unreadable": 1, "tabular_unreadable": 1}
    assert report["totals"]["documents_by_status"] == {"succeeded": 1, "partial": 0, "failed": 2}


def test_a_model_that_can_never_answer_ends_the_run():
    service, seen = _service(extract=lambda _units: _extraction(("structured_output_rejected",)))
    report = _run(service)
    assert (report["status"], report["error_code"]) == ("failed", "structured_output_rejected")
    assert len(seen["extract"]) == 1 and len(report["documents"]) == 1

    def refuse(_samples, **_kwargs):
        raise KnowledgeGraphExtractionError("model_unavailable")

    service, _ = _service(propose=refuse)
    report = _run(service)
    assert report["error_code"] == "model_unavailable"


def test_a_cancelled_run_stops_and_can_then_be_deleted():
    blobs, held = MemoryBlobService(), []
    service, seen = _service(blobs, start=held.append)
    run_id = service.start_run(_request(), "admin")["run_id"]
    with pytest.raises(measure.MeasureRequestError) as busy:
        service.start_run(_request(), "admin")
    assert busy.value.status_code == 409
    with pytest.raises(measure.MeasureRequestError):
        service.delete_run(run_id, "admin")
    service.cancel_run(run_id, "admin")
    held[0]()
    assert service.get_run(run_id, "admin")["status"] == "cancelled" and seen["extract"] == []
    service.delete_run(run_id, "admin")
    assert blobs.data == {} and service.list_runs("admin") == []


def test_a_run_whose_process_ended_shows_as_stalled_and_blocks_nothing():
    service, _ = _service(start=lambda _work: None)
    report = service.start_run(_request(), "admin")
    report["updated_at"] = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    service.store.save_report(report)
    assert service.get_run(report["run_id"], "admin")["status"] == "stalled"
    service.start_run(_request(), "admin")


def test_a_baseline_gives_later_runs_the_same_documents_and_ontology():
    service, seen = _service()
    baseline = _run(service)
    report = _run(service, baseline_run_id=baseline["run_id"], model_selection={"endpoint_id": "e1", "model_id": "m2"},
                  unit_size=8)
    assert [item["document_id"] for item in report["documents"]] == ["d1", "d2"], "tables do not depend on the model"
    assert report["ontology"] == baseline["ontology"] and len(seen["propose"]) == 1
    assert (report["model"]["model_id"], report["unit_size"]) == ("m2", 8)


def test_only_a_workspace_the_admin_can_read_is_measured_or_shown():
    service, _ = _service()
    report = _run(service)
    for user_id, action in (
        ("other", lambda: service.start_run(_request(), "other")),
        ("other", lambda: service.get_run(report["run_id"], "other")),
        ("other", lambda: service.get_extraction(report["run_id"], "d1", "other")),
        ("other", lambda: service.delete_run(report["run_id"], "other")),
        ("admin", lambda: service.get_run("../report", "admin")),
        ("admin", lambda: service.get_extraction(report["run_id"], "../../report", "admin")),
    ):
        with pytest.raises(measure.MeasureRequestError) as refused:
            action()
        assert refused.value.status_code == 404
    assert service.list_runs("other") == [] and len(service.list_runs("admin")) == 1
    assert measure.get_readable_scope_name("personal", "someone", "admin") is None
    assert measure.get_readable_scope_name("personal", "admin", "admin") == "Personal workspace"


def test_requests_are_checked_before_a_run_starts():
    service, seen = _service()
    for changes in (
        {"scope_type": "team"}, {"scope_id": ""}, {"model_selection": {"endpoint_id": "e1", "model_id": "other"}},
        {"unit_size": 0}, {"unit_size": "4"}, {"document_limit": 1000}, {"document_ids": ["missing"]},
        {"document_ids": "d1"}, {"document_ids": []},
    ):
        with pytest.raises(measure.MeasureRequestError):
            service.start_run(_request(**changes), "admin")
    assert service.list_runs("admin") == [] and seen["propose"] == []


def test_the_document_choice_keeps_the_mix_of_file_types():
    documents = [{"id": f"p{n}", "file_name": f"{n}.pdf"} for n in range(5)] + [
        {"id": "w", "file_name": "one.docx"}, {"id": "x", "file_name": "one.xlsx"},
    ]
    assert [item["id"] for item in measure.choose_documents(documents, 4)] == ["w", "p0", "x", "p1"]
    assert len(measure.choose_documents(documents, 50)) == 7


def _workbook_bytes():
    from openpyxl import Workbook

    workbook = Workbook()
    people = workbook.active
    people.title = "People"
    people.append(["Name", "City", "Age"])
    for number in range(20):
        people.append([f"Person {number}", "Seattle", 30 + number])
    orders = workbook.create_sheet("Orders")
    orders.append(["Order", "Total"])
    orders.append(["A-1", 12])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


@pytest.mark.parametrize("file_name, data, expected", [
    ("people.csv", b"name,city\nAda,London\nGrace,Arlington\n", [(None, 2, 2)]),
    ("book.xlsx", None, [("People", 20, 3), ("Orders", 1, 2)]),
])
def test_a_tabular_file_is_loaded_with_the_real_loader(file_name, data, expected):
    """The tabular tools' own loader and workbook reader; only the download and its access check are stood in for."""
    from test_support.app_stubs import import_app_module

    plugin_module = import_app_module("semantic_kernel_plugins.tabular_processing_plugin")
    data = data or _workbook_bytes()
    seen = []

    class Plugin(plugin_module.TabularProcessingPlugin):
        def _assert_blob_screening_access(self, container_name, blob_name, *, purpose="native"):
            seen.append((self._screening_user_id, container_name, blob_name))
            return None, self._screening_user_id

        def _get_tabular_blob_version(self, container_name, blob_name, refresh=False):
            return {"blob_etag": "1"}

        def _download_tabular_blob_bytes(self, container_name, blob_name):
            self._blob_data_cache[(container_name, blob_name, "1")] = data
            return data

    locations = types.ModuleType("functions_document_locations")
    locations.get_document_blob_storage_info = lambda document, **_scope: ("group-documents", f"g1/{file_name}")
    loader = types.ModuleType("semantic_kernel_plugins.tabular_processing_plugin")
    loader.TabularProcessingPlugin = Plugin
    with patch.dict(sys.modules, {
        "functions_document_locations": locations, "semantic_kernel_plugins.tabular_processing_plugin": loader,
    }):
        result = measure.measure_tabular_file({"file_name": file_name}, "group", "g1", "admin")
    assert [(table["sheet_name"], table["row_count"], table["column_count"]) for table in result["tables"]] == expected
    assert result["row_count"] == sum(rows for _sheet, rows, _columns in expected)
    assert result["file_bytes"] == len(data) and result["dataframe_bytes"] > 0 and result["skipped_tables"] == []
    assert seen and set(seen) == {("admin", "group-documents", f"g1/{file_name}")}


def test_storage_failure_ends_the_run_without_raising():
    service, _ = _service()

    def refuse(*_args):
        raise HttpResponseError("storage is unavailable")

    service.store.save_extraction = refuse
    report = _run(service)
    assert (report["status"], report["error_code"]) == ("failed", "run_failed")


def _load_routes(service, roles):
    """The real registrar with stand-ins for sign-in and Swagger."""
    auth, swagger = types.ModuleType("functions_authentication"), types.ModuleType("swagger_wrapper")

    def admin_required(function):
        @wraps(function)
        def wrapped(*args, **kwargs):
            return function(*args, **kwargs) if "Admin" in roles else (jsonify(error="Forbidden"), 403)
        return wrapped

    auth.login_required = lambda function: function
    auth.admin_required = admin_required
    auth.get_current_user_id = lambda: request.headers.get("X-Test-User", "admin")
    swagger.swagger_route = lambda **_kwargs: lambda function: function
    swagger.get_auth_security = lambda: []
    spec = importlib.util.spec_from_file_location("_kg_measure_test_routes", ROUTE_FILE)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {"functions_authentication": auth, "swagger_wrapper": swagger}):
        spec.loader.exec_module(module)
    blueprint = Blueprint("kg_measure_test", __name__)
    module.register_route_backend_knowledge_graph_measure(blueprint, lambda: service)
    app = Flask(__name__)
    app.register_blueprint(blueprint)
    return app.test_client(), "/api/admin/knowledge-graph/measure"


def test_the_routes_start_show_and_download_a_run():
    service, _ = _service()
    client, root = _load_routes(service, ["Admin"])
    assert client.get(f"{root}/options").json["models"] == MODELS
    started = client.post(f"{root}/runs", json=_request())
    assert started.status_code == 202
    run_url = f"{root}/runs/{started.json['run_id']}"
    assert client.get(run_url).json["status"] == "succeeded"
    download = client.get(f"{run_url}/extractions/d1?download=1")
    assert download.json["document_id"] == "d1"
    assert download.headers["Content-Disposition"].startswith("attachment")
    assert download.headers["Cache-Control"] == "no-store"
    assert client.get(run_url, headers={"X-Test-User": "other"}).status_code == 404
    malformed = client.post(f"{root}/runs", data="nope")
    assert malformed.status_code == 400
    cancelled = client.post(f"{run_url}/cancel")
    assert cancelled.status_code == 409
    deleted = client.delete(run_url)
    assert deleted.json == {"deleted": True}
    assert client.get(f"{root}/runs").json == {"runs": []}

    refused, root = _load_routes(service, ["User"])
    assert refused.get(f"{root}/runs").status_code == 403


def test_every_route_is_documented_and_admin_only():
    source = ROUTE_FILE.read_text(encoding="utf-8")
    routes = [
        [ast.unparse(decorator) for decorator in node.decorator_list]
        for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef) and node.decorator_list
    ]
    assert len(routes) == 7
    for decorators in routes:
        assert decorators[0].startswith("bp.route(")
        assert decorators[1:] == ["swagger_route(security=get_auth_security())", "login_required", "admin_required"]
    for name in (ROUTE_FILE.name, "functions_knowledge_graph_measure.py", "functions_knowledge_graph_extraction.py"):
        assert "enable_knowledge_graph" not in (APP_ROOT / name).read_text(encoding="utf-8"), \
            "the measurement works with the feature off"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
