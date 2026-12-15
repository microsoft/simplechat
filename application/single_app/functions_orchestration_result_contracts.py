# functions_orchestration_result_contracts.py
"""Opt-in retained-result contracts, independent of application startup."""

import hashlib
import json
import math
import re
from dataclasses import dataclass, fields
from typing import ClassVar


TASK_RESULT_VERSION = "orchestration-task-result-v1"
RESULT_REF_VERSION = "orchestration-result-ref-v1"
INPUT_BINDING_VERSION = "orchestration-input-binding-v1"
COMPLETENESS_VERSION = "orchestration-completeness-v1"
AVAILABLE_INFORMATION_POLICY = "available_information"
NARRATIVE_READY_CHECK = "prepared_narrative_v1"
NARRATIVE_EXPORT_PROFILES = frozenset({
    "prepared_text_v1", "prepared_report_v1", "prepared_slide_deck_v1",
})
RESULT_MANIFEST_VERSION = "orchestration-result-manifest-v2"
RESULT_RECEIPT_VERSION = "orchestration-result-receipt-v1"
EXTERNAL_SOURCE_VERSION = "orchestration-external-source-v1"
EXTERNAL_LINEAGE_VERSION = "orchestration-lineage-v2"
EXTERNAL_SOURCE_TYPES = frozenset({"web", "url", "deep_research", "agent", "action", "fact_memory"})
MAX_EXTERNAL_SOURCES = 64
# Why current access to external sources was refused when no signed-in session can supply
# the actor's roles, for example in a background continuation.
EXTERNAL_SESSION_UNAVAILABLE_REASON = "external_identity_session_unavailable"
# Why a step's external results were not admitted while one of its invocations had no closing
# record: whether a run exists for it is unknown, so the step is retried (from 1.0.23).
EXTERNAL_INVOCATION_UNRESOLVED_REASON = "external_configuration_invocation_unresolved"
# A generated image kept for the answer and for files. The retained value describes the
# image; its bytes stay in the conversation's image message and are read only by the
# server-owned image resolver after checking this digest.
IMAGE_ASSET_KIND = "image-asset-v1"
IMAGE_ASSET_VERSION = "orchestration-image-asset-v1"
RESULT_KINDS = frozenset({
    "records-v1", "text-v1", "markdown-v1", "structured-v1",
    "evidence-set-v1", "source-set-v1", "comparison-v1", IMAGE_ASSET_KIND,
})
RESULT_STATES = frozenset({"pending", "partial", "complete", "invalid", "cancelled", "failed", "unavailable"})
RESULT_ROLES = frozenset({"gather", "reason", "render"})
REASON_CAPABILITIES = frozenset({
    "document_analyze", "document_compare", "tabular_analyze", "tabular_merge", "document_merge",
})
MAX_OUTPUTS = 32
# The columns one records result may declare. A calculation's output holds up to 500 fields
# from 1.0.55 (RELATIONAL_OUTPUT_FIELDS_MAX in functions_tabular_relational); 256 here refused
# a wider output when it was retained, after it had been computed. The names and types of the
# columns are bounded again by the descriptor that holds them (MAX_DESCRIPTOR_BYTES).
MAX_COLUMNS = 500
MAX_BINDING_STEPS = 64
MAX_DESCRIPTOR_BYTES = 128 * 1024
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_COLUMN_TYPES = frozenset({"string", "integer", "number", "boolean", "object", "array", "json"})
_OPAQUE_REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")


class ResultContractError(ValueError):
    """Invalid data is never repaired into a different successful result."""

    def __init__(self, code="result_contract_invalid", *, rule=None, diagnostics=None):
        self.code = code
        self.rule = rule
        self.diagnostics = diagnostics or {}
        super().__init__("The orchestration result or input binding is invalid.")


class ResultNotReadyError(ResultContractError):
    def __init__(self, status=None, *, preview=False, code="result_not_ready"):
        self.status = status
        self.preview = preview is True
        super().__init__(code)


