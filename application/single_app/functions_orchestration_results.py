# functions_orchestration_results.py
"""Authorized retained results for future orchestration adapters, not a new runtime.

Owners inject initialized storage and current access readers. No renderer, route,
settings owner, model, artifact publisher, or global result catalog is imported.
"""

import hashlib
import json
import time
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
from threading import Lock, get_ident

from functions_analysis_access import analysis_source_snapshot
from functions_orchestration_confirmation import Confirmation
from functions_orchestration_result_contracts import (
    EXTERNAL_LINEAGE_VERSION,
    IMAGE_ASSET_KIND,
    MAX_EXTERNAL_SOURCES,
    MAX_DESCRIPTOR_BYTES,
    MAX_OUTPUTS,
    RESULT_KINDS,
    RESULT_MANIFEST_VERSION,
    RESULT_STATES,
    TASK_RESULT_VERSION,
    Completeness,
    ExternalSourceRef,
    InputSpec,
    ProducerIdentity,
    RecordColumn,
    ResultContractError,
    ResultRef,
    TaskResult,
    canonical_bytes,
    choice,
    digest,
    identifier,
    integer,
    output_name,
    validate_columns,
    validate_image_asset_value,
    validate_json,
    validate_record,
    validate_result_role,
)
from functions_orchestration_source_access import verify_orchestration_input_sources
from functions_workflow_collections import (
    CollectionWriteBudget,
    RecordTreeWriter,
    iter_record_tree,
)
from functions_workflow_results import read_result_records


MAX_VALUE_BYTES = 8 * 1024 * 1024
MAX_PREVIEW_BYTES = 16 * 1024
MAX_PREVIEW_ITEMS = 20
MAX_UPSTREAM_RESULTS = 64
MAX_LINEAGE_RESULTS = 256
RESULT_SECTION_CHECK_SECONDS = 5.0
_COLLECTION_KINDS = frozenset({"records-v1", "evidence-set-v1", "source-set-v1"})
_TEXT_KINDS = frozenset({"text-v1", "markdown-v1"})
# Single JSON values streamed as encoded fragments.
_VALUE_KINDS = frozenset({"structured-v1", "comparison-v1", IMAGE_ASSET_KIND})
_MANIFEST_FIELDS = frozenset({"version", "producer", "role", "status", "lineage", "outputs"})
_OUTPUT_FIELDS = frozenset({
    "kind", "columns", "completeness", "content_sha256", "size_bytes", "item_count", "character_count", "storage",
})
_LINEAGE_FIELDS = frozenset({"origin", "source_policy", "sources", "upstream", "allow_partial_inputs"})
# Characters per saved record of an encoded JSON value. Readers join the records back together.
_VALUE_RECORD_CHARS = 16384


def _value_records(fragments, size=_VALUE_RECORD_CHARS):
    """The encoder's fragments regrouped into records of ``size`` characters, then the remainder.

    The JSON encoder yields one fragment per token. Saving each fragment as its own record made
    a 200 KB value hundreds of pages, and every page is authorized and written separately.
    """
    pending, length = [], 0
    for fragment in fragments:
        pending.append(fragment)
        length += len(fragment)
        if length < size:
            continue
        text = "".join(pending)
        cut = len(text) - len(text) % size
        for offset in range(0, cut, size):
            yield text[offset:offset + size]
        rest = text[cut:]
        pending, length = ([rest], len(rest)) if rest else ([], 0)
    if length:
        yield "".join(pending)


class ResultUnavailableError(PermissionError):
    def __init__(self, code="result_unavailable"):
        self.code = code
        super().__init__("This retained result is unavailable under the current access or producer state.")


@dataclass
class _ResultReadOperation:
    thread_id: int = field(default_factory=get_ident)
    active: bool = True
    documents: dict = field(default_factory=dict)
    producers: set = field(default_factory=set)
    manifests: dict = field(default_factory=dict)
    references: dict = field(default_factory=dict)
    lineages: dict = field(default_factory=dict)


def _current_read_operation(variable):
    operation = variable.get()
    if operation is not None and operation.active and operation.thread_id == get_ident():
        return operation
    return None


@dataclass(frozen=True)
class NamedOutput:
    name: str
    kind: str
    value: object
    completeness: Completeness
    columns: tuple[RecordColumn, ...] = ()

    def __post_init__(self):
        output_name(self.name)
        choice(self.kind, RESULT_KINDS)
        if type(self.completeness) is not Completeness or self.completeness.preview:
            raise ResultContractError("result_preview_not_authoritative")
        validate_columns(self.columns, self.kind)


