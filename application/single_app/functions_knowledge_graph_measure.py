# functions_knowledge_graph_measure.py
"""The knowledge graph measurement run (microsoft/simplechat#2239), an admin diagnostic.

A run reads documents a workspace already holds, asks one model for entities and relationships,
and records what that cost. It works whether or not the knowledge graph feature is on, and it
writes nothing the feature reads.

Everything a run produces is JSON in its own private Blob container, in the storage account that
Enhanced Citations uses:

    runs/{run_id}/report.json                      rewritten as the run goes, so it is the progress
    runs/{run_id}/extractions/{document_id}.json   the raw extraction, for hand review
    runs/{run_id}/cancel                           present once someone asked the run to stop

A run holds content from the workspace it read, so an administrator can only measure, open and
download runs over a workspace whose documents they can already read.
"""

import json
import logging
import math
import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from azure.core.exceptions import ResourceNotFoundError

from blob_container_readiness import write_blob_with_container_recovery
from functions_ai_connections import CHAT_CAPABILITY, supports_model_capability
from functions_appinsights import log_event
from functions_knowledge_graph_extraction import (
    CODE_NO_TEXT,
    DEFAULT_UNIT_SIZE,
    MAX_UNIT_SIZE,
    MODEL_WIDE_FAILURE_CODES,
    SCOPE_TYPES,
    KnowledgeGraphExtractionError,
    empty_token_usage,
    extract_from_text_units_detailed,
    load_document_text_units,
    propose_ontology_detailed,
)


MEASURE_CONTAINER_NAME = "knowledge-graph-measure"
REPORT_SCHEMA_VERSION = 1

DEFAULT_DOCUMENT_LIMIT = 30
MAX_DOCUMENT_LIMIT = 200
MAX_LISTED_RUNS = 50

ONTOLOGY_SAMPLE_DOCUMENTS = 12
ONTOLOGY_SAMPLE_UNITS = 3
ONTOLOGY_SAMPLE_CHARS = 3000

PROGRESS_WRITE_SECONDS = 15
# A run lives in one app process. A restart ends it without a final report, which shows as a
# report that stopped changing. One model call can take minutes, so the wait is generous.
STALLED_AFTER = timedelta(minutes=30)

STATUS_RUNNING = "running"
STATUS_SUCCEEDED = "succeeded"
STATUS_PARTIAL = "partial"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"
STATUS_STALLED = "stalled"

KIND_TEXT = "text"
KIND_TABULAR = "tabular"

CODE_DOCUMENT_UNREADABLE = "document_unreadable"
CODE_TABULAR_UNREADABLE = "tabular_unreadable"
CODE_RUN_FAILED = "run_failed"


class MeasureRequestError(ValueError):
    """A request that cannot be carried out; the message is safe to show."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.public_message = message
        self.status_code = status_code


class _RunCancelled(Exception):
    """Ends the work of a run whose cancel marker is present."""


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# Blob storage
# ---------------------------------------------------------------------------

class MeasureRunStore:
    """The run's JSON files in one private container, created on the first write."""

    def __init__(self, blob_service_client):
        self._service = blob_service_client

    def _blob(self, path):
        return self._service.get_blob_client(container=MEASURE_CONTAINER_NAME, blob=path)

    def _write(self, path, data):
        write_blob_with_container_recovery(
            self._service, MEASURE_CONTAINER_NAME,
            lambda: self._blob(path).upload_blob(data, overwrite=True),
            log=log_event,
        )

    def _read_json(self, path):
        try:
            return json.loads(self._blob(path).download_blob().readall())
        except ResourceNotFoundError:
            return None

    def _names(self, prefix):
        try:
            container = self._service.get_container_client(MEASURE_CONTAINER_NAME)
            return [blob.name for blob in container.list_blobs(name_starts_with=prefix)]
        except ResourceNotFoundError:
            return []

    def save_report(self, report):
        self._write(f"runs/{report['run_id']}/report.json", _to_json_bytes(report))

    def load_report(self, run_id):
        return self._read_json(f"runs/{run_id}/report.json")

    def save_extraction(self, run_id, document_id, extraction):
        self._write(f"runs/{run_id}/extractions/{document_id}.json", _to_json_bytes(extraction))

    def load_extraction(self, run_id, document_id):
        return self._read_json(f"runs/{run_id}/extractions/{document_id}.json")

    def request_cancel(self, run_id):
        self._write(f"runs/{run_id}/cancel", b"")

    def cancel_requested(self, run_id):
        return self._blob(f"runs/{run_id}/cancel").exists()

    def load_reports(self):
        reports = [
            self._read_json(name) for name in self._names("runs/") if name.endswith("/report.json")
        ]
        return sorted((report for report in reports if report), key=lambda report: report["started_at"], reverse=True)

    def delete_run(self, run_id):
        container = self._service.get_container_client(MEASURE_CONTAINER_NAME)
        # The report goes last, so an interrupted delete still shows a run to delete again.
        names = sorted(self._names(f"runs/{run_id}/"), key=lambda name: name.endswith("/report.json"))
        for name in names:
            container.delete_blob(name)