class PartialInputNotAcceptedError(ResultNotReadyError):
    """A complete-only input was bound to a partial producer result; nothing was read."""

    def __init__(self, reference=None, *, producer_step_id=None):
        super().__init__("partial", code="input_partial_not_accepted")
        producer = getattr(reference, "producer", None)
        completeness = getattr(reference, "completeness", None)
        coverage = getattr(completeness, "coverage", None)
        self.producer_step_id = producer_step_id or getattr(producer, "step_id", None)
        self.producer_capability_id = getattr(producer, "capability_id", None)
        self.expected_count = getattr(completeness, "expected_count", None)
        self.actual_count = getattr(completeness, "actual_count", None)
        self.coverage_expected = getattr(coverage, "expected", None)
        self.coverage_completed = getattr(coverage, "completed", None)
        self.limitation_count = len(getattr(completeness, "limitations", None) or ())


def identifier(value, *, limit=1024):
    if type(value) is not str or not value.strip() or value != value.strip():
        raise ResultContractError("result_identity_invalid")
    try:
        size = len(value.encode("utf-8"))
    except UnicodeError as exc:
        raise ResultContractError("result_identity_invalid") from exc
    if size > limit:
        raise ResultContractError("result_identity_invalid")
    return value


def output_name(value):
    if type(value) is not str or _NAME.fullmatch(value) is None:
        raise ResultContractError("result_name_invalid")
    return value


def digest(value):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise ResultContractError("result_digest_invalid")
    return value


def integer(value, *, minimum=0):
    if type(value) is not int or not minimum <= value < 2 ** 63:
        raise ResultContractError("result_count_invalid")
    return value


def choice(value, options):
    if type(value) is not str or value not in options:
        raise ResultContractError()
    return value


def validate_json(value, depth=0):
    if depth > 64:
        raise ResultContractError("result_json_invalid")
    if value is None or type(value) in (str, bool, int):
        if type(value) is str:
            try:
                value.encode("utf-8")
            except UnicodeError as exc:
                raise ResultContractError("result_json_invalid") from exc
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for child in value:
            validate_json(child, depth + 1)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for key, child in value.items():
            validate_json(key, depth + 1)
            validate_json(child, depth + 1)
        return
    raise ResultContractError("result_json_invalid")


def canonical_bytes(value):
    validate_json(value)
    return json.dumps(
        value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"),
    ).encode("ascii")


def canonical_digest(value):
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def _tuple(value, item_type, *, maximum):
    if type(value) is not tuple or len(value) > maximum or any(type(item) is not item_type for item in value):
        raise ResultContractError()


def _list(value):
    if type(value) is not list:
        raise ResultContractError()
    return value


def _wire(value):
    if isinstance(value, _Contract):
        return value.to_dict()
    if type(value) is tuple:
        return [_wire(item) for item in value]
    return value


class _Contract:
    VERSION: ClassVar[str | None] = None

    def to_dict(self):
        value = {field.name: _wire(getattr(self, field.name)) for field in fields(self)}
        if self.VERSION is not None:
            value = {"version": self.VERSION, **value}
        return value

    @classmethod
    def _values(cls, value):
        expected = {field.name for field in fields(cls)}
        if cls.VERSION is not None:
            expected.add("version")
        if type(value) is not dict or set(value) != expected:
            raise ResultContractError()
        if cls.VERSION is not None and value["version"] != cls.VERSION:
            raise ResultContractError("result_version_unsupported")
        return {key: item for key, item in value.items() if key != "version"}


@dataclass(frozen=True)
class ProducerIdentity(_Contract):
    user_id: str
    conversation_id: str
    run_id: str
    attempt_index: int
    step_id: str
    capability_id: str
    contract_version: str

    def __post_init__(self):
        for name in ("user_id", "conversation_id", "run_id", "step_id", "capability_id", "contract_version"):
            identifier(getattr(self, name))
        integer(self.attempt_index, minimum=1)

    @classmethod
    def from_dict(cls, value):
        return cls(**cls._values(value))


