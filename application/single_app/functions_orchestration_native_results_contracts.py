# functions_orchestration_native_results_contracts.py
"""The native computation step's contract: its arguments, its outputs and its bridge error.

The argument schema and validator, the exact outputs each native operation declares, and
``NativeOrchestrationBridgeError`` with its closed messages. The capability registry and the plan
checks read them while a plan is described and validated; ``functions_orchestration_native_results``
runs the step and raises the error's subclasses. None of them reads settings, storage or a model, so
they sit below all three.
"""

from copy import deepcopy

from jsonschema import Draft202012Validator

from blob_container_readiness import STORAGE_FAILURE_MESSAGE
from functions_orchestration_result_contracts import OutputSpec, canonical_bytes


_MESSAGES = {
    "native_binding_required": "The native computation bridge is not configured.",
    "native_runtime_invalid": "The native computation has no valid owning runtime.",
    "native_selection_unsupported": "Native computation requires one authorized replayable tabular source. No work was submitted.",
    "native_source_changed": "A selected source changed after planning. Create and review a fresh plan before running it.",
    "native_inputs_unsupported": "Native computation accepts an original tabular document, not named result inputs. No work was submitted.",
    "native_outputs_invalid": "The declared outputs do not match the requested native computation mode.",
    "native_request_invalid": "The native computation requires a trusted executable request, not a preview or prose-only plan.",
    "native_arguments_invalid": "Native computation requires an explicit operation and its validated query/schema/transformation arguments.",
    "native_query_unsupported": "Native query expressions support row-local filtering, not global reductions. Complete matching-row counts are retained in coverage; model-supported analysis requires analysis mode.",
    "native_model_unavailable": "The selected native computation model is unavailable.",
    "native_wait_invalid": "The pending native computation could not be matched to this step and attempt.",
    "native_access_unavailable": "The native computation is unavailable because its ownership or source access changed.",
    "native_guard_unavailable": "The owning attempt cannot authorize native result retention.",
    "native_result_invalid": "The native computation did not provide all complete declared outputs.",
    "native_execution_failed": "Native computation did not complete successfully.",
    # From 1.0.221: the engine stopped, and its record says with which code and in which stage.
    "native_engine_fault": "The engine that runs this step stopped before it produced a result.",
    "native_query_name_unknown": (
        "The step's row expression names something that is not a column of the table it reads."
    ),
    "native_filter_outside_data_range": (
        "The step selected values outside the range its columns hold, so no row was kept. "
        "No empty result was published."
    ),
    "native_calculation_bound": (
        "The calculation's preparation is larger than one calculation can carry. No shortened "
        "result was used."
    ),
    "native_storage_unavailable": STORAGE_FAILURE_MESSAGE,
    "native_retention_failed": "The complete native output could not be retained. No preview was substituted.",
    "native_cancelled": "Native computation was canceled.",
    "native_relational_limit": "The complete cross-file calculation exceeds its processing limits. No shortened result was used.",
    "native_relational_ambiguous": "The selected relationship has duplicate or overlapping matches. Specify the intended relationship before calculating.",
    "native_relational_invalid": "The cross-file calculation could not use the specified columns, values, or relationship rules. No result was published.",
    "native_source_schema_mismatch": (
        "The calculation's column assertion does not match the complete source header. "
        "Review the source schema and calculation plan; no result was published."
    ),
    "native_formula_value_unavailable": (
        "A selected formula has no saved result. Save recalculated values in Excel before calculating; "
        "no empty value or zero was substituted."
    ),
    # From 1.0.189: what the step asked of its table, by name, is not in it.
    "native_source_request_mismatch": (
        "The step asked its table for a column, sheet or named table the table does not hold. "
        "No result was published."
    ),
    # From 1.0.189: the table cannot be read the way the step asked (its headers, layout or format).
    "native_source_table_invalid": (
        "The step's table could not be read the way the step asked. No result was published."
    ),
}


class NativeOrchestrationBridgeError(ValueError):
    def __init__(self, code, *, rule=None, detail=None):
        self.code = code
        self.rule = rule or code
        # Content-free location tokens; they are re-sanitized wherever they are logged or described.
        self.detail = dict(detail or {})
        super().__init__(_MESSAGES[code])


def _task_type(native_operation, task_type):
    if native_operation not in ("query", "transform", "analysis", "prepare", "relate"):
        raise NativeOrchestrationBridgeError("native_request_invalid")
    selected = task_type if task_type is not None else (
        "hierarchical_analysis" if native_operation == "analysis" else "structured_export"
    )
    allowed = {
        "query": ("structured_export",),
        "transform": ("structured_export", "combined"),
        "analysis": ("hierarchical_analysis",),
        "prepare": ("structured_export",),
        "relate": ("structured_export",),
    }
    if selected not in allowed[native_operation]:
        raise NativeOrchestrationBridgeError("native_request_invalid")
    return selected