class OrchestrationResultAccess:
    """Server-owned owner/run readers, plus screening-aware source I/O for input reads.

    ``read_conversation(conversation_id)`` and ``read_run(run_id)`` return current
    server records, not request payloads. A retained result takes its access from them
    alone: the documents it was produced from are never rechecked when it is read.
    ``source_resolver(ids, **scope)`` has the existing resolve_authorized_source_manifest
    protocol. ``source_metadata_reader`` has content_screening.access's metadata_reader
    protocol and must enforce the current actor's document/workspace access. Both are
    used only by ``authorize_input_sources``, when a step reads uploaded documents
    itself. Original-owner, same-conversation reuse is the v1 scope.
    """

    def __init__(
        self, *, user_id, conversation_id, read_conversation, read_run,
        source_resolver=None, source_metadata_reader=None,
        external_source_catalog=None, external_source_authorizer=None,
    ):
        self.user_id = identifier(user_id)
        self.conversation_id = identifier(conversation_id)
        if not callable(read_conversation) or not callable(read_run):
            raise ResultContractError("result_access_reader_required")
        for callback in (source_resolver, source_metadata_reader, external_source_authorizer):
            if callback is not None and not callable(callback):
                raise ResultContractError("result_access_reader_required")
        self.read_conversation = read_conversation
        self.read_run = read_run
        self.source_resolver = source_resolver
        self.source_metadata_reader = source_metadata_reader
        catalog = {} if external_source_catalog is None else external_source_catalog
        if type(catalog) is not dict or len(catalog) > MAX_EXTERNAL_SOURCES:
            raise ResultContractError("result_external_catalog_invalid")
        for alias, reference in catalog.items():
            output_name(alias)
            if type(reference) is not ExternalSourceRef:
                raise ResultContractError("result_external_reference_untrusted")
        self.external_source_catalog = dict(catalog)
        self.external_source_authorizer = external_source_authorizer
        self._read_operation = ContextVar("orchestration_result_authority", default=None)
        self._confirmations = {}
        self._confirmations_lock = Lock()

    def _confirmation(self, kind, item_id):
        """The confirmation of one conversation or run (functions_orchestration_confirmation)."""
        key = kind, item_id
        with self._confirmations_lock:
            confirmation = self._confirmations.get(key)
            if confirmation is None:
                reader = self.read_conversation if kind == "conversation" else self.read_run
                confirmation = self._confirmations[key] = Confirmation(lambda: reader(item_id))
        return confirmation

    def _authority_document(self, kind, item_id, *, current=False):
        """The conversation or a producer's run, for a result's check.

        A check before a write (``current``) reads now. A check that only reads accepts a
        confirmation from the last ``CONFIRMATION_SECONDS`` (from 1.0.163): a retained
        result's check read its conversation and run again for every result, which in runs
        20 and 21 made them most of the reads of a reused step. Within one bounded read or
        single check each document is read once, as before.
        """
        operation = None if current else _current_read_operation(self._read_operation)
        key = kind, item_id
        if operation is None or key not in operation.documents:
            confirmation = self._confirmation(kind, item_id)
            document = confirmation.now() if current else confirmation()
            if operation is None:
                return document
            operation.documents[key] = deepcopy(document)
        return operation.documents[key]

    def authorize_producer(self, producer, *, for_write=False, current=False):
        """Whether ``producer``'s results may be used in this conversation.

        ``for_write`` also requires the producer's attempt to be running. ``current`` reads the
        conversation and the run now, as ``for_write`` does, without that requirement: the check
        before a result is admitted into an attempt's saved state (from 1.0.163). Otherwise the
        check only reads and accepts a confirmation of the last ``CONFIRMATION_SECONDS``.
        """
        current = current or for_write
        if (
            type(producer) is not ProducerIdentity or producer.user_id != self.user_id
            or producer.conversation_id != self.conversation_id
        ):
            raise ResultUnavailableError("result_owner_mismatch")
        conversation = self._authority_document("conversation", self.conversation_id, current=current)
        if (
            type(conversation) is not dict or conversation.get("id") != self.conversation_id
            or conversation.get("user_id") != self.user_id or conversation.get("orchestration_deleted")
        ):
            raise ResultUnavailableError("result_conversation_unavailable")
        run = self._authority_document("run", producer.run_id, current=current)
        if (
            type(run) is not dict or run.get("id") != producer.run_id
            or run.get("user_id") != self.user_id or run.get("conversation_id") != self.conversation_id
            or run.get("checkpoints_deleted")
        ):
            raise ResultUnavailableError("result_producer_unavailable")
        # Historical v1 runs predate the explicit index; their original attempt is 1.
        attempt = run.get("attempt_index", 1)
        if type(attempt) is not int or attempt != producer.attempt_index:
            raise ResultUnavailableError("result_attempt_mismatch")
        plan = run.get("plan")
        steps = plan.get("steps") if type(plan) is dict else None
        if type(steps) is not list or any(type(step) is not dict for step in steps):
            raise ResultUnavailableError("result_producer_unavailable")
        matching = [step for step in steps if step.get("step_id") == producer.step_id]
        if (
            len(matching) != 1 or matching[0].get("enabled", True) is not True
            or matching[0].get("capability_id") != producer.capability_id
        ):
            raise ResultUnavailableError("result_producer_unavailable")
        if for_write and (
            run.get("status") != "running" or run.get("cancellation_requested_at")
            or run.get("latest_attempt_run_id")
        ):
            raise ResultUnavailableError("result_attempt_stopped")
        operation = _current_read_operation(self._read_operation)
        if operation is not None and not for_write:
            operation.producers.add(producer)

    def authorize_input_sources(self, sources, *, require_snapshot):
        """Input reads only: check uploaded documents a step is about to read itself.

        Retained results never call this; their access comes from ``authorize_producer``.
        """
        if not sources:
            return {"source_count": 0, "source_snapshot_changed": False}
        if self.source_resolver is None or self.source_metadata_reader is None:
            raise ResultUnavailableError("result_source_reader_required")
        originals = {_source_key(source): source for source in sources}
        digest_changed = False

        def resolve(document_ids, **scope):
            nonlocal digest_changed
            fresh = self.source_resolver(document_ids, **scope)
            if type(fresh) is list:
                for source in fresh:
                    if type(source) is not dict or not {"document_id", "scope", "scope_id"}.issubset(source):
                        continue
                    original = originals.get(_source_key(source)) or {}
                    expected = original.get("content_sha256")
                    if expected is not None and source.get("content_sha256") != expected:
                        digest_changed = True
                        if require_snapshot:
                            raise ResultUnavailableError("result_source_snapshot_changed")
            return fresh

        checked = verify_orchestration_input_sources(
            self.user_id, sources, require_snapshot=require_snapshot, resolver=resolve,
            metadata_reader=self.source_metadata_reader,
        )
        return {**checked, "source_snapshot_changed": checked["source_snapshot_changed"] or digest_changed}

    def admit_external_sources(self, aliases):
        if type(aliases) not in (list, tuple) or len(aliases) > MAX_EXTERNAL_SOURCES:
            raise ResultContractError("result_external_catalog_invalid")
        bindings = []
        for alias in aliases:
            output_name(alias)
            reference = self.external_source_catalog.get(alias)
            if type(reference) is not ExternalSourceRef:
                raise ResultContractError("result_external_reference_untrusted")
            bindings.append({"alias": alias, "reference": reference.to_dict()})
        _external_bindings(bindings)
        return bindings

    def authorize_external_sources(self, producer, bindings, *, require_snapshot):
        references = _external_bindings(bindings)
        if references and self.external_source_authorizer is None:
            raise ResultUnavailableError("result_external_authorizer_required")
        changed = False
        for reference in references:
            current = self.external_source_authorizer(
                reference, producer=producer, user_id=self.user_id, conversation_id=self.conversation_id,
            )
            if type(current) is not ExternalSourceRef or current.identity() != reference.identity():
                raise ResultUnavailableError("result_external_source_unavailable")
            snapshot_changed = any(
                getattr(reference, field) is not None and getattr(current, field) != getattr(reference, field)
                for field in ("content_sha256", "source_revision")
            )
            if snapshot_changed and require_snapshot:
                raise ResultUnavailableError("result_external_snapshot_changed")
            changed = changed or snapshot_changed
        return changed, set(references)