def result_receipt_binding(producer, input_fingerprint):
    if type(producer) is not ProducerIdentity:
        raise ResultContractError("result_producer_invalid")
    digest(input_fingerprint)
    return {
        "version": RESULT_RECEIPT_VERSION, "producer": producer.to_dict(),
        "input_fingerprint": input_fingerprint,
    }


@dataclass(frozen=True)
class ExternalSourceRef(_Contract):
    source_type: str
    capability_id: str
    reference_id: str
    audience: str
    content_sha256: str | None = None
    source_revision: str | None = None
    VERSION = EXTERNAL_SOURCE_VERSION

    def __post_init__(self):
        choice(self.source_type, EXTERNAL_SOURCE_TYPES)
        for value in (self.capability_id, self.reference_id, self.audience):
            if type(value) is not str or _OPAQUE_REFERENCE.fullmatch(value) is None:
                raise ResultContractError("result_external_identity_invalid")
        if self.content_sha256 is None and self.source_revision is None:
            raise ResultContractError("result_external_snapshot_required")
        if self.content_sha256 is not None:
            digest(self.content_sha256)
        if self.source_revision is not None:
            identifier(self.source_revision, limit=256)
            if any(ord(character) < 32 or ord(character) == 127 for character in self.source_revision):
                raise ResultContractError("result_external_snapshot_invalid")

    @classmethod
    def from_dict(cls, value):
        return cls(**cls._values(value))

    def identity(self):
        return self.source_type, self.capability_id, self.reference_id, self.audience


def validate_result_role(producer, role):
    if type(producer) is not ProducerIdentity:
        raise ResultContractError("result_producer_invalid")
    choice(role, RESULT_ROLES)
    if producer.capability_id in REASON_CAPABILITIES and role != "reason":
        raise ResultContractError("result_role_mismatch")


@dataclass(frozen=True)
class Coverage(_Contract):
    expected: int | None
    completed: int
    unit: str

    def __post_init__(self):
        integer(self.completed)
        if self.expected is not None:
            integer(self.expected)
            if self.completed > self.expected:
                raise ResultContractError("result_coverage_invalid")
        choice(self.unit, {"sources", "work_units", "records", "items"})

    @classmethod
    def from_dict(cls, value):
        return cls(**cls._values(value))


@dataclass(frozen=True)
class Completeness(_Contract):
    status: str
    expected_count: int | None
    actual_count: int
    coverage: Coverage
    validation: str
    checks: tuple[str, ...]
    limitations: tuple[str, ...]
    preview: bool = False
    VERSION = COMPLETENESS_VERSION

    def __post_init__(self):
        choice(self.status, RESULT_STATES)
        choice(self.validation, {"valid", "partial", "invalid", "pending", "not_validated"})
        integer(self.actual_count)
        if self.expected_count is not None:
            integer(self.expected_count)
            if self.actual_count > self.expected_count:
                raise ResultContractError("result_count_invalid")
        if type(self.coverage) is not Coverage or type(self.preview) is not bool:
            raise ResultContractError()
        for value in (self.checks, self.limitations):
            _tuple(value, str, maximum=32)
            for item in value:
                identifier(item, limit=1024)
        if self.status == "complete" and (
            self.preview or self.validation != "valid" or not self.checks
            or self.expected_count != self.actual_count or self.coverage.expected is None
            or self.coverage.expected != self.coverage.completed
        ):
            raise ResultContractError("result_incomplete")
        if self.status == "partial" and (
            self.preview or self.validation not in {"valid", "partial"} or not self.limitations
        ):
            raise ResultContractError("result_partial_unqualified")

    def require_readable(self, *, allow_partial=False):
        if type(allow_partial) is not bool:
            raise ResultContractError()
        if self.preview or self.status not in ({"complete", "partial"} if allow_partial else {"complete"}):
            raise ResultNotReadyError(self.status, preview=self.preview)

    @classmethod
    def from_dict(cls, value):
        values = cls._values(value)
        values["coverage"] = Coverage.from_dict(values["coverage"])
        values["checks"] = tuple(_list(values["checks"]))
        values["limitations"] = tuple(_list(values["limitations"]))
        return cls(**values)


