# functions_workflow_artifacts.py
"""Authorized workflow node-output sources and fenced shared-export materialization.

A workflow file is rendered by the shared generated-file renderer from one committed node output
of the run itself: a records collection, a text report or a structured value. Version 1 bindings
are the exact-JSON saved-output publication; version 2 bindings (from 1.0.210) carry any format
and profile in the export registry, its options and its file name. Both are journaled by the same
two units, bound to the producing attempt, uploaded into the run's own conversation and authorized
again at every download and history read.

Version 3 bindings (from 1.0.213) are the files a Merge task makes from workspace documents. A
merge knows its bytes before it uploads, so the binding itself carries the file's digest, size and
container in place of a journal descriptor; the same check then holds for version 1, 2 and 3
workflow definitions, durable or not. Every workflow file is uploaded by ``_upload_bound``.
"""

from copy import deepcopy
import json
import re

from azure.core.exceptions import ResourceNotFoundError
from azure.cosmos.exceptions import CosmosResourceNotFoundError

from functions_analysis_access import ANALYSIS_UNAVAILABLE_SAVED_RESULT, AnalysisResultUnavailable
from functions_appinsights import log_event
from functions_generated_artifact_address import generated_chat_artifact_address
from functions_generated_export_contracts import GeneratedFileExportReadiness
from functions_generated_file_exports import GeneratedFileExportRequest, build_generated_file_export
from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_identity import canonical_digest, workflow_execution_id, workflow_node_identity
from functions_workflow_node_results import load_workflow_node_input, open_workflow_record_input
from functions_workflow_result_store import _quota_bytes, load_workflow_node_result
from functions_workflow_runtime_store import WorkflowRuntimeConflict, workflow_runtime_store


EXPORT_CONTRACT = "generated-file-export-v1"
EXPORT_PROFILE = "exact_records_v1"
# Registry source kinds a workflow node output can be rendered from (from 1.0.210).
WORKFLOW_FILE_SOURCE_KINDS = ("records", "text", "markdown", "structured_value")
WORKFLOW_FILE_OPTION_FIELDS = ("columns", "title", "sheet_name")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_RECEIPT_FIELDS = ("producer", "result_ref", "output_name", "output_ref")
_BINDING_V1_FIELDS = frozenset({
    "version", "kind", "scope", "producer", "source_receipt", "allow_partial",
    "export_key", "profile", "output_format", "materialization",
})
_BINDING_V2_FIELDS = _BINDING_V1_FIELDS | {"source_kind", "options", "file_name"}
# A file a Merge task made from workspace documents (from 1.0.213).
WORKFLOW_MERGE_SOURCE_KIND = "workspace_merge"
_BINDING_V3_FIELDS = frozenset({
    "version", "kind", "scope", "producer", "source", "output_format", "file_name",
    "content_sha256", "size_bytes", "blob_container", "export_key",
})
_MERGE_PRODUCER_FIELDS = frozenset({"workflow_id", "run_id", "task_id"})
_MERGE_SOURCE_FIELDS = frozenset({"kind", "merge_kind", "documents_sha256", "document_count"})
_TEXT_CHUNK_CHARACTERS = 64 * 1024