def _producer_arguments(producer):
    return (producer.user_id, producer.conversation_id, producer.run_id, producer.step_id)


def _source_key(source):
    return source["document_id"], source["scope"], source["scope_id"]


def _sources(value):
    snapshots = analysis_source_snapshot(value)
    if snapshots != value:
        raise ResultContractError("result_source_snapshot_invalid")
    keys = [_source_key(source) for source in snapshots]
    if len(set(keys)) != len(keys):
        raise ResultContractError("result_source_snapshot_invalid")
    return snapshots


def _external_bindings(value):
    if type(value) is not list or len(value) > MAX_EXTERNAL_SOURCES:
        raise ResultContractError("result_external_catalog_invalid")
    aliases, identities, references = set(), set(), []
    for binding in value:
        if type(binding) is not dict or set(binding) != {"alias", "reference"}:
            raise ResultContractError("result_external_catalog_invalid")
        alias = output_name(binding["alias"])
        reference = ExternalSourceRef.from_dict(binding["reference"])
        if alias in aliases or reference.identity() in identities:
            raise ResultContractError("result_external_duplicate_binding")
        aliases.add(alias)
        identities.add(reference.identity())
        references.append(reference)
    return tuple(references)


def _lineage(value):
    if type(value) is not dict:
        raise ResultContractError("result_lineage_invalid")
    expected_fields = _LINEAGE_FIELDS
    external = ()
    if value.get("version") == EXTERNAL_LINEAGE_VERSION:
        expected_fields = expected_fields | {"version", "external_sources"}
        external = _external_bindings(value.get("external_sources"))
        if not external:
            raise ResultContractError("result_lineage_invalid")
    if set(value) != expected_fields:
        raise ResultContractError("result_lineage_invalid")
    choice(value["origin"], {"generated", "grounded"})
    choice(value["source_policy"], {"current", "snapshot"})
    _sources(value["sources"])
    if type(value["allow_partial_inputs"]) is not bool:
        raise ResultContractError("result_lineage_invalid")
    parents = value["upstream"]
    if type(parents) is not list or len(parents) > MAX_UPSTREAM_RESULTS:
        raise ResultContractError("result_lineage_invalid")
    references = tuple(ResultRef.from_dict(item) for item in parents)
    if len(set(references)) != len(references):
        raise ResultContractError("result_lineage_invalid")
    if (value["origin"] == "generated") != (not value["sources"] and not references and not external):
        raise ResultContractError("result_lineage_invalid")
    if len(canonical_bytes(value)) > MAX_DESCRIPTOR_BYTES:
        raise ResultContractError("result_descriptor_too_large")
    return references


def _reference(producer, name, output, manifest_sha256):
    if type(output) is not dict or set(output) != _OUTPUT_FIELDS or type(output["columns"]) is not list:
        raise ResultContractError("result_manifest_invalid")
    reference = ResultRef(
        producer=producer, output_name=name, kind=output["kind"], manifest_sha256=manifest_sha256,
        content_sha256=output["content_sha256"], size_bytes=output["size_bytes"],
        item_count=output["item_count"], completeness=Completeness.from_dict(output["completeness"]),
        columns=tuple(RecordColumn.from_dict(item) for item in output["columns"]),
        character_count=output["character_count"],
    )
    storage = output["storage"]
    if (
        type(storage) is not dict or set(storage) != {"kind", "storage_kind", "result_ref", "record_count"}
        or storage["kind"] != "records" or storage["storage_kind"] != "record_tree"
    ):
        raise ResultContractError("result_manifest_invalid")
    integer(storage["record_count"])
    if reference.kind in _COLLECTION_KINDS and storage["record_count"] != reference.item_count:
        raise ResultContractError("result_count_invalid")
    if reference.kind in _TEXT_KINDS | {"structured-v1", IMAGE_ASSET_KIND} and reference.item_count != 1:
        raise ResultContractError("result_count_invalid")
    if reference.kind == "comparison-v1" and reference.size_bytes > MAX_VALUE_BYTES:
        raise ResultContractError("result_comparison_too_large")
    return reference


def _task_result(manifest, manifest_sha256):
    if type(manifest) is not dict:
        raise ResultContractError("result_manifest_invalid")
    version = manifest.get("version")
    expected_fields = _MANIFEST_FIELDS
    if version == RESULT_MANIFEST_VERSION:
        expected_fields = expected_fields | {"input_fingerprint", "output_order"}
        if manifest.get("input_fingerprint") is not None:
            digest(manifest["input_fingerprint"])
    elif version != TASK_RESULT_VERSION:
        raise ResultContractError("result_manifest_invalid")
    if set(manifest) != expected_fields:
        raise ResultContractError("result_manifest_invalid")
    if len(canonical_bytes(manifest)) > MAX_DESCRIPTOR_BYTES:
        raise ResultContractError("result_descriptor_too_large")
    producer = ProducerIdentity.from_dict(manifest["producer"])
    _lineage(manifest["lineage"])
    if version == TASK_RESULT_VERSION and "version" in manifest["lineage"]:
        raise ResultContractError("result_manifest_invalid")
    outputs = manifest["outputs"]
    if type(outputs) is not dict or not 1 <= len(outputs) <= MAX_OUTPUTS:
        raise ResultContractError("result_manifest_invalid")
    order = list(outputs)
    if version == RESULT_MANIFEST_VERSION:
        order = manifest["output_order"]
        if (
            type(order) is not list or any(type(name) is not str for name in order)
            or len(order) != len(outputs) or set(order) != set(outputs)
        ):
            raise ResultContractError("result_manifest_invalid")
    return TaskResult(
        producer, manifest["role"], manifest["status"],
        tuple(_reference(producer, name, outputs[name], manifest_sha256) for name in order),
    )