@dataclass(frozen=True)
class RecordColumn(_Contract):
    name: str
    value_type: str
    nullable: bool = False

    def __post_init__(self):
        identifier(self.name, limit=256)
        choice(self.value_type, _COLUMN_TYPES)
        if type(self.nullable) is not bool:
            raise ResultContractError("result_schema_invalid")

    @classmethod
    def from_dict(cls, value):
        return cls(**cls._values(value))


def validate_columns(columns, kind):
    _tuple(columns, RecordColumn, maximum=MAX_COLUMNS)
    if (kind == "records-v1" and not columns) or (kind != "records-v1" and columns):
        raise ResultContractError("result_schema_invalid")
    if len({column.name for column in columns}) != len(columns):
        raise ResultContractError("result_schema_invalid")


def holds_value(value):
    """Whether a record's cell holds a value: anything but null and the empty string (from 1.0.229).

    One rule for every count of filled cells: a retained table's per-column counts and a
    calculation's result review both read it.
    """
    return value is not None and value != ""


def validate_record(record, columns):
    if type(record) is not dict or set(record) != {column.name for column in columns}:
        raise ResultContractError("result_schema_invalid")
    validate_json(record)
    types = {
        "string": (str,), "integer": (int,), "number": (int, float),
        "boolean": (bool,), "object": (dict,), "array": (list,),
        "json": (str, int, float, bool, dict, list),
    }
    for column in columns:
        value = record[column.name]
        if value is None:
            if not column.nullable:
                raise ResultContractError("result_schema_invalid")
        elif type(value) not in types[column.value_type]:
            raise ResultContractError("result_schema_invalid")


_IMAGE_ASSET_FIELDS = frozenset({
    "version", "asset_id", "message_id", "title", "alt_text", "prompt", "mime_type",
    "size_bytes", "content_sha256", "model", "ai_generated",
})
_IMAGE_ASSET_MIME_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_IMAGE_MESSAGE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,255}\Z")
# Generation decodes every image and admits only these formats within these bounds, so each
# retained image can always be re-encoded into the PNG or JPEG rendition a document embeds.
MAX_IMAGE_ASSET_BYTES = 20 * 1024 * 1024
MAX_IMAGE_ASSET_PIXELS = 12_000_000


def _bounded_text(value, limit, *, required=False):
    if type(value) is not str or len(value) > limit or (required and not value.strip()):
        raise ResultContractError("result_image_asset_invalid")
    try:
        value.encode("utf-8")
    except UnicodeError as exc:
        raise ResultContractError("result_image_asset_invalid") from exc


def validate_image_asset_value(value):
    """The exact descriptor a generate_image step retains; never image bytes or a URL."""
    if type(value) is not dict or set(value) != _IMAGE_ASSET_FIELDS or value["version"] != IMAGE_ASSET_VERSION:
        raise ResultContractError("result_image_asset_invalid")
    output_name(value["asset_id"])
    if type(value["message_id"]) is not str or _IMAGE_MESSAGE_ID.fullmatch(value["message_id"]) is None:
        raise ResultContractError("result_image_asset_invalid")
    _bounded_text(value["title"], 200, required=True)
    _bounded_text(value["alt_text"], 300, required=True)
    _bounded_text(value["prompt"], 4000, required=True)
    _bounded_text(value["model"], 200)
    if value["mime_type"] not in _IMAGE_ASSET_MIME_TYPES or value["ai_generated"] is not True:
        raise ResultContractError("result_image_asset_invalid")
    if type(value["size_bytes"]) is not int or not 0 < value["size_bytes"] <= MAX_IMAGE_ASSET_BYTES:
        raise ResultContractError("result_image_asset_invalid")
    digest(value["content_sha256"])
    return value