def _source_receipt(value):
    if (
        not isinstance(value, dict) or not all(name in value for name in _RECEIPT_FIELDS)
        or not all(isinstance(value[name], dict) for name in ("producer", "result_ref", "output_ref"))
        or not isinstance(value["output_name"], str) or not value["output_name"]
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return {name: deepcopy(value[name]) for name in _RECEIPT_FIELDS}


def _scope(workflow):
    return {"type": "group" if workflow.get("group_id") else "personal",
            "id": workflow.get("group_id") or workflow["user_id"]}


def _request_options(request):
    """The request's options as stored in a version 2 binding: only the ones it sets."""
    options = {}
    for name in WORKFLOW_FILE_OPTION_FIELDS:
        value = getattr(request, name)
        if value is not None:
            options[name] = list(value) if name == "columns" else value
    return options


def _request_from_binding(binding):
    if binding["version"] == 1:
        return GeneratedFileExportRequest("json", EXPORT_PROFILE)
    options = binding["options"]
    return GeneratedFileExportRequest(
        binding["output_format"], binding["profile"],
        columns=tuple(options["columns"]) if "columns" in options else None,
        title=options.get("title"), sheet_name=options.get("sheet_name"),
    )


def _export_key(workflow, receipt, allow_partial, *, request=None, source_kind=None, file_name=None):
    if request is None:
        # Version 1: the exact-JSON saved-output publication, keyed as it always was.
        return canonical_digest({
            "contract": EXPORT_CONTRACT, "workflow_scope": _scope(workflow),
            "definition_revision": workflow_definition_revision(workflow),
            **_source_receipt(receipt), "allow_partial": allow_partial,
            "profile": EXPORT_PROFILE, "output_format": "json",
        })
    return canonical_digest({
        "contract": EXPORT_CONTRACT, "version": 2, "workflow_scope": _scope(workflow),
        "definition_revision": workflow_definition_revision(workflow),
        **_source_receipt(receipt), "allow_partial": allow_partial,
        "profile": request.profile, "output_format": request.output_format,
        "source_kind": source_kind, "options": _request_options(request), "file_name": file_name,
    })


def _binding_export_key(workflow, binding):
    if binding["version"] == 1:
        return _export_key(workflow, binding["source_receipt"], binding["allow_partial"])
    return _export_key(
        workflow, binding["source_receipt"], binding["allow_partial"], request=_request_from_binding(binding),
        source_kind=binding["source_kind"], file_name=binding["file_name"],
    )


def _binding_file_name(binding):
    if binding["version"] == 1:
        return f"workflow-output-{binding['export_key']}.json"
    return binding["file_name"]


def _root_selectors(workflow, run_id):
    root = workflow["flow"]["id"]
    return {"node_id": root, "execution_id": workflow_execution_id(workflow, run_id, root),
            "iteration_path": [], "attempt": 1}


def _valid_options(options):
    if not isinstance(options, dict) or options.keys() - set(WORKFLOW_FILE_OPTION_FIELDS):
        return False
    columns = options.get("columns", [])
    return (
        isinstance(columns, list) and all(isinstance(column, str) and column for column in columns)
        and all(isinstance(options.get(name, ""), str) for name in ("title", "sheet_name"))
    )


def _valid_file_name(value):
    return (
        isinstance(value, str) and 0 < len(value) <= 255 and "/" not in value and "\\" not in value
        and value.strip() == value and value not in (".", "..")
    )


def _merge_export_key(binding):
    """The digest of every field of a version 3 binding but the key itself."""
    return canonical_digest({
        "contract": EXPORT_CONTRACT, **{name: binding[name] for name in sorted(_BINDING_V3_FIELDS - {"export_key"})},
    })


def _validate_merge_binding(value):
    scope, producer, source = value.get("scope"), value.get("producer"), value.get("source")
    if (
        value.keys() != _BINDING_V3_FIELDS or value.get("kind") != "workflow_saved_output"
        or not isinstance(scope, dict) or scope.keys() != {"type", "id"}
        or scope.get("type") not in {"personal", "group"}
        or not isinstance(scope.get("id"), str) or not scope["id"] or len(scope["id"]) > 1024
        or not isinstance(producer, dict) or producer.keys() != _MERGE_PRODUCER_FIELDS
        or not all(isinstance(producer[name], str) and producer[name] for name in ("workflow_id", "run_id"))
        or not isinstance(producer["task_id"], str)
        or not isinstance(source, dict) or source.keys() != _MERGE_SOURCE_FIELDS
        or source.get("kind") != WORKFLOW_MERGE_SOURCE_KIND
        or not isinstance(source.get("merge_kind"), str) or not source["merge_kind"]
        or not isinstance(source.get("documents_sha256"), str) or not _DIGEST.fullmatch(source["documents_sha256"])
        or type(source.get("document_count")) is not int or source["document_count"] < 1
        or not isinstance(value.get("output_format"), str) or not value["output_format"]
        or not _valid_file_name(value.get("file_name"))
        or not isinstance(value.get("content_sha256"), str) or not _DIGEST.fullmatch(value["content_sha256"])
        or type(value.get("size_bytes")) is not int or value["size_bytes"] < 1
        or not isinstance(value.get("blob_container"), str) or not value["blob_container"]
        or not isinstance(value.get("export_key"), str) or not _DIGEST.fullmatch(value["export_key"])
        or value["export_key"] != _merge_export_key(value)
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return deepcopy(value)


def validate_workflow_artifact_binding(value):
    if not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] not in (1, 2, 3):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    version = value["version"]
    if version == 3:
        return _validate_merge_binding(value)
    if (
        value.keys() != (_BINDING_V1_FIELDS if version == 1 else _BINDING_V2_FIELDS)
        or value.get("kind") != "workflow_saved_output"
        or type(value.get("allow_partial")) is not bool
        or not isinstance(value.get("export_key"), str) or not _DIGEST.fullmatch(value["export_key"])
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    if version == 1 and (value.get("profile") != EXPORT_PROFILE or value.get("output_format") != "json"):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    if version == 2 and (
        not isinstance(value.get("profile"), str) or not value["profile"]
        or not isinstance(value.get("output_format"), str) or not value["output_format"]
        or value.get("source_kind") not in WORKFLOW_FILE_SOURCE_KINDS
        or not _valid_options(value.get("options"))
        or not isinstance(value.get("file_name"), str) or not value["file_name"] or len(value["file_name"]) > 255
        or "/" in value["file_name"] or "\\" in value["file_name"]
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    scope, materialization = value["scope"], value["materialization"]
    if (
        not isinstance(scope, dict) or scope.keys() != {"type", "id"}
        or scope.get("type") not in {"personal", "group"}
        or not isinstance(scope.get("id"), str) or not scope["id"] or len(scope["id"]) > 1024
        or not isinstance(materialization, dict) or materialization.keys() != {"descriptor_ref"}
        or not isinstance(materialization["descriptor_ref"], dict)
        or value["producer"] != _source_receipt(value["source_receipt"])["producer"]
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    producer = value["producer"]
    if not all(isinstance(producer.get(key), str) and producer[key] for key in (
        "workflow_id", "run_id", "node_id", "execution_id",
    )):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return deepcopy(value)


def _authorize_workflow_scope(user_id, binding):
    # Application stores and current membership are resolved only at the access boundary.
    from functions_group import assert_group_role, check_group_status_allows_operation, find_group_by_id
    from functions_group_workflows import get_group_workflow, get_group_workflow_run
    from functions_personal_workflows import get_personal_workflow, get_personal_workflow_run

    scope, producer = binding["scope"], binding["producer"]
    if scope["type"] == "group":
        assert_group_role(user_id, scope["id"], allowed_roles=("Owner", "Admin", "DocumentManager", "User"))
        allowed, _ = check_group_status_allows_operation(find_group_by_id(scope["id"]), "view")
        if not allowed:
            raise AnalysisResultUnavailable("generated_artifact_source_unavailable")
        workflow = get_group_workflow(scope["id"], producer["workflow_id"])
        run = get_group_workflow_run(scope["id"], producer["run_id"])
    else:
        if scope["id"] != user_id:
            raise AnalysisResultUnavailable("generated_artifact_source_unavailable")
        workflow = get_personal_workflow(user_id, producer["workflow_id"])
        run = get_personal_workflow_run(user_id, producer["run_id"])
    if (
        not workflow or workflow.get("id") != producer["workflow_id"] or _scope(workflow) != scope
        or not run or run.get("id") != producer["run_id"] or run.get("workflow_id") != workflow["id"]
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unavailable")
    return workflow, run


class _BoundNodeOutput:
    """The scope and committed-attempt checks every workflow export source repeats while it is read."""

    def _bind(self, workflow, run_id, receipt, *, actor_user_id, store):
        self.workflow, self.run_id, self.store = workflow, run_id, store
        self.actor_user_id = actor_user_id
        self.receipt = _source_receipt(receipt)
        identity = self.receipt["producer"]
        expected = workflow_node_identity(
            workflow, run_id, identity.get("node_id"), identity.get("execution_id"), identity.get("attempt"),
            task_id=identity.get("task_id"), iteration_path=identity.get("iteration_path"),
        )
        if identity != expected:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        self._check_scope()
        self._check_attempt()

    def _check_attempt(self):
        identity = self.receipt["producer"]
        row = self.store.journal_read("attempt", [identity["execution_id"], identity["attempt"]])
        payload = row["payload"] if row else {}
        summary = payload.get("workflow_result") or {}
        if (
            payload.get("state") not in {"completed", "succeeded"}
            or any(payload.get(key) != identity.get(key) for key in (
                "node_id", "execution_id", "iteration_path", "attempt", "task_id",
            ))
            or summary.get("producer") != identity or summary.get("result_ref") != self.receipt["result_ref"]
        ):
            raise AnalysisResultUnavailable("generated_artifact_source_uncommitted")

    def _check_scope(self):
        _authorize_workflow_scope(self.actor_user_id, {
            "scope": _scope(self.workflow), "producer": self.receipt["producer"],
        })


class WorkflowRecordExportSource(_BoundNodeOutput):
    kind = "records"

    def __init__(self, workflow, run_id, receipt, *, actor_user_id, store, allow_partial=False,
                 load_result=load_workflow_node_result, inspection=False):
        self._bind(workflow, run_id, receipt, actor_user_id=actor_user_id, store=store)
        self.allow_partial = allow_partial
        identity = self.receipt["producer"]
        self.reader = open_workflow_record_input(
            workflow, run_id, identity, self.receipt["result_ref"], output_name=self.receipt["output_name"],
            reader_user_id=actor_user_id, allow_partial=allow_partial, load_result=load_result, inspection=inspection,
        )
        if self.reader.kind != "records" or _source_receipt(self.reader.receipt) != self.receipt:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        self.record_count = self.reader.record_count
        self.validation_status = (self.reader.manifest.get("workflow_validation") or {}).get("status")

    def recheck(self) -> None:
        self._check_scope()
        self._check_attempt()
        self.reader.recheck()

    def iter_records(self):
        for index, record in enumerate(self.reader.iter_records()):
            if index % 100 == 0:
                self._check_scope()
                self._check_attempt()
            yield record


class WorkflowValueExportSource(_BoundNodeOutput):
    """One committed text or JSON node output, read whole and bounded by its renderer (from 1.0.210).

    ``kind`` is the registry source kind: ``text`` or ``markdown`` for a text output, and
    ``structured_value`` for a json output.
    """

    readiness = GeneratedFileExportReadiness()
    record_count = None

    def __init__(self, workflow, run_id, receipt, *, kind, actor_user_id, store, allow_partial=False,
                 load_result=load_workflow_node_result):
        if kind not in ("text", "markdown", "structured_value"):
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        self.kind = kind
        self.allow_partial = allow_partial
        self.load_result = load_result
        self._bind(workflow, run_id, receipt, actor_user_id=actor_user_id, store=store)
        self._value = self._read()
        self.validation_status = self._validation_status
        if kind != "structured_value":
            self.character_count = len(self._value)

    def _read(self):
        identity = self.receipt["producer"]
        loaded, receipt = load_workflow_node_input(
            self.workflow, self.run_id, identity, self.receipt["result_ref"],
            output_name=self.receipt["output_name"], allow_partial=self.allow_partial,
            reader_user_id=self.actor_user_id, load_result=self.load_result,
        )
        if _source_receipt(receipt) != self.receipt:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        envelope = json.loads(loaded)
        expected = "json" if self.kind == "structured_value" else "text"
        value = envelope.get("value")
        if envelope.get("kind") != expected or (expected == "text" and not isinstance(value, str)):
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        self._validation_status = (envelope.get("validation") or {}).get("status")
        return value

    def recheck(self) -> None:
        self._check_scope()
        self._check_attempt()
        if self._read() != self._value:
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")

    def iter_text(self):
        for start in range(0, len(self._value), _TEXT_CHUNK_CHARACTERS):
            yield self._value[start:start + _TEXT_CHUNK_CHARACTERS]

    def read_value(self):
        return deepcopy(self._value)


def _open_source(workflow, run_id, receipt, *, source_kind, actor_user_id, store, allow_partial,
                 load_result=load_workflow_node_result, inspection=False):
    if source_kind == "records":
        return WorkflowRecordExportSource(
            workflow, run_id, receipt, actor_user_id=actor_user_id, store=store,
            allow_partial=allow_partial, load_result=load_result, inspection=inspection,
        )
    return WorkflowValueExportSource(
        workflow, run_id, receipt, kind=source_kind, actor_user_id=actor_user_id, store=store,
        allow_partial=allow_partial, load_result=load_result,
    )


def load_workflow_artifact_binding(user_id, value, *, require_ready=True, for_publication=False):
    try:
        return _load_workflow_artifact_binding(
            user_id, value, require_ready=require_ready, for_publication=for_publication,
        )
    except (ValueError, WorkflowRuntimeConflict, ResourceNotFoundError, CosmosResourceNotFoundError) as exc:
        log_event(
            "[SIMPLE_CHAT] Saved-output artifact source unavailable",
            {"exception_type": type(exc).__name__},
        )
        # The saved output's run records could not be loaded; the scope checks raise their own error.
        raise AnalysisResultUnavailable(
            "generated_artifact_source_unavailable", family=ANALYSIS_UNAVAILABLE_SAVED_RESULT,
        ) from exc


def _load_merge_binding(user_id, binding):
    """Authorize a version 3 binding: current scope access, the run and its conversation, the address.

    The binding is its own descriptor, so no journal row is read and the check is the same for
    every definition version. The documents the file was made from are not read again, as for
    every generated file.
    """
    workflow, run = _authorize_workflow_scope(user_id, binding)
    conversation_id = run.get("conversation_id")
    if _scope(workflow) != binding["scope"] or not isinstance(conversation_id, str) or not conversation_id:
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    descriptor = {
        "contract_version": EXPORT_CONTRACT,
        "artifact": generated_chat_artifact_address(
            workflow["user_id"], conversation_id, binding["file_name"],
            f"generated-export:v1:{binding['export_key']}", binding["blob_container"],
        ),
        "content_sha256": binding["content_sha256"], "size_bytes": binding["size_bytes"],
    }
    return {"binding": binding, "descriptor": descriptor, "source": None}


def _load_workflow_artifact_binding(user_id, value, *, require_ready, for_publication):
    binding = validate_workflow_artifact_binding(value)
    if binding["version"] == 3:
        return _load_merge_binding(user_id, binding)
    workflow, run = _authorize_workflow_scope(user_id, binding)
    store = workflow_runtime_store(workflow, binding["producer"]["run_id"])
    workflow = store.run_definition()
    run_id, key = binding["producer"]["run_id"], binding["export_key"]
    if _scope(workflow) != binding["scope"] or key != _binding_export_key(workflow, binding):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    source = _open_source(
        workflow, run_id, binding["source_receipt"], source_kind=binding.get("source_kind", "records"),
        actor_user_id=user_id, store=store, allow_partial=binding["allow_partial"], inspection=not for_publication,
    )
    selectors = _root_selectors(workflow, run_id)
    reference = binding["materialization"]["descriptor_ref"]
    prepared = store.journal_read("unit", ["generated-file-prepare", key])
    expected_prepared = {"state": "completed", "selectors": selectors, "result_ref": reference}
    if not prepared or prepared["payload"] != expected_prepared:
        raise AnalysisResultUnavailable("generated_artifact_source_uncommitted")
    descriptor = load_workflow_node_result(workflow, run_id, None, reference, **selectors)
    if not isinstance(descriptor, dict):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    expected_source = {name: field for name, field in binding.items() if name != "materialization"}
    address = descriptor.get("artifact") or {}
    if (
        descriptor.get("contract_version") != EXPORT_CONTRACT or descriptor.get("source") != expected_source
        or address.get("conversation_id") != run.get("conversation_id")
        or not address.get("blob_container") or not address.get("conversation_id")
        or (source.kind == "records" and descriptor.get("record_count") != source.record_count)
        or type(descriptor.get("size_bytes")) is not int or descriptor["size_bytes"] < 2
        or not isinstance(descriptor.get("content_sha256"), str) or not _DIGEST.fullmatch(descriptor["content_sha256"])
        or address != generated_chat_artifact_address(
            workflow["user_id"], address.get("conversation_id"), _binding_file_name(binding),
            f"generated-export:v1:{key}", address.get("blob_container"),
        )
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    if require_ready:
        ready = store.journal_read("unit", ["generated-file-ready", key])
        if not ready or ready["payload"] != {"state": "completed", "descriptor_ref": reference}:
            raise AnalysisResultUnavailable("generated_artifact_source_uncommitted")
    return {"binding": binding, "descriptor": descriptor, "source": source}


def authorize_workflow_saved_output_artifact(user_id, artifact, *, for_publication=False):
    metadata = artifact.get("metadata") or {}
    context = load_workflow_artifact_binding(
        user_id, metadata.get("generated_artifact_source"), for_publication=for_publication,
    )
    descriptor, binding = context["descriptor"], context["binding"]
    expected = descriptor["artifact"]
    if (
        artifact.get("id") != expected["artifact_message_id"]
        or artifact.get("filename") != expected["file_name"] or artifact.get("role") != "file"
        or any(artifact.get(key) != expected[key] for key in ("conversation_id", "blob_container", "blob_path"))
        or metadata.get("generated_artifact_content_sha256") != descriptor["content_sha256"]
        or metadata.get("generated_artifact_size_bytes") != descriptor["size_bytes"]
        or metadata.get("generated_artifact_output_format") != binding["output_format"]
        or metadata.get("generated_artifact_idempotency_key") != f"generated-export:v1:{binding['export_key']}"
    ):
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return context


def _upload_bound(upload, actor_user_id, conversation_id, file_name, file_content, size_bytes,
                  *, capability, output_format, summary, binding, execution_check):
    """The one upload of a workflow file: into the run's conversation, under its binding's key."""
    upload(
        actor_user_id, conversation_id, file_name, file_content, size_bytes, capability=capability,
        output_format=output_format, summary=summary,
        artifact_idempotency_key=f"generated-export:v1:{binding['export_key']}",
        generated_artifact_source=binding, execution_check=execution_check,
    )


def _transport(upload, artifact_container):
    if artifact_container is None:
        # Reuse the configured private generated-file transport at materialization time.
        from config import storage_account_personal_chat_container_name

        artifact_container = storage_account_personal_chat_container_name
    if upload is None:
        from functions_simplechat_operations import upload_generated_file_artifact_stream_for_user

        upload = upload_generated_file_artifact_stream_for_user
    return upload, artifact_container


def _file_summary(source, exported):
    if source.kind == "records":
        return f"{exported.record_count} exact saved records ({source.validation_status})."
    return "A file this workflow run made from its own results."


def _materialize(execution, receipt, *, request, source_kind, file_name, actor_user_id, conversation_id,
                 allow_partial, upload, artifact_container):
    workflow, run_id = execution.workflow, execution.run_id
    execution.check()
    version = 1 if file_name is None else 2
    source = _open_source(
        workflow, run_id, receipt, source_kind=source_kind, actor_user_id=actor_user_id,
        store=execution.store, allow_partial=allow_partial, load_result=execution.load_result,
    )
    if version == 1:
        key = _export_key(workflow, source.receipt, allow_partial)
        file_name = f"workflow-output-{key}.json"
    else:
        key = _export_key(
            workflow, source.receipt, allow_partial, request=request, source_kind=source_kind, file_name=file_name,
        )
    prepared_key, ready_key = ["generated-file-prepare", key], ["generated-file-ready", key]
    prepared = execution.store.journal_read("unit", prepared_key)
    selectors = _root_selectors(workflow, run_id)
    descriptor, reference = None, None
    if prepared:
        if (
            prepared["payload"].get("state") != "completed" or prepared["payload"].get("selectors") != selectors
            or not isinstance(prepared["payload"].get("result_ref"), dict)
        ):
            raise AnalysisResultUnavailable("generated_artifact_source_unbound")
        reference = prepared["payload"]["result_ref"]
        descriptor = execution.load_result(workflow, run_id, None, reference, **selectors)
    if descriptor is None or execution.store.journal_read("unit", ready_key) is None:
        upload, artifact_container = _transport(upload, artifact_container)
        base_binding = {
            "version": version, "kind": "workflow_saved_output", "scope": _scope(workflow),
            "producer": deepcopy(source.receipt["producer"]), "source_receipt": source.receipt,
            "allow_partial": allow_partial, "export_key": key, "profile": request.profile,
            "output_format": request.output_format,
            **({"source_kind": source_kind, "options": _request_options(request), "file_name": file_name}
               if version == 2 else {}),
        }
        with build_generated_file_export(
            source=source, export_request=request,
            max_output_bytes=_quota_bytes(execution.settings), check=execution.check,
        ) as exported:
            candidate = {
                "contract_version": EXPORT_CONTRACT, "source": base_binding,
                "artifact": generated_chat_artifact_address(
                    workflow["user_id"], conversation_id, file_name,
                    f"generated-export:v1:{key}", artifact_container,
                ),
                "content_sha256": exported.content_sha256, "size_bytes": exported.size_bytes,
                "record_count": exported.record_count,
                "validation_status": source.validation_status,
            }
            if descriptor is not None and candidate != descriptor:
                raise AnalysisResultUnavailable("generated_artifact_content_changed")
            if descriptor is None:
                descriptor = candidate
                reference = execution.save_result(
                    workflow, run_id, None, descriptor, settings=execution.settings, **selectors,
                )
                execution.store.journal_commit(execution.lease.token, "unit", prepared_key, {
                    "state": "completed", "selectors": selectors, "result_ref": reference,
                }, immutable=True)
            binding = {**base_binding, "materialization": {"descriptor_ref": reference}}
            execution.check()
            source.recheck()
            _upload_bound(
                upload, actor_user_id, conversation_id, descriptor["artifact"]["file_name"],
                exported.file_content, exported.size_bytes, capability="file_export",
                output_format=request.output_format, summary=_file_summary(source, exported),
                binding=binding, execution_check=execution.check,
            )
            execution.check()
            source.recheck()
            execution.store.journal_commit(execution.lease.token, "unit", ready_key, {
                "state": "completed", "descriptor_ref": reference,
            }, immutable=True)
    binding = {**descriptor["source"], "materialization": {"descriptor_ref": reference}}
    load_workflow_artifact_binding(actor_user_id, binding, for_publication=True)
    source.recheck()
    execution.check()
    return {
        **descriptor["artifact"], "output_format": request.output_format, "profile": request.profile,
        "capability": "file_export", "source_kind": source_kind,
        "record_count": descriptor["record_count"], "content_sha256": descriptor["content_sha256"],
        "size_bytes": descriptor["size_bytes"], "validation_status": descriptor["validation_status"],
        "source_binding": binding,
    }


def materialize_workflow_saved_output(execution, receipt, *, actor_user_id, conversation_id,
                                      allow_partial=False, upload=None, artifact_container=None):
    """Commit a shared exact export without creating a task, scheduler, or publication ledger."""
    return _materialize(
        execution, receipt, request=GeneratedFileExportRequest("json", EXPORT_PROFILE), source_kind="records",
        file_name=None, actor_user_id=actor_user_id, conversation_id=conversation_id,
        allow_partial=allow_partial, upload=upload, artifact_container=artifact_container,
    )


def materialize_workflow_file_output(execution, receipt, request, *, source_kind, file_name, actor_user_id,
                                     conversation_id, allow_partial=False, upload=None, artifact_container=None):
    """Render one committed node output into a file of the run's own conversation (from 1.0.210).

    ``request`` is the registry request (format, profile and options), ``source_kind`` the registry
    source kind the node output is read as, and ``file_name`` the server-derived name. The same two
    journal units as the saved-output publication make a lost worker's render resumable under the
    same idempotency key, and the same binding authorizes every download.
    """
    if source_kind not in WORKFLOW_FILE_SOURCE_KINDS or not isinstance(file_name, str) or not file_name:
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return _materialize(
        execution, receipt, request=request, source_kind=source_kind, file_name=file_name,
        actor_user_id=actor_user_id, conversation_id=conversation_id, allow_partial=allow_partial,
        upload=upload, artifact_container=artifact_container,
    )


def merge_documents_digest(documents):
    """The digest of a merge's ordered, authorized sources: each document id and its source version."""
    return canonical_digest([
        {"document_id": str(source.get("document_id") or ""), "source_version": source.get("source_version")}
        for source in documents
    ])


def materialize_workflow_merged_file(workflow, *, run_id, task_id, conversation_id, actor_user_id, merge_kind,
                                     documents, file_name, output_format, file_content, size_bytes,
                                     content_sha256, capability, summary, execution_check=None, upload=None,
                                     artifact_container=None):
    """Upload the file a Merge task made, bound to its run (from 1.0.213).

    ``documents`` are the merge's authorized sources, in merge order; only their digest and count
    are kept. The key is the digest of the binding, so a replay of the same merge over the same
    files reuses its file, and one over files that changed makes a new one. Returns the artifact's
    address and the binding, as ``materialize_workflow_file_output`` does.
    """
    documents = list(documents or ())
    if not documents:
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    upload, artifact_container = _transport(upload, artifact_container)
    binding = {
        "version": 3, "kind": "workflow_saved_output", "scope": _scope(workflow),
        "producer": {"workflow_id": workflow["id"], "run_id": run_id, "task_id": str(task_id or "")},
        "source": {
            "kind": WORKFLOW_MERGE_SOURCE_KIND, "merge_kind": merge_kind,
            "documents_sha256": merge_documents_digest(documents), "document_count": len(documents),
        },
        "output_format": output_format, "file_name": file_name,
        "content_sha256": content_sha256, "size_bytes": size_bytes, "blob_container": artifact_container,
    }
    binding["export_key"] = _merge_export_key(binding)
    binding = validate_workflow_artifact_binding(binding)
    if execution_check is not None:
        execution_check()
    _upload_bound(
        upload, actor_user_id, conversation_id, file_name, file_content, size_bytes,
        capability=capability, output_format=output_format, summary=summary,
        binding=binding, execution_check=execution_check,
    )
    context = load_workflow_artifact_binding(actor_user_id, binding, for_publication=True)
    address = context["descriptor"]["artifact"]
    if address["conversation_id"] != conversation_id:
        raise AnalysisResultUnavailable("generated_artifact_source_unbound")
    return {
        **address, "output_format": output_format, "capability": capability,
        "source_kind": WORKFLOW_MERGE_SOURCE_KIND, "content_sha256": content_sha256, "size_bytes": size_bytes,
        "source_binding": binding,
    }


__all__ = [
    "EXPORT_CONTRACT",
    "EXPORT_PROFILE",
    "WORKFLOW_FILE_OPTION_FIELDS",
    "WORKFLOW_FILE_SOURCE_KINDS",
    "WORKFLOW_MERGE_SOURCE_KIND",
    "WorkflowRecordExportSource",
    "WorkflowValueExportSource",
    "authorize_workflow_saved_output_artifact",
    "load_workflow_artifact_binding",
    "materialize_workflow_file_output",
    "materialize_workflow_merged_file",
    "merge_documents_digest",
    "materialize_workflow_saved_output",
    "validate_workflow_artifact_binding",
]