def _collection_manifest(producer, name, storage):
    return {"contract_version": TASK_RESULT_VERSION, "identity": producer.to_dict(), "outputs": {name: storage}}


def _validate_item(kind, item, columns, source_snapshots):
    validate_json(item)
    if kind == "records-v1":
        validate_record(item, columns)
    elif kind == "source-set-v1":
        _sources([item])
        if canonical_bytes(item) not in source_snapshots.get(_source_key(item), ()):
            raise ResultContractError("result_source_not_in_lineage")
    elif kind == "evidence-set-v1":
        if type(item) is not dict or set(item) != {"evidence_id", "source", "text"}:
            raise ResultContractError("result_evidence_invalid")
        identifier(item["evidence_id"])
        if type(item["text"]) is not str:
            raise ResultContractError("result_evidence_invalid")
        _sources([item["source"]])
        if canonical_bytes(item["source"]) not in source_snapshots.get(_source_key(item["source"]), ()):
            raise ResultContractError("result_source_not_in_lineage")


def _validate_value(kind, value, completeness, source_snapshots):
    validate_json(value)
    if kind in _TEXT_KINDS:
        if type(value) is not str:
            raise ResultContractError("result_value_invalid")
        count = 1
    elif kind == "comparison-v1":
        expected_fields = {"left_document_id", "right_document_ids", "items", "failed_document_ids"}
        if type(value) is not dict or set(value) != expected_fields:
            raise ResultContractError("result_comparison_invalid")
        identifier(value["left_document_id"])
        for name in ("right_document_ids", "failed_document_ids", "items"):
            if type(value[name]) is not list:
                raise ResultContractError("result_comparison_invalid")
        targets = value["right_document_ids"]
        failed = value["failed_document_ids"]
        for document_id in targets + failed:
            identifier(document_id)
        completed = []
        for item in value["items"]:
            if type(item) is not dict or set(item) != {"right_document_id", "right_document_name", "text"}:
                raise ResultContractError("result_comparison_invalid")
            identifier(item["right_document_id"])
            identifier(item["right_document_name"])
            identifier(item["text"], limit=MAX_VALUE_BYTES)
            completed.append(item["right_document_id"])
        if (
            not targets or value["left_document_id"] in targets or len(set(targets)) != len(targets)
            or len(set(failed + completed)) != len(failed + completed) or set(failed + completed) != set(targets)
            or not set([value["left_document_id"], *targets]).issubset({key[0] for key in source_snapshots})
            or completeness.expected_count != len(targets)
            or (completeness.status == "complete" and failed)
        ):
            raise ResultContractError("result_comparison_incomplete")
        count = len(completed)
    elif kind == IMAGE_ASSET_KIND:
        validate_image_asset_value(value)
        count = 1
    else:
        count = 1
    if completeness.actual_count != count:
        raise ResultContractError("result_count_invalid")
    return count