@dataclass(frozen=True)
class ResultRef(_Contract):
    producer: ProducerIdentity
    output_name: str
    kind: str
    manifest_sha256: str
    content_sha256: str
    size_bytes: int
    item_count: int
    completeness: Completeness
    columns: tuple[RecordColumn, ...] = ()
    character_count: int | None = None
    # How many records hold a value in each column, in column order (from 1.0.229). Counted as
    # the records are written, for every records-v1 result written since; None for a result
    # written before, whose saved descriptor has no such member and keeps the digest it had.
    column_value_counts: tuple[int, ...] | None = None
    VERSION = RESULT_REF_VERSION

    def __post_init__(self):
        if type(self.producer) is not ProducerIdentity or type(self.completeness) is not Completeness:
            raise ResultContractError()
        output_name(self.output_name)
        choice(self.kind, RESULT_KINDS)
        digest(self.manifest_sha256)
        digest(self.content_sha256)
        integer(self.size_bytes)
        integer(self.item_count)
        if self.completeness.actual_count != self.item_count:
            raise ResultContractError("result_count_invalid")
        validate_columns(self.columns, self.kind)
        if self.column_value_counts is not None:
            if (
                self.kind != "records-v1" or type(self.column_value_counts) is not tuple
                or len(self.column_value_counts) != len(self.columns)
            ):
                raise ResultContractError("result_count_invalid")
            for count in self.column_value_counts:
                integer(count)
                if count > self.item_count:
                    raise ResultContractError("result_count_invalid")
        if self.kind in {"text-v1", "markdown-v1"}:
            integer(self.character_count)
            if not self.character_count <= self.size_bytes <= 4 * self.character_count:
                raise ResultContractError("result_count_invalid")
        elif self.character_count is not None:
            raise ResultContractError("result_count_invalid")
        if len(canonical_bytes(self.to_dict())) > MAX_DESCRIPTOR_BYTES:
            raise ResultContractError("result_descriptor_too_large")

    def to_dict(self):
        value = super().to_dict()
        if self.column_value_counts is None:
            # A result written before 1.0.229 keeps the exact descriptor, and so the digest,
            # every alias, lineage entry and receipt already holds.
            del value["column_value_counts"]
        return value

    def column_values(self):
        """``{column name: records holding a value}``, or None for a result written before 1.0.229."""
        if self.column_value_counts is None:
            return None
        return {column.name: count for column, count in zip(self.columns, self.column_value_counts)}

    @classmethod
    def from_dict(cls, value):
        if type(value) is dict and "column_value_counts" not in value:
            value = {**value, "column_value_counts": None}
        values = cls._values(value)
        values["producer"] = ProducerIdentity.from_dict(values["producer"])
        values["completeness"] = Completeness.from_dict(values["completeness"])
        values["columns"] = tuple(RecordColumn.from_dict(item) for item in _list(values["columns"]))
        counts = values["column_value_counts"]
        if counts is not None:
            values["column_value_counts"] = tuple(_list(counts))
        return cls(**values)


def is_narrative_output(specification):
    """Only explicit narrative representations, never a partial record export."""
    return type(specification) is dict and (
        specification.get("kind") in {"text-v1", "markdown-v1"}
        or (
            specification.get("kind") == "structured-v1"
            and specification.get("profile") == "prepared_slide_deck_v1"
        )
    )


def uses_available_information(step):
    outputs = step.get("outputs") if type(step) is dict else None
    return (
        type(step) is dict and step.get("capability_id") == "compose"
        and (step.get("arguments") or {}).get("response_policy") == AVAILABLE_INFORMATION_POLICY
        and type(outputs) is list and bool(outputs) and all(is_narrative_output(item) for item in outputs)
    )


def narrative_result_ready(reference, *, profile=None):
    """Readiness attested by the owning producer and bound to its immutable manifest.

    This does not change evidence completeness or authorize a source read. Callers must
    still open the exact reference with its result owner and exhaust its content.
    """
    if (
        type(reference) is not ResultRef or reference.completeness.preview
        or reference.completeness.status not in {"complete", "partial"}
        or NARRATIVE_READY_CHECK not in reference.completeness.checks
    ):
        return False
    producer = reference.producer.capability_id
    if producer in {"document_analyze", "document_compare"}:
        if reference.output_name != "report" or reference.kind != "markdown-v1":
            return False
    elif producer != "compose":
        return False
    if reference.kind in {"text-v1", "markdown-v1"}:
        return profile is None or profile in {"prepared_text_v1", "prepared_report_v1"}
    return (
        producer == "compose" and reference.kind == "structured-v1"
        and "narrative_profile:prepared_slide_deck_v1" in reference.completeness.checks
        and profile in {None, "prepared_slide_deck_v1"}
    )