def native_orchestration_output_specs(native_operation, *, task_type=None):
    """Exact required OutputSpecs; analysis-only never advertises records."""
    selected = _task_type(native_operation, task_type)
    outputs = []
    if native_operation == "prepare":
        outputs.append(OutputSpec("context", "structured-v1"))
    elif selected in ("structured_export", "combined"):
        outputs.append(OutputSpec("records", "records-v1"))
    if native_operation == "relate":
        outputs.append(OutputSpec("lineage", "records-v1"))
    if selected in ("hierarchical_analysis", "combined"):
        outputs.append(OutputSpec("analysis", "structured-v1"))
    outputs.append(OutputSpec("coverage", "structured-v1"))
    return tuple(outputs)


def native_orchestration_arguments_schema():
    """The production v2 argument shape; expression semantics use native validators."""
    # The relational grammar is pure and must not bootstrap source/storage clients.
    from functions_tabular_relational import (
        MAX_RELATIONAL_SOURCES, RELATIONAL_EXPRESSION_POINTER, relational_spec_schema,
    )

    column = {
        "type": "string", "minLength": 1, "maxLength": 128,
        "pattern": r"^(?!__simplechat)(?!source_row_number$)(?!source_row_identity$)\S(?:[\s\S]*\S)?$",
    }
    transformation_field = {
        "type": "object", "required": ["name"], "additionalProperties": False,
        "properties": {
            "name": deepcopy(column),
            "mode": {"enum": ["deterministic", "semantic", "hybrid"]},
            "type": {"enum": ["string", "number", "integer", "date", "boolean", "object", "array"]},
            "nullable": {"type": "boolean"},
            "expression": {"description": RELATIONAL_EXPRESSION_POINTER},
            "allowed_values": {"type": "array", "maxItems": 200},
        },
    }
    context_dataset = {
        "type": "object", "additionalProperties": False,
        "required": ["alias", "document_id", "context_columns", "key_profiles"],
        "properties": {
            "alias": {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_]{0,47}$"},
            "document_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "sheet": {"type": "string", "minLength": 1, "maxLength": 128},
            "header_row": {"type": "integer", "minimum": 1, "maximum": 1000},
            "cell_range": {
                "type": "string",
                "pattern": r"^[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}$",
            },
            "table_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "context_columns": {
                "type": "array", "maxItems": 256, "uniqueItems": True, "items": deepcopy(column),
            },
            "key_profiles": {
                "type": "array", "maxItems": 8, "items": {
                    "type": "object", "additionalProperties": False,
                    "required": ["name", "columns"],
                    "properties": {
                        "name": {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_]{0,47}$"},
                        "columns": {
                            "type": "array", "minItems": 1, "maxItems": 8,
                            "uniqueItems": True, "items": deepcopy(column),
                        },
                    },
                },
            },
        },
    }

    schema = {
        "type": "object", "required": ["question", "native_operation", "document_ids"],
        "additionalProperties": False,
        "properties": {
            "question": {"type": "string", "minLength": 1, "maxLength": 24000, "pattern": r"\S"},
            "document_ids": {
                "type": "array", "minItems": 1, "maxItems": MAX_RELATIONAL_SOURCES, "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 256, "pattern": r"^\S+$"},
            },
            "native_operation": {"enum": ["query", "transform", "analysis", "prepare", "relate"]},
            "relational_spec": relational_spec_schema(),
            "calculation_mode": {"const": "prepared-v1"},
            "preparation_request": {
                "type": "object", "additionalProperties": False,
                "required": ["version", "datasets"],
                "properties": {
                    "version": {"const": "tabular-context-request-v1"},
                    "datasets": {
                        "type": "array", "minItems": 1, "maxItems": MAX_RELATIONAL_SOURCES,
                        "items": context_dataset,
                    },
                },
            },
            "task_type": {"enum": ["structured_export", "hierarchical_analysis", "combined"]},
            "query_expression": {"type": "string", "minLength": 1, "maxLength": 4096, "pattern": r"\S"},
            "columns": {"type": "array", "minItems": 1, "maxItems": 50, "uniqueItems": True, "items": column},
            "selected_sheet": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"^\S(?:[\s\S]*\S)?$"},
            "transformation_spec": {
                "type": "object", "required": ["version", "fields"], "additionalProperties": False,
                "properties": {
                    "version": {"enum": ["tabular-transform-v1", "tabular-transform-v2"]},
                    "fields": {"type": "array", "minItems": 1, "maxItems": 50, "items": transformation_field},
                },
            },
        },
        "oneOf": [
            {
                "properties": {"native_operation": {"const": "query"}, "task_type": {"const": "structured_export"}},
                "required": ["query_expression", "columns"], "not": {"required": ["transformation_spec"]},
            },
            {
                "properties": {
                    "native_operation": {"const": "transform"}, "task_type": {"enum": ["structured_export", "combined"]},
                },
                "required": ["columns"],
            },
            {
                "properties": {
                    "native_operation": {"const": "analysis"}, "task_type": {"const": "hierarchical_analysis"},
                },
                "not": {"anyOf": [{"required": ["columns"]}, {"required": ["transformation_spec"]}]},
            },
        ],
    }
    for variant in schema["oneOf"]:
        variant["properties"]["document_ids"] = {"maxItems": 1}
        variant["allOf"] = [{"not": {"required": ["relational_spec"]}}]
    schema["oneOf"].append({
        "properties": {"native_operation": {"const": "prepare"}, "task_type": {"const": "structured_export"}},
        "required": ["preparation_request"],
        "not": {"anyOf": [
            {"required": [name]}
            for name in (
                "columns", "query_expression", "selected_sheet", "transformation_spec",
                "relational_spec", "calculation_mode",
            )
        ]},
    })
    schema["oneOf"].append({
        "properties": {
            "native_operation": {"const": "relate"}, "task_type": {"const": "structured_export"},
        },
        "required": ["relational_spec"],
        "not": {"anyOf": [
            {"required": [name]}
            for name in (
                "columns", "query_expression", "selected_sheet", "transformation_spec",
                "preparation_request", "calculation_mode",
            )
        ]},
    })
    schema["oneOf"].append({
        "properties": {
            "native_operation": {"const": "relate"}, "task_type": {"const": "structured_export"},
            "calculation_mode": {"const": "prepared-v1"},
        },
        "required": ["calculation_mode"],
        "not": {"anyOf": [
            {"required": [name]}
            for name in (
                "columns", "query_expression", "selected_sheet", "transformation_spec",
                "preparation_request", "relational_spec",
            )
        ]},
    })
    return schema