class OrchestrationResults:
    """A small facade over an injected WorkflowResultStore, with no client factory."""

    def __init__(self, store, access, *, max_result_bytes=None):
        if type(access) is not OrchestrationResultAccess:
            raise ResultContractError("result_access_reader_required")
        self.store = store
        self.access = access
        self.max_result_bytes = store.max_size_bytes if max_result_bytes is None else max_result_bytes
        integer(self.max_result_bytes, minimum=1)
        self._read_operation = ContextVar("orchestration_result_read", default=None)
        # Seconds between two checks made while one result is being read, section by section.
        self.section_check_interval = RESULT_SECTION_CHECK_SECONDS
        self.monotonic = time.monotonic
        # How many checks this service made and how many a read in progress did not need.
        self.checks_made = 0
        self.checks_paced = 0

    @contextmanager
    def read_operation(self):
        """Bound one synchronous projection, with fresh authority and commits before return.

        Coalesce immutable manifests, lineage work and initial authority reads. Final
        validation uses live authority, without positive-authority reuse. Never span
        a provider call, wait, write or publication. Nested projections share the
        boundary; escaped readers and copied contexts cannot retain its authority.
        """
        if _current_read_operation(self._read_operation) is not None:
            yield
            return
        operation = _ResultReadOperation()
        token = self._read_operation.set(operation)
        authority_token = self.access._read_operation.set(operation)
        fresh = None
        try:
            yield
            # Discard every authority snapshot before checking the complete read set again.
            fresh = _ResultReadOperation()
            self._read_operation.set(fresh)
            self.access._read_operation.set(None)
            for reference in operation.references.values():
                self._load_manifest(reference)
            for (producer, _, current), (lineage, _) in operation.lineages.items():
                self._authorize_lineage(producer, lineage, force_current=current)
            for producer in operation.producers:
                self.access.authorize_producer(producer)
        finally:
            operation.active = False
            if fresh is not None:
                fresh.active = False
            self.access._read_operation.reset(authority_token)
            self._read_operation.reset(token)

    @contextmanager
    def single_check(self):
        """One check of a result and everything it was prepared from, read once each.

        A result's check authorizes its producer, then every result in its lineage, and
        each of those read the conversation and its run again: four reads a result, though
        the conversation is one document and a turn's results share a few runs. Inside this
        boundary each document and manifest is asked for once. Nothing is kept by the
        boundary when it ends, so the next check asks for everything again: this removes
        repeats within one check, never a check. It spans no write and no wait, and nests
        inside a bounded read without changing it.

        What answers those requests decides how often storage is read. The result access
        accepts its confirmation of the conversation and the run of the last
        ``CONFIRMATION_SECONDS`` (from 1.0.163). The result store accepts its confirmation of
        the result's analysis guard, and reads the result's commit row, manifest record and
        descriptor, which are created once, a single time a store (from 1.0.165).
        """
        if _current_read_operation(self._read_operation) is not None:
            yield
            return
        operation = _ResultReadOperation()
        token = self._read_operation.set(operation)
        authority_token = self.access._read_operation.set(operation)
        try:
            yield
        finally:
            operation.active = False
            self.access._read_operation.reset(authority_token)
            self._read_operation.reset(token)

    def lineage_names_external_source(self, references):
        """Whether one of these retained results, or a result it was prepared from, names an
        external source (an agent, an action, memory, the web).

        An external source is authorized against the signed-in user's session on every read, so
        a result that names one cannot be read by work that has no session. Manifests only: no
        content is read and nothing is authorized beyond each producer's run and conversation.
        """
        pending, seen = list(references), set()
        while pending:
            reference = pending.pop()
            if type(reference) is not ResultRef:
                raise ResultContractError("result_reference_invalid")
            key = reference.producer, reference.manifest_sha256
            if key in seen:
                continue
            if len(seen) >= MAX_LINEAGE_RESULTS:
                raise ResultContractError("result_lineage_limit")
            seen.add(key)
            lineage = self._load_manifest(reference)["lineage"]
            parents = _lineage(lineage)
            if lineage.get("external_sources"):
                return True
            pending.extend(parents)
        return False

    def _load_manifest(self, reference):
        """A retained result's descriptor, after its producer's check.

        Each open, recheck and lineage check of a result calls this: about a hundred times an
        attempt for the same few results. The store reads the result's guard once an interval
        and its create-once records once (``load_committed_orchestration_result``, from 1.0.165).
        """
        self.access.authorize_producer(reference.producer)
        operation = _current_read_operation(self._read_operation)
        key = reference.producer, reference.manifest_sha256
        if operation is not None and key in operation.manifests:
            manifest = operation.manifests[key]
        else:
            manifest = self.store.load_committed_orchestration_result(
                *_producer_arguments(reference.producer), reference.manifest_sha256,
            )
        task = _task_result(manifest, reference.manifest_sha256)
        if task.producer != reference.producer or task.output(reference.output_name) != reference:
            raise ResultContractError("result_reference_mismatch")
        if operation is not None:
            if key not in operation.manifests and len(operation.manifests) >= MAX_LINEAGE_RESULTS:
                raise ResultContractError("result_lineage_limit")
            operation.manifests[key] = deepcopy(manifest)
            operation.references[key] = reference
        return manifest

    def _authorize_lineage(self, producer, lineage, *, for_write=False, force_current=False, active=None, visited=None):
        """Check the producer chain and lineage integrity, never the source documents.

        A retained result takes its access from its conversation and run. Its recorded
        sources are provenance: they bound which source and evidence items its outputs
        may name, but they are not read again. External (agent, action, memory and web)
        sources keep their own current checks.
        """
        self.access.authorize_producer(producer, for_write=for_write)
        parents = _lineage(lineage)
        current = force_current or lineage["source_policy"] == "current"
        operation = None if for_write else _current_read_operation(self._read_operation)
        lineage_key = producer, canonical_bytes(lineage), current
        if operation is not None and lineage_key in operation.lineages:
            return deepcopy(operation.lineages[lineage_key][1])
        source_snapshots = {
            _source_key(source): {canonical_bytes(source)} for source in lineage["sources"]
        }
        changed, external_sources = self.access.authorize_external_sources(
            producer, lineage.get("external_sources", []), require_snapshot=current,
        )
        active = set() if active is None else active
        visited = {} if visited is None else visited
        for parent in parents:
            if parent.producer == producer:
                raise ResultContractError("result_lineage_cycle")
            parent.completeness.require_readable(allow_partial=lineage["allow_partial_inputs"])
            key = (parent.producer, parent.manifest_sha256, current)
            if key in active:
                raise ResultContractError("result_lineage_cycle")
            if len(active) + len(visited) >= MAX_LINEAGE_RESULTS:
                raise ResultContractError("result_lineage_limit")
            manifest = self._load_manifest(parent)
            if key not in visited:
                active.add(key)
                try:
                    visited[key] = self._authorize_lineage(
                        parent.producer, manifest["lineage"], force_current=current, active=active, visited=visited,
                    )
                finally:
                    active.remove(key)
            parent_changed, parent_snapshots, parent_external = visited[key]
            changed = changed or parent_changed
            for source_key, snapshots in parent_snapshots.items():
                source_snapshots.setdefault(source_key, set()).update(snapshots)
            external_sources.update(parent_external)
            if len(external_sources) > MAX_LINEAGE_RESULTS:
                raise ResultContractError("result_lineage_limit")
        result = changed, source_snapshots, external_sources
        if operation is not None:
            operation.lineages[lineage_key] = deepcopy((lineage, result))
        return result

    def persist_task_result(
        self, *, producer, role, status, outputs, sources, origin, guard_token,
        upstream=(), source_policy="current", allow_partial_inputs=False, input_fingerprint=None,
        external_sources=(),
    ):
        """Retain final data/diagnostics and return only immutable named descriptors.

        Collection values can be one-pass iterators. Every write is private and
        fenced; only the last, immutable server commit makes a descriptor readable.
        A pending/invalid descriptor is retained honestly but is not consumable.
        """
        if _current_read_operation(self._read_operation) is not None:
            raise ResultContractError("result_read_only")
        if type(producer) is not ProducerIdentity:
            raise ResultContractError("result_producer_invalid")
        validate_result_role(producer, role)
        choice(status, RESULT_STATES)
        identifier(guard_token)
        if type(outputs) not in (list, tuple) or not 1 <= len(outputs) <= MAX_OUTPUTS:
            raise ResultContractError("result_outputs_invalid")
        if any(type(output) is not NamedOutput for output in outputs):
            raise ResultContractError("result_outputs_invalid")
        if input_fingerprint is not None:
            digest(input_fingerprint)
            if status not in {"complete", "partial"}:
                raise ResultContractError("result_receipt_not_terminal")
        if len({output.name for output in outputs}) != len(outputs):
            raise ResultContractError("result_duplicate_output")
        if type(upstream) not in (list, tuple) or any(type(parent) is not ResultRef for parent in upstream):
            raise ResultContractError("result_lineage_invalid")
        lineage = {
            "origin": origin, "source_policy": source_policy, "sources": deepcopy(sources),
            "upstream": [parent.to_dict() for parent in upstream], "allow_partial_inputs": allow_partial_inputs,
        }
        external_bindings = self.access.admit_external_sources(external_sources)
        if external_bindings:
            lineage.update(version=EXTERNAL_LINEAGE_VERSION, external_sources=external_bindings)
        parents = _lineage(lineage)
        if any(parent.completeness.status == "partial" for parent in parents) and any(
            output.completeness.status == "complete" for output in outputs
        ):
            raise ResultContractError("result_partial_promoted")
        _, source_snapshots, _ = self._authorize_lineage(producer, lineage, for_write=True)
        if status == "complete" and any(output.completeness.status != "complete" for output in outputs):
            raise ResultContractError("result_incomplete")
        self.store.prepare_orchestration_result(*_producer_arguments(producer), guard_token=guard_token)
        budget = CollectionWriteBudget(self.max_result_bytes)

        def save(section):
            self._authorize_lineage(producer, lineage, for_write=True)
            return self.store.save_orchestration(
                *_producer_arguments(producer), section, guard_token=guard_token, require_analysis_guard=True,
            )

        stored_outputs = {}
        for output in outputs:
            writer = RecordTreeWriter(
                producer.to_dict(), output.name, "records", save,
                max_result_bytes=self.max_result_bytes, contract_version=TASK_RESULT_VERSION, budget=budget,
            )
            content_digest = hashlib.sha256()
            size_bytes = 0

            def account(data):
                nonlocal size_bytes
                content_digest.update(data)
                size_bytes += len(data)
                if output.kind == "comparison-v1" and size_bytes > MAX_VALUE_BYTES:
                    raise ResultContractError("result_comparison_too_large")

            if output.kind in _COLLECTION_KINDS:
                if not isinstance(output.value, Iterable) or isinstance(output.value, (str, bytes, dict)):
                    raise ResultContractError("result_records_invalid")
                account(b"[")
                count = 0
                identities = set()
                for item in output.value:
                    if count >= output.completeness.actual_count:
                        raise ResultContractError("result_count_invalid")
                    encoded = canonical_bytes(item)
                    item = json.loads(encoded)
                    _validate_item(output.kind, item, output.columns, source_snapshots)
                    if output.kind != "records-v1":
                        key = item["evidence_id"] if output.kind == "evidence-set-v1" else _source_key(item)
                        if key in identities:
                            raise ResultContractError("result_duplicate_item")
                        identities.add(key)
                    if count:
                        account(b",")
                    account(encoded)
                    writer.append(item)
                    count += 1
                account(b"]")
                if count != output.completeness.actual_count:
                    raise ResultContractError("result_count_invalid")
            else:
                count = _validate_value(output.kind, output.value, output.completeness, source_snapshots)
                if output.kind in _TEXT_KINDS:
                    for offset in range(0, len(output.value), 4096):
                        text = output.value[offset:offset + 4096]
                        account(text.encode("utf-8"))
                        writer.append({"text": text})
                else:
                    encoder = json.JSONEncoder(
                        ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"),
                    )
                    for text in _value_records(encoder.iterencode(output.value)):
                        account(text.encode("ascii"))
                        writer.append({"data": text})
            stored_outputs[output.name] = {
                "kind": output.kind, "columns": [column.to_dict() for column in output.columns],
                "completeness": output.completeness.to_dict(), "content_sha256": content_digest.hexdigest(),
                "size_bytes": size_bytes, "item_count": count, "storage": writer.finish(),
                "character_count": len(output.value) if output.kind in _TEXT_KINDS else None,
            }
        manifest = {
            "version": TASK_RESULT_VERSION, "producer": producer.to_dict(), "role": role, "status": status,
            "lineage": lineage, "outputs": stored_outputs,
        }
        if input_fingerprint is not None or external_bindings:
            manifest.update(
                version=RESULT_MANIFEST_VERSION, input_fingerprint=input_fingerprint,
                output_order=list(stored_outputs),
            )
        encoded = canonical_bytes(manifest)
        result = _task_result(manifest, hashlib.sha256(encoded).hexdigest())
        reference = budget.save_section(manifest, save, max_section_bytes=MAX_DESCRIPTOR_BYTES)
        if reference["sha256"] != result.outputs[0].manifest_sha256:
            raise ResultContractError("result_digest_invalid")
        self._authorize_lineage(producer, lineage, for_write=True)
        receipt_options = (
            {"producer": producer, "input_fingerprint": input_fingerprint} if input_fingerprint is not None else {}
        )
        self.store.commit_orchestration_result(
            *_producer_arguments(producer), reference, guard_token=guard_token, **receipt_options,
        )
        self._authorize_lineage(producer, lineage, for_write=True)
        return result

    def recover_task_result(self, *, producer, input_fingerprint):
        """Recover one committed terminal result before replaying any producer work."""
        self.access.authorize_producer(producer)
        digest(input_fingerprint)
        receipt = self.store.load_orchestration_result_receipt(producer, input_fingerprint)
        if receipt is None:
            self.access.authorize_producer(producer)
            return None
        manifest_sha256, manifest = receipt
        task = _task_result(manifest, manifest_sha256)
        if task.producer != producer or task.status not in {"complete", "partial"}:
            raise ResultContractError("result_receipt_invalid")
        self._authorize_lineage(producer, manifest["lineage"])
        for reference in task.outputs:
            if reference.completeness.status not in {"complete", "partial"}:
                continue
            reader = self.open_result(reference, allow_partial=True)
            if reference.kind in _COLLECTION_KINDS:
                values = reader.iter_items()
            elif reference.kind in _TEXT_KINDS:
                values = reader.iter_text()
            else:
                values = reader.iter_value_bytes()
            for _ in values:
                pass
        self._authorize_lineage(producer, manifest["lineage"])
        return task

    def open_result(self, reference, *, allow_partial=False, require_current_sources=False):
        """Open a retained result after its producer and lineage checks.

        ``require_current_sources`` applies the current-version rule to external sources
        only. The documents a result was produced from are provenance and are not reread.
        """
        if type(reference) is not ResultRef or type(require_current_sources) is not bool:
            raise ResultContractError("result_reference_untrusted")
        reference.completeness.require_readable(allow_partial=allow_partial)
        with self.single_check():
            manifest = self._load_manifest(reference)
            self._authorize_lineage(
                reference.producer, manifest["lineage"], force_current=require_current_sources,
            )
        return OrchestrationResultReader(
            self, reference, manifest, allow_partial=allow_partial, require_current_sources=require_current_sources,
        )

    def resolve_input(self, spec, *, consumer, task_results, existing_results=None):
        """Resolve only server-selected task outputs or admitted same-conversation aliases."""
        if type(spec) is not InputSpec or type(consumer) is not ProducerIdentity or type(task_results) is not dict:
            raise ResultContractError("result_binding_invalid")
        self.access.authorize_producer(consumer)
        binding = spec.binding
        if binding.existing_result is not None:
            catalog = {} if existing_results is None else existing_results
            if type(catalog) is not dict:
                raise ResultContractError("result_reference_untrusted")
            reference = catalog.get(binding.existing_result)
            if type(reference) is not ResultRef:
                raise ResultContractError("result_reference_untrusted")
        else:
            task = task_results.get(binding.step_id)
            if type(task) is not TaskResult:
                raise ResultContractError("result_producer_missing")
            if (
                task.producer.step_id != binding.step_id or binding.step_id == consumer.step_id
                or any(
                    getattr(task.producer, key) != getattr(consumer, key)
                    for key in ("user_id", "conversation_id", "run_id", "attempt_index")
                )
            ):
                raise ResultContractError("result_attempt_mismatch")
            reference = task.output(binding.output_name)
        if reference.producer == consumer:
            raise ResultContractError("result_binding_cycle")
        if reference.kind not in spec.kinds:
            raise ResultContractError("result_kind_incompatible")
        return self.open_result(reference, allow_partial=spec.allow_partial)


