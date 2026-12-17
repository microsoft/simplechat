# functions_workflow_definition_contract.py
"""The closed vocabulary and field checks shared by a workflow definition and its flow compiler.

``functions_workflow_definitions`` normalizes a whole definition and compiles its flow; the
compiler, the loop schema and the file-task rules check single fields with the same helpers. The
helpers live here, below all of them.
"""

import json
import re

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError


WORKFLOW_BINDABLE_OUTPUTS = frozenset({"authoritative", "text", "records", "json", "documents"})
WORKFLOW_OUTPUT_KINDS = frozenset({"any", "text", "records", "json", "document_results"})
WORKFLOW_INPUT_PROCESSING_MODES = frozenset({"full", "saved_record_report"})
WORKFLOW_PUBLICATION_COMPLETION_POLICIES = ("submitted", "approved", "indexed_ready")
WORKFLOW_PUBLICATION_SOURCE_KINDS = ("native_analysis", "saved_output")
SCHEMA_KEYWORDS = frozenset({
    "type", "properties", "required", "additionalProperties", "items",
    "minItems", "maxItems", "minLength", "maxLength", "minimum", "maximum",
    "enum", "title", "description",
})
MAX_SCHEMA_BYTES = 32768
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


class WorkflowDefinitionError(ValueError):
    """A safe, actionable definition error which can be shown in the editor."""

    code = "invalid_workflow_definition"

    def __init__(self, public_message):
        self.public_message = public_message
        super().__init__(public_message)


class WorkflowInputError(WorkflowDefinitionError):
    """A required workflow input is unavailable or does not match its contract.

    ``failure_code`` (from 1.0.213) is the closed code of the refusal when the caller has one, such
    as a Merge task's; it becomes the error's ``code`` and the failed task's ``error_code``.
    ``code`` sets the error's ``code`` alone, for a subclass whose codes are not a task's failure code.
    """

    failure_code = None

    def __init__(self, public_message, failure_code=None, *, code=None):
        super().__init__(public_message)
        if failure_code is not None:
            self.failure_code = failure_code
            code = failure_code
        if code is not None:
            self.code = code


def normalize_publication_completion_policy(value):
    if not isinstance(value, str) or value not in WORKFLOW_PUBLICATION_COMPLETION_POLICIES:
        raise WorkflowDefinitionError("Publication completion must be submitted, approved, or indexed_ready.")
    return value


def normalize_publication_source_kind(value):
    if not isinstance(value, str) or value not in WORKFLOW_PUBLICATION_SOURCE_KINDS:
        raise WorkflowDefinitionError("Publication source must be native_analysis or saved_output.")
    return value


def validate_workflow_publication_completion(workflow):
    for task in workflow.get("tasks") or []:
        if not isinstance(task, dict):
            raise WorkflowDefinitionError("A workflow task must be an object.")
        publication = task.get("publication")
        if not isinstance(publication, dict):
            continue
        if "source_kind" in publication:
            normalize_publication_source_kind(publication["source_kind"])
        if publication.get("source_kind") == "saved_output":
            if workflow.get("definition_version") != 3 or workflow.get("durable_execution") is not True:
                raise WorkflowDefinitionError("Saved-output publication requires a version-3 durable workflow.")
            if publication.get("artifact_format") != "json":
                raise WorkflowDefinitionError("Saved-output publication currently supports exact JSON records only.")
        if "completion_policy" in publication:
            normalize_publication_completion_policy(publication["completion_policy"])
            if workflow.get("definition_version") != 3 or workflow.get("durable_execution") is not True:
                raise WorkflowDefinitionError("Publication completion policies require a version-3 durable workflow.")


def workflow_output_kind_matches(actual, expected):
    return expected == "any" or actual == expected or (
        expected == "json" and actual in {"records", "document_results"}
    )


def _text(value, label, max_length=128):
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise WorkflowDefinitionError(f"{label} must be nonempty text of at most {max_length} characters.")
    return value.strip()


def _name(value, label):
    name = _text(value, label, 64)
    if not _NAME.fullmatch(name):
        raise WorkflowDefinitionError(f"{label} must start with a letter and use letters, numbers, underscores or hyphens.")
    return name


def _boolean(value, label):
    if not isinstance(value, bool):
        raise WorkflowDefinitionError(f"{label} must be true or false.")
    return value


def _object(value, allowed_fields, label):
    if not isinstance(value, dict):
        raise WorkflowDefinitionError(f"{label} must be an object.")
    if value.keys() - allowed_fields:
        raise WorkflowDefinitionError(f"{label} contains unsupported fields.")
    return value


def normalize_workflow_input_processing(value):
    """Validate an explicit task policy without supplying an authored default."""
    if not isinstance(value, str) or value not in WORKFLOW_INPUT_PROCESSING_MODES:
        raise WorkflowDefinitionError("Task input_processing must be full or saved_record_report.")
    return value