@dataclass(frozen=True)
class TaskResult(_Contract):
    producer: ProducerIdentity
    role: str
    status: str
    outputs: tuple[ResultRef, ...]
    VERSION = TASK_RESULT_VERSION

    def __post_init__(self):
        if type(self.producer) is not ProducerIdentity:
            raise ResultContractError()
        validate_result_role(self.producer, self.role)
        choice(self.status, RESULT_STATES)
        _tuple(self.outputs, ResultRef, maximum=MAX_OUTPUTS)
        if any(reference.producer != self.producer for reference in self.outputs):
            raise ResultContractError("result_producer_mismatch")
        if len({reference.output_name for reference in self.outputs}) != len(self.outputs):
            raise ResultContractError("result_duplicate_output")
        if len({reference.manifest_sha256 for reference in self.outputs}) > 1:
            raise ResultContractError("result_manifest_mismatch")
        if self.status == "complete" and (
            not self.outputs or any(reference.completeness.status != "complete" for reference in self.outputs)
        ):
            raise ResultContractError("result_incomplete")
        if len(canonical_bytes(self.to_dict())) > MAX_DESCRIPTOR_BYTES:
            raise ResultContractError("result_descriptor_too_large")

    def output(self, name):
        output_name(name)
        for reference in self.outputs:
            if reference.output_name == name:
                return reference
        raise ResultContractError("result_output_missing")

    @classmethod
    def from_dict(cls, value):
        values = cls._values(value)
        values["producer"] = ProducerIdentity.from_dict(values["producer"])
        values["outputs"] = tuple(ResultRef.from_dict(item) for item in _list(values["outputs"]))
        return cls(**values)


@dataclass(frozen=True)
class InputBinding(_Contract):
    step_id: str | None = None
    output_name: str | None = None
    existing_result: str | None = None
    VERSION = INPUT_BINDING_VERSION

    def __post_init__(self):
        if self.existing_result is not None:
            output_name(self.existing_result)
            if self.step_id is not None or self.output_name is not None:
                raise ResultContractError("result_binding_invalid")
        else:
            identifier(self.step_id)
            output_name(self.output_name)

    @classmethod
    def from_dict(cls, value):
        return cls(**cls._values(value))


@dataclass(frozen=True)
class InputSpec:
    name: str
    binding: InputBinding
    kinds: tuple[str, ...]
    allow_partial: bool = False
    # An optional input lets its consumer run without it when the producer fails. It never
    # makes a failed or partial result readable; the consumer simply receives no reader.
    optional: bool = False

    def __post_init__(self):
        output_name(self.name)
        if (
            type(self.binding) is not InputBinding or type(self.allow_partial) is not bool
            or type(self.optional) is not bool
        ):
            raise ResultContractError()
        _tuple(self.kinds, str, maximum=len(RESULT_KINDS))
        if not self.kinds or len(set(self.kinds)) != len(self.kinds):
            raise ResultContractError()
        for kind in self.kinds:
            choice(kind, RESULT_KINDS)


@dataclass(frozen=True)
class OutputSpec:
    name: str
    kind: str

    def __post_init__(self):
        output_name(self.name)
        choice(self.kind, RESULT_KINDS)


@dataclass(frozen=True)
class StepBindings:
    step_id: str
    enabled: bool
    outputs: tuple[OutputSpec, ...] = ()
    inputs: tuple[InputSpec, ...] = ()
    depends_on: tuple[str, ...] = ()

    def __post_init__(self):
        identifier(self.step_id)
        if type(self.enabled) is not bool:
            raise ResultContractError()
        _tuple(self.outputs, OutputSpec, maximum=MAX_OUTPUTS)
        _tuple(self.inputs, InputSpec, maximum=MAX_OUTPUTS)
        _tuple(self.depends_on, str, maximum=MAX_BINDING_STEPS)
        for collection in (self.outputs, self.inputs):
            if len({item.name for item in collection}) != len(collection):
                raise ResultContractError("result_duplicate_binding")
        for step_id in self.depends_on:
            identifier(step_id)
        if len(set(self.depends_on)) != len(self.depends_on):
            raise ResultContractError("result_duplicate_dependency")