class OrchestrationResultReader:
    """Full readers verify the last item, declared counts, and the complete digest.

    ``kind == 'records'``, ``record_count``, ``iter_records()`` and ``recheck()``
    implement GeneratedRecordExportSource without importing a renderer.
    """

    def __init__(self, service, reference, manifest, *, allow_partial, require_current_sources):
        self._service = service
        self.reference = reference
        self._manifest = deepcopy(manifest)
        self._allow_partial = allow_partial
        self._require_current_sources = require_current_sources
        self.result_kind = reference.kind
        self.kind = "records" if reference.kind == "records-v1" else reference.kind
        self.record_count = reference.item_count if self.kind == "records" else None
        self.character_count = reference.character_count
        self.columns = reference.columns
        self.completeness = reference.completeness
        self._source_snapshots = {}
        self._external_sources = set()
        self._changed = False
        self._last_check = None

    def recheck(self):
        self.reference.completeness.require_readable(allow_partial=self._allow_partial)
        with self._service.single_check():
            self._service._load_manifest(self.reference)
            self._changed, self._source_snapshots, self._external_sources = self._service._authorize_lineage(
                self.reference.producer, self._manifest["lineage"],
                force_current=self._require_current_sources,
            )
        self._service.checks_made += 1
        self._last_check = self._service.monotonic()

    def _recheck_while_reading(self):
        """The check between two stored sections of one read, at most once an interval.

        A read is checked when it starts and again before its receipt is given, so nothing
        is handed on from a result whose access went away meanwhile. Checking before every
        section as well made a result stored in many sections spend its read authorizing.
        """
        if (
            self._last_check is None
            or self._service.monotonic() - self._last_check >= self._service.section_check_interval
        ):
            self.recheck()
        else:
            self._service.checks_paced += 1

    def metadata(self):
        self.recheck()
        metadata = {
            "reference": self.reference.to_dict(), "source_count": len(self._source_snapshots),
            "source_snapshot_changed": self._changed, "origin": self._manifest["lineage"]["origin"],
            "source_policy": self._manifest["lineage"]["source_policy"],
        }
        if self._manifest["version"] == RESULT_MANIFEST_VERSION:
            metadata["input_fingerprint"] = self._manifest["input_fingerprint"]
        if self._external_sources:
            metadata.update(
                external_source_count=len({reference.identity() for reference in self._external_sources}),
                external_sources=deepcopy(self._manifest["lineage"].get("external_sources", [])),
            )
        return metadata

    def upstream_references(self):
        """The exact retained inputs this result was prepared from, after current access checks."""
        self.recheck()
        return tuple(ResultRef.from_dict(item) for item in self._manifest["lineage"]["upstream"])

    def lineage_sources(self):
        """The workspace documents this result was prepared from, after current access checks.

        Only these may be read again for it; a merged file is assembled from exactly them.
        """
        self.recheck()
        return deepcopy(self._manifest["lineage"]["sources"])

    def _collection(self):
        output = self._manifest["outputs"][self.reference.output_name]
        return _collection_manifest(self.reference.producer, self.reference.output_name, output["storage"])

    def _load_section(self, reference):
        self._recheck_while_reading()
        if type(reference) is not dict or type(reference.get("size_bytes")) is not int:
            raise ResultContractError("result_reference_untrusted")
        if reference["size_bytes"] > MAX_VALUE_BYTES:
            raise ResultContractError("result_section_too_large")
        return self._service.store.load_orchestration(*_producer_arguments(self.reference.producer), reference)

    def _items(self):
        self.recheck()
        yield from iter_record_tree(self._collection(), self.reference.output_name, self._load_section)

    def iter_items(self):
        if self.result_kind not in _COLLECTION_KINDS:
            raise ResultContractError("result_kind_incompatible")
        content_digest, size, count = hashlib.sha256(b"["), 1, 0
        identities = set()
        for item in self._items():
            _validate_item(self.result_kind, item, self.columns, self._source_snapshots)
            if self.result_kind != "records-v1":
                key = item["evidence_id"] if self.result_kind == "evidence-set-v1" else _source_key(item)
                if key in identities:
                    raise ResultContractError("result_duplicate_item")
                identities.add(key)
            encoded = (b"," if count else b"") + canonical_bytes(item)
            content_digest.update(encoded)
            size += len(encoded)
            count += 1
            if count > self.reference.item_count:
                raise ResultContractError("result_content_integrity")
            yield deepcopy(item)
        content_digest.update(b"]")
        self._verify(content_digest, size + 1, count)

    def iter_records(self):
        if self.result_kind != "records-v1":
            raise ResultContractError("result_kind_incompatible")
        for record in self.iter_items():
            yield {column.name: record[column.name] for column in self.columns}

    def _verify(self, content_digest, size, count):
        if (
            content_digest.hexdigest() != self.reference.content_sha256
            or size != self.reference.size_bytes or count != self.reference.item_count
        ):
            raise ResultContractError("result_content_integrity")
        self.recheck()

    def iter_text(self):
        if self.result_kind not in _TEXT_KINDS:
            raise ResultContractError("result_kind_incompatible")
        content_digest, size, characters = hashlib.sha256(), 0, 0
        for item in self._items():
            if type(item) is not dict or set(item) != {"text"} or type(item["text"]) is not str:
                raise ResultContractError("result_value_invalid")
            data = item["text"].encode("utf-8")
            content_digest.update(data)
            size += len(data)
            characters += len(item["text"])
            yield item["text"]
        if characters != self.character_count:
            raise ResultContractError("result_content_integrity")
        self._verify(content_digest, size, 1)

    def iter_value_bytes(self):
        if self.result_kind not in _VALUE_KINDS:
            raise ResultContractError("result_kind_incompatible")
        content_digest, size = hashlib.sha256(), 0
        comparison = bytearray() if self.result_kind == "comparison-v1" else None
        for item in self._items():
            if (
                type(item) is not dict or set(item) != {"data"} or type(item["data"]) is not str
                or not item["data"].isascii()
            ):
                raise ResultContractError("result_value_invalid")
            data = item["data"].encode("ascii")
            content_digest.update(data)
            size += len(data)
            if comparison is not None:
                if size > MAX_VALUE_BYTES:
                    raise ResultContractError("result_comparison_too_large")
                comparison.extend(data)
            yield data
        if comparison is not None:
            _validate_value(self.result_kind, json.loads(comparison), self.completeness, self._source_snapshots)
        self._verify(content_digest, size, self.reference.item_count)

    def _materialization_limit(self, max_bytes):
        integer(max_bytes, minimum=1)
        if max_bytes > MAX_VALUE_BYTES or self.reference.size_bytes > max_bytes:
            raise ResultContractError("result_requires_streaming")

    def read_text(self, *, max_bytes=MAX_VALUE_BYTES):
        self._materialization_limit(max_bytes)
        return "".join(self.iter_text())

    def read_value(self, *, max_bytes=MAX_VALUE_BYTES):
        self._materialization_limit(max_bytes)
        value = json.loads(b"".join(self.iter_value_bytes()))
        _validate_value(self.result_kind, value, self.completeness, self._source_snapshots)
        return value

    def preview(self, *, max_items=3, max_bytes=4096):
        """Inspection only: never a full-reader replacement or an integrity receipt."""
        integer(max_items, minimum=1)
        integer(max_bytes, minimum=1)
        if max_items > MAX_PREVIEW_ITEMS or max_bytes > MAX_PREVIEW_BYTES:
            raise ResultContractError("result_preview_limit")
        if self.result_kind in _COLLECTION_KINDS and max_bytes < 2:
            raise ResultContractError("result_preview_limit")
        self.recheck()
        if self.result_kind in _COLLECTION_KINDS:
            rows, total = read_result_records(
                self._collection(), self.reference.output_name, self._load_section, limit=max_items,
            )
            value = []
            for row in rows:
                _validate_item(self.result_kind, row, self.columns, self._source_snapshots)
                if len(canonical_bytes([*value, row])) > max_bytes:
                    break
                value.append(row)
            truncated = len(value) != total
        else:
            fragments = self.iter_text() if self.result_kind in _TEXT_KINDS else (
                chunk.decode("ascii") for chunk in self.iter_value_bytes()
            )
            parts, size, truncated = [], 0, False
            for fragment in fragments:
                encoded = fragment.encode("utf-8")
                if size + len(encoded) > max_bytes:
                    parts.append(encoded[:max_bytes - size].decode("utf-8", errors="ignore"))
                    truncated = True
                    break
                parts.append(fragment)
                size += len(encoded)
            value = "".join(parts)
        self.recheck()
        return {
            "kind": self.result_kind, "value": value, "preview": True,
            "truncated": truncated, "integrity_verified": False,
            "item_count": self.reference.item_count,
        }