def normalize_workflow_output_schema(schema):
    """A bounded JSON Schema subset without references, code, or regex evaluation."""
    if not isinstance(schema, dict):
        raise WorkflowDefinitionError("Output schema must be a JSON object.")
    try:
        serialized = json.dumps(schema, ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise WorkflowDefinitionError("Output schema must contain finite JSON values.") from exc
    if len(serialized.encode("ascii")) > MAX_SCHEMA_BYTES:
        raise WorkflowDefinitionError(f"Output schema must be at most {MAX_SCHEMA_BYTES} bytes.")

    def validate(node, depth=0):
        if depth > 12 or not isinstance(node, (dict, bool)):
            raise WorkflowDefinitionError("Output schema nesting is invalid or exceeds 12 levels.")
        if isinstance(node, bool):
            return
        if node.keys() - SCHEMA_KEYWORDS:
            raise WorkflowDefinitionError(
                "Output schema supports types, properties, required fields, items, bounds and enums; "
                "references, regular expressions and composition keywords are not supported."
            )
        properties = node.get("properties", {})
        if not isinstance(properties, dict) or len(properties) > 200:
            raise WorkflowDefinitionError("Output schema properties must be an object with at most 200 fields.")
        for child in properties.values():
            validate(child, depth + 1)
        for field in ("items", "additionalProperties"):
            if field in node:
                validate(node[field], depth + 1)

    validate(schema)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise WorkflowDefinitionError("Output schema is not a valid supported JSON Schema.") from exc
    return json.loads(serialized)


def normalize_workflow_prepared_for(value):
    """The file a task's JSON output is written for: a registry format and profile (from 1.0.212).

    The profile must read a structured value and be made from the run's own results. Only the
    names are stored: the schema and checks are the registry's, read when the task runs, so the
    authored-schema subset (``normalize_workflow_output_schema``) is not asked to express them.
    """
    prepared = _object(value, {"output_format", "profile"}, "Prepared content")
    output_format, profile = prepared.get("output_format"), prepared.get("profile")
    if not isinstance(output_format, str) or not isinstance(profile, str):
        raise WorkflowDefinitionError("Prepared content names a file format and profile.")
    # The export registry and the file-task rules load only for a contract that names a file.
    from functions_generated_export_contracts import GeneratedFileExportError
    from functions_generated_export_registry import (
        GENERATED_FILE_EXPORT_REGISTRY, WORKFLOW_FILE_DOCUMENT_PROFILES, prepared_content_schema,
    )

    try:
        prepared_content_schema(output_format, profile)
    except GeneratedFileExportError as exc:
        raise WorkflowDefinitionError(
            "Prepared content names a file format and profile that read a structured value.",
        ) from exc
    if profile in WORKFLOW_FILE_DOCUMENT_PROFILES:
        raise WorkflowDefinitionError(
            "A workflow file is made from the run's own results, so its content cannot be prepared "
            "for a profile that reads workspace documents.",
        )
    entry = next(item for item in GENERATED_FILE_EXPORT_REGISTRY if output_format in item.aliases)
    return {"output_format": entry.format_id, "profile": profile}


def normalize_workflow_output_contract(value):
    contract = _object(value, {
        "kind", "schema", "expected_count", "identity_field", "require_complete_coverage", "allow_partial",
        "prepared_for",
    }, "Output contract")
    kind = contract.get("kind", "any")
    if not isinstance(kind, str) or kind not in WORKFLOW_OUTPUT_KINDS:
        raise WorkflowDefinitionError("Choose a supported output kind.")
    normalized = {
        "kind": kind,
        "require_complete_coverage": _boolean(contract.get("require_complete_coverage", False), "Complete coverage"),
        "allow_partial": _boolean(contract.get("allow_partial", False), "Partial output policy"),
    }
    if "expected_count" in contract:
        count = contract["expected_count"]
        if type(count) is not int or count < 0 or kind not in {"records", "document_results", "json"}:
            raise WorkflowDefinitionError("Expected count must be a nonnegative integer for a collection output.")
        normalized["expected_count"] = count
    if "identity_field" in contract:
        if kind != "records":
            raise WorkflowDefinitionError("An identity field applies only to a record collection.")
        normalized["identity_field"] = _text(contract["identity_field"], "Identity field")
    if "schema" in contract:
        normalized["schema"] = normalize_workflow_output_schema(contract["schema"])
    if "prepared_for" in contract:
        if kind != "json" or "schema" in contract or "expected_count" in contract:
            raise WorkflowDefinitionError(
                "Content prepared for a file is a json output whose schema is the file profile's own, "
                "so it takes no schema or expected count.",
            )
        normalized["prepared_for"] = normalize_workflow_prepared_for(contract["prepared_for"])
    return normalized


def validate_private_workflow_conversations(workflow):
    has_sources = bool(workflow.get("conversation_reference_inputs"))
    has_sends = any(task.get("conversation_send") for task in workflow.get("tasks") or [])
    if not (has_sources or has_sends):
        return
    delivery = workflow.get("results_delivery") or {}
    if (workflow.get("group_id") or workflow.get("public_workspace_id")
            or workflow.get("is_shared") or workflow.get("shared_with")
            or delivery.get("conversation_type", "personal") != "personal"
            or delivery.get("recipient_ids") or delivery.get("all_group_members")):
        raise WorkflowDefinitionError("Private conversation evidence cannot be published by a shared workflow.")