def _to_json_bytes(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


# ---------------------------------------------------------------------------
# What the run reads. Imported inside the functions: these modules load the app's configuration
# and clients, which the report and its arithmetic never need.
# ---------------------------------------------------------------------------

def _scope_arguments(scope_type, scope_id):
    return {
        "group_id": scope_id if scope_type == "group" else None,
        "public_workspace_id": scope_id if scope_type == "public" else None,
    }


def get_readable_scope_name(scope_type, scope_id, user_id):
    """Return the workspace's name when ``user_id`` can read its documents, else None."""
    if scope_type == "personal":
        return "Personal workspace" if scope_id == user_id else None
    if scope_type == "group":
        from functions_group import find_group_by_id, get_user_role_in_group

        group = find_group_by_id(scope_id)
        return str(group.get("name") or scope_id) if group and get_user_role_in_group(group, user_id) else None
    if scope_type == "public":
        from functions_public_workspaces import find_public_workspace_by_id

        workspace = find_public_workspace_by_id(scope_id)
        return str(workspace.get("name") or scope_id) if workspace else None
    return None


def list_scope_documents(scope_type, scope_id, user_id):
    """Return the current documents the workspace owns; documents shared into it are left out."""
    from functions_document_revisions import _query_accessible_documents, select_current_documents

    owner_field = {"personal": "user_id", "group": "group_id", "public": "public_workspace_id"}[scope_type]
    documents = _query_accessible_documents(user_id, **_scope_arguments(scope_type, scope_id))
    return [item for item in select_current_documents(documents) if item.get(owner_field) == scope_id]


def list_available_models(settings):
    """Return the chat models an admin has made available, as model selections with a label."""
    from functions_model_endpoint_types import resolve_model_endpoint_request_model
    from functions_settings import normalize_model_endpoints

    if not settings.get("enable_multi_model_endpoints", False):
        selected = (settings.get("gpt_model") or {}).get("selected") or []
        names = [str(item.get("deploymentName") or "") for item in selected if isinstance(item, dict)]
        return [
            {"endpoint_id": "", "model_id": name, "provider": "aoai", "label": name, "endpoint_name": ""}
            for name in names if name
        ]
    endpoints, _ = normalize_model_endpoints(settings.get("model_endpoints", []) or [])
    models = []
    for endpoint in endpoints:
        if not endpoint.get("enabled", True):
            continue
        provider = str(endpoint.get("provider") or "aoai").lower()
        for model in endpoint.get("models") or []:
            if not model.get("enabled", True) or not supports_model_capability(model, CHAT_CAPABILITY, provider):
                continue
            label = model.get("displayName") or model.get("modelName") or model.get("deploymentName")
            models.append({
                "endpoint_id": str(endpoint.get("id") or ""), "model_id": str(model.get("id") or ""),
                "provider": provider,
                "label": str(label or resolve_model_endpoint_request_model(endpoint, model)),
                "endpoint_name": str(endpoint.get("name") or ""),
            })
    return models


class ProcessMemorySampler:
    """Peak resident memory of this process while a block runs, or None where it cannot be read.

    Reads /proc, so it measures on the Linux containers the app is deployed in and costs the
    other requests nothing. The figure is the whole process: work done for other people at the
    same moment is in it, which is why a measurement is best run at a quiet time.
    """

    INTERVAL_SECONDS = 0.05

    def __init__(self):
        self.start_bytes = None
        self.peak_bytes = None
        self._stop = threading.Event()
        self._thread = None

    @staticmethod
    def _read():
        try:
            with open("/proc/self/statm", encoding="ascii") as handle:
                return int(handle.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, AttributeError, ValueError, IndexError):
            return None

    def _sample(self):
        while not self._stop.wait(self.INTERVAL_SECONDS):
            self.peak_bytes = max(self.peak_bytes, self._read() or 0)

    def __enter__(self):
        self.start_bytes = self.peak_bytes = self._read()
        if self.start_bytes is not None:
            self._thread = threading.Thread(target=self._sample, daemon=True, name="kg-measure-memory")
            self._thread.start()
        return self

    def __exit__(self, *_exc):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self.peak_bytes = max(self.peak_bytes, self._read() or 0)

    @property
    def growth_bytes(self):
        return None if self.start_bytes is None else self.peak_bytes - self.start_bytes


def measure_tabular_file(document, scope_type, scope_id, user_id):
    """Load every table of a tabular file with the tabular tools' own loader and record its size."""
    from functions_document_locations import get_document_blob_storage_info
    from semantic_kernel_plugins.tabular_processing_plugin import TabularProcessingPlugin

    container_name, blob_path = get_document_blob_storage_info(
        document, user_id=scope_id if scope_type == "personal" else user_id,
        **_scope_arguments(scope_type, scope_id),
    )
    plugin = TabularProcessingPlugin(authorized_user_id=user_id)
    tables, skipped, last_error = [], [], None
    with ProcessMemorySampler() as memory:
        metadata = plugin._get_workbook_metadata(container_name, blob_path)
        selectors = [
            {"sheet_name": table["sheet"], "table_id": table["id"]} for table in metadata.get("tables") or []
        ] if metadata.get("is_workbook") else [{}]
        for selector in selectors:
            try:
                frame = plugin._read_tabular_blob_to_dataframe(container_name, blob_path, **selector)
            except ValueError as error:
                # The loader asks a person to choose, for example when a header row is ambiguous.
                # The other tables are still measured, and this one is counted.
                skipped.append({**selector, "error_type": type(error).__name__})
                last_error = error
                continue
            tables.append({
                "sheet_name": selector.get("sheet_name"), "table_id": selector.get("table_id"),
                "row_count": int(frame.shape[0]), "column_count": int(frame.shape[1]),
                "dataframe_bytes": int(frame.memory_usage(deep=True).sum()),
            })
            del frame
    if last_error is not None and not tables:
        raise last_error
    return {
        "file_bytes": sum(len(data) for data in plugin._blob_data_cache.values()),
        "tables": tables, "skipped_tables": skipped,
        "row_count": sum(table["row_count"] for table in tables),
        "column_count": sum(table["column_count"] for table in tables),
        "dataframe_bytes": sum(table["dataframe_bytes"] for table in tables),
        "process_memory_start_bytes": memory.start_bytes,
        "process_memory_growth_bytes": memory.growth_bytes,
    }


def _log_document_tokens(report, document, usage):
    from functions_activity_logging import log_token_usage

    scope = report["scope"]
    log_token_usage(
        user_id=report["started_by"], token_type="chat",
        total_tokens=usage["prompt_tokens"] + usage["completion_tokens"],
        prompt_tokens=usage["prompt_tokens"], completion_tokens=usage["completion_tokens"],
        model=report["model"]["label"], workspace_type=scope["scope_type"],
        document_id=document["document_id"] if document else None,
        additional_context={"source": "knowledge_graph_measure", "run_id": report["run_id"]},
        **_scope_arguments(scope["scope_type"], scope["scope_id"]),
    )


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------

def _read_whole_number(data, key, default, maximum):
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise MeasureRequestError(f"{key} must be a whole number from 1 to {maximum}.")
    return value


def _read_pricing(value):
    """Return the prices the admin typed, or None. The app holds no price list of its own."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise MeasureRequestError("pricing must be an object.")
    prices = {}
    for key in ("input_per_million", "output_per_million"):
        price = value.get(key)
        if isinstance(price, bool) or not isinstance(price, (int, float)) or not math.isfinite(price) or price < 0:
            raise MeasureRequestError(f"pricing.{key} must be a number that is zero or more.")
        prices[key] = price
    return {**prices, "currency": str(value.get("currency") or "USD").strip()[:8]}


def _file_extension(document):
    name = str(document.get("file_name") or "")
    return name.rsplit(".", 1)[1].lower() if "." in name else ""


def choose_documents(documents, limit):
    """Pick up to ``limit`` documents, one file type at a time in turn, so the mix is kept."""
    by_extension = {}
    for document in sorted(documents, key=lambda item: (str(item.get("file_name") or "").lower(), item["id"])):
        by_extension.setdefault(_file_extension(document), []).append(document)
    chosen, queues = [], [by_extension[extension] for extension in sorted(by_extension)]
    while queues and len(chosen) < limit:
        for queue in queues:
            if len(chosen) < limit:
                chosen.append(queue.pop(0))
        queues = [queue for queue in queues if queue]
    return chosen


# ---------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------

def _cost(usage, pricing):
    if pricing is None:
        return None
    return (
        usage["prompt_tokens"] * pricing["input_per_million"]
        + usage["completion_tokens"] * pricing["output_per_million"]
    ) / 1_000_000


def _add_usage(total, usage):
    for key in total:
        total[key] += usage[key]


def summarize_run(report):
    """Return the run's totals and averages from its document records.

    Averages cover the text documents whose every call succeeded: a document that failed part of
    the way would make the model look cheaper than it is. Tokens spent on the others are still in
    the totals.
    """
    documents = report["documents"]
    text = [item for item in documents if item["kind"] == KIND_TEXT]
    complete = [item for item in text if item["status"] == STATUS_SUCCEEDED]
    usage, complete_usage = empty_token_usage(), empty_token_usage()
    for item in text:
        _add_usage(usage, item["token_usage"])
    for item in complete:
        _add_usage(complete_usage, item["token_usage"])
    pages = sum(item["page_count"] for item in complete)
    calls = sum(item["call_count"] for item in text)
    failed_calls = sum(item["failed_call_count"] for item in text)
    cost = _cost(complete_usage, report["pricing"])

    def average(key, count):
        return sum(item[key] for item in complete) / count if count else None

    failures = {}
    for item in documents:
        for code, count in item["failure_codes"].items():
            failures[code] = failures.get(code, 0) + count
    return {
        "document_count": len(documents),
        "documents_by_status": {
            status: sum(1 for item in documents if item["status"] == status)
            for status in (STATUS_SUCCEEDED, STATUS_PARTIAL, STATUS_FAILED)
        },
        "failures_by_code": failures,
        "call_count": calls, "failed_call_count": failed_calls,
        "failed_call_rate": failed_calls / calls if calls else None,
        "token_usage": usage,
        "entity_count": sum(item["entity_count"] for item in text),
        "distinct_entity_count": sum(item["distinct_entity_count"] for item in text),
        "relationship_count": sum(item["relationship_count"] for item in text),
        "extraction_bytes": sum(item["extraction_bytes"] for item in text),
        "elapsed_ms": sum(item["elapsed_ms"] for item in documents),
        "cost": _cost(usage, report["pricing"]),
        "averages": {
            "document_count": len(complete), "page_count": pages,
            "prompt_tokens_per_document": complete_usage["prompt_tokens"] / len(complete) if complete else None,
            "completion_tokens_per_document": (
                complete_usage["completion_tokens"] / len(complete) if complete else None
            ),
            "elapsed_ms_per_document": average("elapsed_ms", len(complete)),
            "elapsed_ms_per_page": average("elapsed_ms", pages),
            "entities_per_document": average("entity_count", len(complete)),
            "relationships_per_document": average("relationship_count", len(complete)),
            "extraction_bytes_per_document": average("extraction_bytes", len(complete)),
            "cost_per_document": cost / len(complete) if cost is not None and complete else None,
            "cost_per_page": cost / pages if cost is not None and pages else None,
            "cost_per_1000_documents": cost / len(complete) * 1000 if cost is not None and complete else None,
        },
    }


def _present_report(report):
    """The report as it is served: a run whose process ended shows as stalled."""
    if report["status"] == STATUS_RUNNING:
        if _now() - datetime.fromisoformat(report["updated_at"]) > STALLED_AFTER:
            return {**report, "status": STATUS_STALLED}
    return report


# ---------------------------------------------------------------------------
# The service
# ---------------------------------------------------------------------------

def _start_thread(target):
    threading.Thread(target=target, daemon=True, name="kg-measure").start()


class KnowledgeGraphMeasureService:
    """Starts runs, does their work and serves their files. Collaborators can be replaced in tests."""

    def __init__(self, store, settings, *, tabular_extensions, scope_name=get_readable_scope_name,
                 list_documents=list_scope_documents, list_models=list_available_models,
                 load_units=load_document_text_units, propose=propose_ontology_detailed,
                 extract=extract_from_text_units_detailed, measure_tabular=measure_tabular_file,
                 log_tokens=_log_document_tokens, start=_start_thread):
        self.store = store
        self.settings = settings
        self.tabular_extensions = tabular_extensions
        self.scope_name = scope_name
        self.list_documents = list_documents
        self.list_models = list_models
        self.load_units = load_units
        self.propose = propose
        self.extract = extract
        self.measure_tabular = measure_tabular
        self.log_tokens = log_tokens
        self.start = start

    # -- requests ----------------------------------------------------------

    def options(self):
        return {
            "models": self.list_models(self.settings),
            "scope_types": list(SCOPE_TYPES),
            "defaults": {"document_limit": DEFAULT_DOCUMENT_LIMIT, "unit_size": DEFAULT_UNIT_SIZE},
            "limits": {"document_limit": MAX_DOCUMENT_LIMIT, "unit_size": MAX_UNIT_SIZE},
        }

    def _readable(self, report, user_id):
        scope = report["scope"]
        return self.scope_name(scope["scope_type"], scope["scope_id"], user_id) is not None

    def _get_stored_report(self, run_id, user_id):
        """The stored report, or the same "not found" for a run that is absent, malformed or not theirs."""
        try:
            normalized = str(uuid.UUID(str(run_id)))
        except ValueError:
            normalized = None
        report = self.store.load_report(normalized) if normalized else None
        if not report or not self._readable(report, user_id):
            raise MeasureRequestError("The measurement run was not found.", 404)
        return report

    def get_run(self, run_id, user_id):
        return _present_report(self._get_stored_report(run_id, user_id))

    def list_runs(self, user_id):
        runs = [_present_report(report) for report in self.store.load_reports() if self._readable(report, user_id)]
        keys = ("run_id", "status", "scope", "model", "unit_size", "baseline_run_id", "started_at", "updated_at",
                "finished_at", "progress", "totals")
        return [{key: report[key] for key in keys} for report in runs[:MAX_LISTED_RUNS]]

    def get_extraction(self, run_id, document_id, user_id):
        report = self._get_stored_report(run_id, user_id)
        known = any(item["document_id"] == document_id for item in report["documents"])
        extraction = self.store.load_extraction(report["run_id"], document_id) if known else None
        if extraction is None:
            raise MeasureRequestError("The extraction was not found.", 404)
        return extraction

    def cancel_run(self, run_id, user_id):
        report = self.get_run(run_id, user_id)
        if report["status"] != STATUS_RUNNING:
            raise MeasureRequestError("The measurement run is not running.", 409)
        self.store.request_cancel(report["run_id"])

    def delete_run(self, run_id, user_id):
        report = self.get_run(run_id, user_id)
        if report["status"] == STATUS_RUNNING:
            raise MeasureRequestError("Cancel the measurement run before deleting it.", 409)
        self.store.delete_run(report["run_id"])

    def _is_tabular(self, document):
        return _file_extension(document) in self.tabular_extensions

    def start_run(self, data, user_id):
        """Check a request, save the run's first report and start its work. Returns the report."""
        if not isinstance(data, dict):
            raise MeasureRequestError("Provide the measurement settings as a JSON object.")
        scope_type, scope_id = data.get("scope_type"), data.get("scope_id")
        if scope_type not in SCOPE_TYPES or not isinstance(scope_id, str) or not scope_id.strip():
            raise MeasureRequestError("Choose a workspace: scope_type and scope_id are required.")
        scope_id = scope_id.strip()
        name = self.scope_name(scope_type, scope_id, user_id)
        if name is None:
            raise MeasureRequestError("The workspace was not found, or you cannot read its documents.", 404)
        requested = data.get("model_selection")
        requested = requested if isinstance(requested, dict) else {}
        model = next((
            item for item in self.list_models(self.settings)
            if item["model_id"] == requested.get("model_id")
            and item["endpoint_id"] == (requested.get("endpoint_id") or "")
        ), None)
        if model is None:
            raise MeasureRequestError("Choose one of the available models.")
        unit_size = _read_whole_number(data, "unit_size", DEFAULT_UNIT_SIZE, MAX_UNIT_SIZE)
        limit = _read_whole_number(data, "document_limit", DEFAULT_DOCUMENT_LIMIT, MAX_DOCUMENT_LIMIT)
        pricing = _read_pricing(data.get("pricing"))

        baseline = None
        if data.get("baseline_run_id"):
            baseline = self._get_stored_report(data["baseline_run_id"], user_id)
            scope = baseline["scope"]
            if (scope["scope_type"], scope["scope_id"]) != (scope_type, scope_id):
                raise MeasureRequestError("The baseline run measured another workspace.")
            if not baseline["ontology"]:
                raise MeasureRequestError("The baseline run has no ontology to reuse.")
        documents = self._select_documents(data.get("document_ids"), baseline, limit, scope_type, scope_id, user_id)

        # Two runs at once would share the model's rate limit and the process's memory, and
        # neither would measure what it says it does.
        if any(_present_report(report)["status"] == STATUS_RUNNING for report in self.store.load_reports()):
            raise MeasureRequestError("Another measurement run is in progress. Wait for it or cancel it.", 409)

        started_at = _now().isoformat()
        report = {
            "schema_version": REPORT_SCHEMA_VERSION, "run_id": str(uuid.uuid4()),
            "status": STATUS_RUNNING, "error_code": None, "error": None,
            "started_by": user_id, "started_at": started_at, "updated_at": started_at, "finished_at": None,
            "scope": {"scope_type": scope_type, "scope_id": scope_id, "name": name},
            "model": model, "unit_size": unit_size, "pricing": pricing,
            "baseline_run_id": baseline["run_id"] if baseline else None,
            "ontology": baseline["ontology"] if baseline else None, "ontology_call": None,
            "progress": {"completed": 0, "total": len(documents), "current_document_id": None,
                         "current_calls_completed": 0},
            "documents": [], "totals": None,
        }
        report["totals"] = summarize_run(report)
        self.store.save_report(report)
        self.start(lambda: self.run(report, documents))
        return report

    def _select_documents(self, document_ids, baseline, limit, scope_type, scope_id, user_id):
        available = {item["id"]: item for item in self.list_documents(scope_type, scope_id, user_id)}
        if document_ids is not None:
            if not isinstance(document_ids, list) or not all(isinstance(item, str) for item in document_ids):
                raise MeasureRequestError("document_ids must be a list of document ids.")
        elif baseline:
            # Loading a spreadsheet does not depend on the model, so it is not measured again.
            document_ids = [item["document_id"] for item in baseline["documents"] if item["kind"] == KIND_TEXT]
        if document_ids is None:
            chosen = choose_documents(
                [item for item in available.values() if self._is_tabular(item) or item.get("num_chunks")], limit,
            )
        else:
            ids = list(dict.fromkeys(document_ids))
            missing = sum(1 for item in ids if item not in available)
            if missing:
                raise MeasureRequestError(f"{missing} of the chosen documents are not in this workspace now.")
            if len(ids) > MAX_DOCUMENT_LIMIT:
                raise MeasureRequestError(f"Choose at most {MAX_DOCUMENT_LIMIT} documents.")
            chosen = [available[item] for item in ids]
        if not chosen:
            raise MeasureRequestError("The workspace has no processed documents to measure.")
        return chosen

    # -- the run -----------------------------------------------------------

    def _save(self, report):
        report["updated_at"] = _now().isoformat()
        report["totals"] = summarize_run(report)
        self.store.save_report(report)

    def _check_cancelled(self, report):
        if self.store.cancel_requested(report["run_id"]):
            raise _RunCancelled()

    def run(self, report, documents):
        """Do a run's work to its end. Never raises: how it ended is in the report."""
        try:
            if not report["ontology"]:
                self._propose_ontology(report, documents)
            for document in documents:
                self._check_cancelled(report)
                record = self._measure_document(report, document)
                report["documents"].append(record)
                report["progress"].update(
                    completed=len(report["documents"]), current_document_id=None, current_calls_completed=0,
                )
                self._save(report)
                fatal = next((code for code in record["failure_codes"] if code in MODEL_WIDE_FAILURE_CODES), None)
                if fatal:
                    raise KnowledgeGraphExtractionError(fatal)
            report["status"] = STATUS_SUCCEEDED
        except _RunCancelled:
            report["status"] = STATUS_CANCELLED
        except KnowledgeGraphExtractionError as error:
            report.update(status=STATUS_FAILED, error_code=error.code, error=str(error))
        except Exception as error:
            report.update(
                status=STATUS_FAILED, error_code=CODE_RUN_FAILED,
                error="The measurement run stopped because of an unexpected error.",
            )
            log_event(
                "[KNOWLEDGE_GRAPH] Measurement run stopped.",
                extra={"run_id": report["run_id"], "error_type": type(error).__name__},
                level=logging.ERROR, exceptionTraceback=True,
            )
        report["finished_at"] = _now().isoformat()
        try:
            self._save(report)
        except Exception as error:
            log_event(
                "[KNOWLEDGE_GRAPH] The final measurement report could not be saved.",
                extra={"run_id": report["run_id"], "error_type": type(error).__name__},
                level=logging.ERROR,
            )
        log_event(
            "[KNOWLEDGE_GRAPH] Measurement run finished.",
            extra={
                "run_id": report["run_id"], "status": report["status"], "error_code": report["error_code"],
                "scope_type": report["scope"]["scope_type"], "unit_size": report["unit_size"],
                "document_count": len(report["documents"]),
            },
            level=logging.INFO,
        )

    def _load_units(self, report, document):
        scope = report["scope"]
        return self.load_units(
            document["id"], scope_type=scope["scope_type"], scope_id=scope["scope_id"],
            user_id=report["started_by"], file_name=document.get("file_name"),
        )

    def _identity(self, report):
        return {"user_id": report["started_by"]}

    def _propose_ontology(self, report, documents):
        """Propose the ontology from the start, middle and end of the first text documents."""
        samples = []
        for document in [item for item in documents if not self._is_tabular(item)][:ONTOLOGY_SAMPLE_DOCUMENTS]:
            try:
                units = self._load_units(report, document)
            except Exception as error:
                # The document's own turn records the failure.
                log_event(
                    "[KNOWLEDGE_GRAPH] A document could not be read for the ontology sample.",
                    extra={"run_id": report["run_id"], "error_type": type(error).__name__},
                    level=logging.WARNING,
                )
                continue
            if units:
                last = len(units) - 1
                positions = sorted({round(last * step / (ONTOLOGY_SAMPLE_UNITS - 1))
                                    for step in range(ONTOLOGY_SAMPLE_UNITS)})
                samples.extend(units[position]["text"][:ONTOLOGY_SAMPLE_CHARS] for position in positions)
        if all(self._is_tabular(item) for item in documents):
            return
        try:
            proposal = self.propose(
                samples, model_selection=report["model"], settings=self.settings,
                identity_context=self._identity(report),
            )
        except KnowledgeGraphExtractionError as error:
            report["ontology_call"] = error.calls[0] if error.calls else None
            raise
        report["ontology"], report["ontology_call"] = proposal["ontology"], proposal["call"]
        self.log_tokens(report, None, proposal["call"]["token_usage"])
        self._save(report)

    def _measure_document(self, report, document):
        tabular = self._is_tabular(document)
        record = {
            "document_id": document["id"], "file_name": document.get("file_name"),
            "file_type": _file_extension(document), "kind": KIND_TABULAR if tabular else KIND_TEXT,
            "status": STATUS_SUCCEEDED, "failure_codes": {}, "elapsed_ms": 0,
        }
        report["progress"].update(current_document_id=document["id"], current_calls_completed=0)
        self._save(report)
        if tabular:
            self._measure_tabular(report, document, record)
        else:
            self._measure_text(report, document, record)
        return record

    def _fail(self, report, record, code, error):
        record.update(status=STATUS_FAILED, failure_codes={code: 1})
        log_event(
            "[KNOWLEDGE_GRAPH] A document could not be measured.",
            extra={
                "run_id": report["run_id"], "document_id": record["document_id"], "code": code,
                "error_type": type(error).__name__,
            },
            level=logging.WARNING,
        )

    def _measure_tabular(self, report, document, record):
        scope = report["scope"]
        started = time.monotonic()
        try:
            record["tabular"] = self.measure_tabular(
                document, scope["scope_type"], scope["scope_id"], report["started_by"],
            )
        except Exception as error:
            record["tabular"] = None
            self._fail(report, record, CODE_TABULAR_UNREADABLE, error)
        record["elapsed_ms"] = int((time.monotonic() - started) * 1000)

    def _measure_text(self, report, document, record):
        record.update(
            page_count=0, text_unit_count=0, text_chars=0, load_ms=0, call_count=0, failed_call_count=0,
            token_usage=empty_token_usage(), entity_count=0, distinct_entity_count=0, relationship_count=0,
            dropped_entities=0, dropped_relationships=0, extraction_bytes=0, cost=None,
        )
        started = time.monotonic()
        try:
            units = self._load_units(report, document)
        except Exception as error:
            self._fail(report, record, CODE_DOCUMENT_UNREADABLE, error)
            return
        record.update(
            load_ms=int((time.monotonic() - started) * 1000), text_unit_count=len(units),
            text_chars=sum(len(unit["text"]) for unit in units),
            page_count=document.get("number_of_pages") or len({unit["page_number"] for unit in units}),
        )
        if not units:
            self._fail(report, record, CODE_NO_TEXT, KnowledgeGraphExtractionError(CODE_NO_TEXT))
            return
        last_write = time.monotonic()

        def on_call(_call):
            nonlocal last_write
            self._check_cancelled(report)
            report["progress"]["current_calls_completed"] += 1
            if time.monotonic() - last_write >= PROGRESS_WRITE_SECONDS:
                self._save(report)
                last_write = time.monotonic()

        started = time.monotonic()
        try:
            result = self.extract(
                units, report["ontology"], model_selection=report["model"], unit_size=report["unit_size"],
                settings=self.settings, identity_context=self._identity(report), on_call=on_call,
            )
        except KnowledgeGraphExtractionError as error:
            self._fail(report, record, error.code, error)
            return
        record["elapsed_ms"] = int((time.monotonic() - started) * 1000)

        calls, codes = result["calls"], {}
        for call in calls:
            if call["code"]:
                codes[call["code"]] = codes.get(call["code"], 0) + 1
        failed = sum(codes.values())
        stored = {"entities": result["entities"], "relationships": result["relationships"]}
        record.update(
            status=STATUS_SUCCEEDED if not failed else STATUS_FAILED if failed == len(calls) else STATUS_PARTIAL,
            failure_codes=codes, call_count=len(calls), failed_call_count=failed,
            token_usage=result["token_usage"], entity_count=len(result["entities"]),
            distinct_entity_count=len({(item["name"].casefold(), item["type"]) for item in result["entities"]}),
            relationship_count=len(result["relationships"]),
            dropped_entities=sum(call["dropped_entities"] for call in calls),
            dropped_relationships=sum(call["dropped_relationships"] for call in calls),
            extraction_bytes=len(_to_json_bytes(stored)), cost=_cost(result["token_usage"], report["pricing"]),
        )
        self.store.save_extraction(report["run_id"], document["id"], {
            "run_id": report["run_id"], "document_id": document["id"], "file_name": record["file_name"],
            "model": report["model"], "unit_size": report["unit_size"], "ontology": report["ontology"],
            **stored, "token_usage": result["token_usage"], "calls": calls,
            "text_units": [{"chunk_id": unit["chunk_id"], "page_number": unit["page_number"]} for unit in units],
        })
        self.log_tokens(report, record, result["token_usage"])


def get_measure_service():
    """Build the service on the app's settings and the Enhanced Citations storage account."""
    from config import TABULAR_EXTENSIONS, build_enhanced_citations_blob_service_client
    from functions_settings import get_settings

    settings = get_settings()
    try:
        client = build_enhanced_citations_blob_service_client(settings)
    except ValueError as error:
        raise MeasureRequestError(
            "A measurement run keeps its results in the Enhanced Citations storage account. "
            "Configure that storage account first.", 409,
        ) from error
    return KnowledgeGraphMeasureService(
        MeasureRunStore(client), settings, tabular_extensions=frozenset(TABULAR_EXTENSIONS),
    )


__all__ = [
    "KnowledgeGraphMeasureService", "MeasureRequestError", "MeasureRunStore",
    "choose_documents", "get_measure_service", "summarize_run",
]