class SavedAnalysisRecordSource:
    """Explicit public-values projection of an already authorized SavedAnalysisInput.

    Owners call load_orchestration_analysis_input(..., bounded=True) and inject its
    reader. The native manifest, full records, evidence, coverage and source
    snapshots remain intact; no arbitrary content becomes analyze-final-v1.
    """

    kind = "records"

    def __init__(self, reader, *, columns):
        validate_columns(columns, "records-v1")
        manifest = reader.manifest
        output = (manifest.get("outputs") or {}).get(manifest.get("authoritative_output")) or {}
        if (
            manifest.get("contract_version") != "analyze-final-v1" or output.get("kind") != "records"
            or (manifest.get("validation") or {}).get("status") != "valid"
            or (manifest.get("execution") or {}).get("status") != "succeeded"
        ):
            raise ResultContractError("result_native_analysis_incomplete")
        self.record_count = integer(manifest.get("record_count"))
        self.columns = columns
        self._reader = reader
        self.recheck()

    def recheck(self):
        self._reader.recheck()

    def metadata(self):
        self.recheck()
        return {
            **self._reader.metadata(),
            "coverage": deepcopy(self._reader.manifest.get("coverage") or {}),
            "sources": deepcopy((self._reader.manifest.get("analysis_access") or {}).get("sources") or []),
        }

    def iter_units(self):
        self.recheck()
        count = 0
        for unit in self._reader.iter_units():
            record = unit.get("record")
            if type(record) is not dict:
                raise ResultContractError("result_native_analysis_invalid")
            validate_record(record.get("values"), self.columns)
            count += 1
            if count > self.record_count:
                raise ResultContractError("result_count_invalid")
            yield deepcopy(unit)
        if count != self.record_count:
            raise ResultContractError("result_count_invalid")
        self.recheck()

    def iter_records(self):
        for unit in self.iter_units():
            values = unit["record"]["values"]
            yield {column.name: values[column.name] for column in self.columns}