def validate_native_orchestration_arguments(arguments):
    """Validate an explicit plan without providers, source reads, or query execution."""
    # Native grammar imports are pure and deferred for registry metadata discovery.
    from functions_tabular_csv_query import validate_tabular_csv_query_expression
    from functions_tabular_relational import TabularRelationalError, normalize_relational_spec
    from functions_tabular_transformations import (
        TabularTransformationSpecError, normalize_tabular_transformation_spec,
    )

    if type(arguments) is not dict or next(
        Draft202012Validator(native_orchestration_arguments_schema()).iter_errors(arguments), None,
    ) is not None:
        raise NativeOrchestrationBridgeError("native_arguments_invalid")
    try:
        if len(canonical_bytes(arguments)) > 65536:
            raise NativeOrchestrationBridgeError("native_arguments_invalid")
        normalized = deepcopy(arguments)
        normalized["task_type"] = _task_type(normalized["native_operation"], normalized.get("task_type"))
        if normalized["native_operation"] == "prepare":
            datasets = normalized["preparation_request"]["datasets"]
            identifiers = [item["document_id"] for item in datasets]
            if (
                identifiers != normalized["document_ids"]
                or len({item["alias"] for item in datasets}) != len(datasets)
                or any(
                    len([profile["name"] for profile in item["key_profiles"]])
                    != len({profile["name"] for profile in item["key_profiles"]})
                    for item in datasets
                )
            ):
                raise NativeOrchestrationBridgeError("native_arguments_invalid")
            return normalized
        if normalized["native_operation"] == "relate" and "relational_spec" in normalized:
            normalized["relational_spec"] = normalize_relational_spec(
                normalized["relational_spec"], normalized["document_ids"],
            )
            return normalized
        if normalized["native_operation"] == "relate":
            return normalized
        normalize_tabular_transformation_spec(
            normalized.get("transformation_spec"), public_output_schema=normalized.get("columns"),
        )
    except TabularRelationalError as exc:
        raise NativeOrchestrationBridgeError("native_arguments_invalid", rule=exc.code, detail=exc.detail) from exc
    except NativeOrchestrationBridgeError:
        raise
    except TabularTransformationSpecError as exc:
        raise NativeOrchestrationBridgeError(
            "native_arguments_invalid", detail={"check": "transformation_spec", "transform_code": exc.code},
        ) from exc
    except (ValueError, TypeError, RecursionError) as exc:
        raise NativeOrchestrationBridgeError("native_arguments_invalid") from exc
    try:
        normalized["query_expression"] = validate_tabular_csv_query_expression(
            normalized.get("query_expression", "index == index"),
        )
    except ValueError as exc:
        raise NativeOrchestrationBridgeError("native_query_unsupported") from exc
    return normalized