def validate_input_bindings(steps, *, existing_results=None, max_steps=MAX_BINDING_STEPS):
    """Return inferred dependencies without modifying, sorting, or repairing a plan.

    Input/output specifications and the existing-result alias catalog are supplied
    by the server, not by a model. Resolving an alias still requires current access.
    """
    integer(max_steps, minimum=1)
    if max_steps > MAX_BINDING_STEPS or type(steps) not in (list, tuple) or len(steps) > max_steps:
        raise ResultContractError("result_step_limit")
    if any(type(step) is not StepBindings for step in steps):
        raise ResultContractError()
    by_id = {step.step_id: step for step in steps}
    if len(by_id) != len(steps):
        raise ResultContractError("result_duplicate_step")
    catalog = {} if existing_results is None else existing_results
    if type(catalog) is not dict:
        raise ResultContractError()
    for alias, reference in catalog.items():
        output_name(alias)
        if type(reference) is not ResultRef:
            raise ResultContractError("result_reference_untrusted")
    dependencies = {}
    for step in steps:
        required = list(step.depends_on)
        for spec in step.inputs:
            binding = spec.binding
            if binding.existing_result is not None:
                reference = catalog.get(binding.existing_result)
                if reference is None:
                    # The plan's author chose this name. It is told which input named it and
                    # which earlier results it was offered, and may bind one of those or plan
                    # a step that produces the data again.
                    error = ResultContractError(
                        "result_reference_untrusted", rule="existing_result_unknown", diagnostics={
                            "step_id_hash": hashlib.sha256(step.step_id.encode()).hexdigest(),
                            "offered_result_count": len(catalog),
                        },
                    )
                    error.feedback = {
                        "step_id": step.step_id, "input": spec.name,
                        "existing_result_named": binding.existing_result,
                        "existing_results_offered": sorted(catalog)[:200],
                    }
                    raise error
                reference.completeness.require_readable(allow_partial=spec.allow_partial)
                kind = reference.kind
            else:
                producer = by_id.get(binding.step_id)
                if producer is None:
                    raise ResultContractError("result_producer_missing", rule="input_producer_missing", diagnostics={
                        "step_id_hash": hashlib.sha256(step.step_id.encode()).hexdigest(),
                    })
                kind = next((output.kind for output in producer.outputs if output.name == binding.output_name), None)
                if kind is None:
                    raise ResultContractError("result_output_missing", rule="input_output_missing", diagnostics={
                        "step_id_hash": hashlib.sha256(step.step_id.encode()).hexdigest(),
                        "producer_step_id_hash": hashlib.sha256(producer.step_id.encode()).hexdigest(),
                    })
                if binding.step_id not in required:
                    required.append(binding.step_id)
            if kind not in spec.kinds:
                raise ResultContractError("result_kind_incompatible", rule="input_kind_mismatch", diagnostics={
                    "step_id_hash": hashlib.sha256(step.step_id.encode()).hexdigest(),
                    "result_kind": kind.replace("-", "_"),
                    **{f"accepts_{value.replace('-', '_')}": True for value in spec.kinds},
                })
        for dependency in required:
            if dependency not in by_id:
                raise ResultContractError("result_producer_missing")
            if not by_id[dependency].enabled:
                raise ResultContractError("result_producer_disabled")
        dependencies[step.step_id] = tuple(required)
    visiting, visited = set(), set()

    def visit(step_id):
        if step_id in visiting:
            raise ResultContractError("result_binding_cycle")
        if step_id in visited:
            return
        visiting.add(step_id)
        for dependency in dependencies[step_id]:
            visit(dependency)
        visiting.remove(step_id)
        visited.add(step_id)

    for step in steps:
        visit(step.step_id)
    return dependencies
