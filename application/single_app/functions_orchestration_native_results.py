# functions_orchestration_native_results.py
"""Native computation to retained orchestration results, without publication.

Version: 1.0.189
Implemented in: 0.261.127
Typed, bounded cross-file computation added in: 0.261.437
Complete preparation and bounded prepared lowering added in: 0.261.446

The owner binds the native mode; the default production builder validates
explicit query/schema/transformation arguments. Runtime/schema/native execution
imports are deferred so metadata discovery remains safe before bootstrap.
"""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import logging
import os
import re
import sys
import time
import hashlib

from jsonschema import Draft202012Validator

from blob_container_readiness import STORAGE_FAILURE_CODE, STORAGE_FAILURE_MESSAGE
from content_screening.contracts import ScreeningError
from functions_analysis_access import analysis_source_snapshot
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_execution_policy import orchestration_file_policy
from functions_orchestration_failures import (
    AUTHOR_STATEMENT_STANDS, ENGINE_FAULT, engine_fault_observation, observation_subject,
    request_names_observation,
)
from functions_orchestration_result_contracts import (
    Completeness,
    Coverage,
    OutputSpec,
    ProducerIdentity,
    RecordColumn,
    ResultContractError,
    TaskResult,
    canonical_bytes,
    holds_value,
)
from functions_orchestration_results import MAX_VALUE_BYTES, NamedOutput, OrchestrationResults


NATIVE_WAIT_KIND = "native_tabular_compute"
# The most authoring calls one saved step state may count. How long an author goes on is
# decided by functions_orchestration_correction: it is asked again while what it is given is
# new to it and the turn's budget of model calls is not spent (from 0.261.514; a step had
# six calls before, and 13 steps of one test run ended at six with a new finding in hand).
LOWERING_MAX_CALLS = 24
# How many findings of one pass go back in one message, and how many earlier ones.
PASS_FINDINGS_MAX = 12
EARLIER_FINDINGS_MAX = 12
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
_CLOSED_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}")
# Engine codes that name what a step asked of its table and the table does not hold (from 1.0.189).
_REQUEST_MISMATCH_CODES = {"column_not_found": "column", "sheet_not_found": "sheet", "table_not_found": "table"}
# Engine codes about the table itself or how the step asked to read it (from 1.0.189). The
# engine reads the same bytes the same way, so the same request meets the same refusal.
_TABLE_INVALID_CODES = frozenset({
    "sheet_required", "ambiguous_headers", "duplicate_columns", "header_too_long", "too_many_columns",
    "empty_source", "row_has_extra_values", "invalid_options", "invalid_source", "unsupported_format",
    "unreadable_csv", "unreadable_workbook", "count_mismatch",
})
# Engine codes of a limit on the sources: the same sources exceed it again (from 1.0.189).
_SOURCE_LIMIT_CODES = frozenset({
    "too_many_sources", "row_limit_exceeded", "cell_too_large", "source_too_large",
    "workbook_too_large", "too_many_sheets", "calculation_context_too_large",
    "calculation_context_work_limit",
})
# What the same request meets when it is made again, by the native code its failure is given
# (from 1.0.189). These fail again: the step's arguments, its sources, or a limit on those
# sources decide them, and nothing about them changes when the same plan runs again. Every other
# native code may pass and is left unmarked: a time or memory limit, storage, a model that was
# unavailable, a wait, an execution the engine did not explain, and the bridge's own checks of
# what the native service returned (``native_result_invalid``, ``native_binding_required``,
# ``native_runtime_invalid``), which no author of the plan wrote; those are tried once more and
# then stop as stalled. A calculation that failed on its program is decided by its own rule:
# it is authored again on each attempt (``failure_repeats_on_retry``).
NATIVE_CODES_SAME_REQUEST_FAILS_AGAIN = frozenset({
    "native_query_name_unknown", "native_filter_outside_data_range", "native_source_request_mismatch",
    "native_source_table_invalid", "native_source_schema_mismatch", "native_source_changed",
    "native_formula_value_unavailable", "native_selection_unsupported", "native_inputs_unsupported",
    "native_outputs_invalid", "native_request_invalid", "native_arguments_invalid",
    "native_query_unsupported", "native_calculation_bound",
})
NATIVE_CODES_MAY_PASS = frozenset({
    "native_binding_required", "native_runtime_invalid", "native_model_unavailable",
    "native_wait_invalid", "native_result_invalid", "native_execution_failed", "native_engine_fault",
    "native_storage_unavailable", "native_retention_failed",
})
# Decided elsewhere: by the calculation's own rule, by the recovery's refusal of a changed
# context or ownership, or by the cancellation.
NATIVE_CODES_DECIDED_ELSEWHERE = frozenset({
    "native_relational_ambiguous", "native_relational_invalid", "native_access_unavailable",
    "native_guard_unavailable", "native_cancelled",
})
# Engine codes of a stop that the same request meets again (from 1.0.221): a value of the
# source the retained result cannot hold is read again from the same rows.
ENGINE_CODES_SAME_REQUEST_FAILS_AGAIN = frozenset({"output_value_not_json"})
# Service codes meaning the approved source no longer matches what would be read.
_SOURCE_CHANGED_CODES = frozenset({"native_compute_source_identity_mismatch"})


class _NoHarnessExecutionError(Exception):
    """Stands in for the harness error class while its module is not loaded; never raised."""


def _failure_rule(error):
    """The closed rule a failure names. The harness error keeps it as ``validation_rule``."""
    rule = getattr(error, "rule", None) or getattr(error, "validation_rule", None)
    return rule if type(rule) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", rule) else None


# An authoring call that returned no whole program: the reply was cut off, or it was empty.
# Nothing was authored, so the call is spent and the author is asked again while calls remain.
# A refused reply and a request the provider failed are not asked again here.
_REPLY_INCOMPLETE_RULES = frozenset({"generation_incomplete", "reply_empty"})


class NativeOrchestrationBridgeError(ValueError):
    def __init__(self, code, *, rule=None, detail=None):
        self.code = code
        self.rule = rule or code
        # Content-free location tokens; they are re-sanitized wherever they are logged or described.
        self.detail = dict(detail or {})
        super().__init__(_MESSAGES[code])


class EngineFaultError(NativeOrchestrationBridgeError):
    """The engine returned a failed status, with what its record says about it (from 1.0.221).

    ``engine_code`` and ``engine_stage`` are the engine's closed values, None where it stated
    none; ``column`` is the output column the engine named. They are kept off ``detail`` so no
    log reads the column, which is the source's own text.
    """

    def __init__(self, native):
        super().__init__("native_engine_fault")
        native = native if isinstance(native, dict) else {}
        self.engine_code = native.get("failure_code") if isinstance(native.get("failure_code"), str) else None
        self.engine_stage = native.get("failure_stage") if isinstance(native.get("failure_stage"), str) else None
        self.column = native.get("failure_column") if isinstance(native.get("failure_column"), str) else None


class FilterOutsideDataRangeError(NativeOrchestrationBridgeError):
    """A step whose filters kept no row because what they ask lies outside the data (from 1.0.58).

    ``observation`` is the typed filter observation (``filter_outside_data_range``): each
    compared column, the values asked for and the range the column holds. The step fails
    with it, before any result is published, and its planner is given it when the plan is
    revised. Run 17 (FAA-02): three turns asked for 2026-12-05 over data dated 2026-11-15,
    each kept 0 of 300 rows, and each completed as an empty result nobody was asked about.
    """

    def __init__(self, observation):
        super().__init__("native_filter_outside_data_range")
        self.observation = observation


# How many tables a bound's facts list, largest first.
CALCULATION_BOUND_TABLES_LISTED = 20


class CalculationBoundError(NativeOrchestrationBridgeError):
    """A calculation passed a resource bound: which bound, its limit and the measure (from 1.0.208).

    ``observation`` is typed (``calculation_bound``): ``bound``, ``limit``, ``measure``, the
    table count, and for the preparation the parts of the largest tables, so the planner can
    ask for less of each table or give the tables to more than one calculation. Until 1.0.208
    the step said only "exceeds its processing limits", and a calculation over 10 tables was
    refused by a count that protected nothing; its correction named hand-off as the way out
    (run 23, TRIB-10).
    """

    def __init__(self, observation):
        super().__init__("native_calculation_bound")
        self.observation = observation


def calculation_bound_observation(bound, limit, measure, *, tables, by_table=None):
    """The typed facts of one passed calculation bound, largest tables first."""
    listed = sorted(
        (dict(item) for item in by_table or () if isinstance(item, dict)),
        key=lambda item: -int(item.get("bytes") or 0),
    )
    observation = {
        "code": "calculation_bound", "bound": bound, "limit": int(limit), "measure": int(measure),
        "tables": int(tables),
    }
    if listed:
        observation["by_table"] = listed[:CALCULATION_BOUND_TABLES_LISTED]
        if len(listed) > CALCULATION_BOUND_TABLES_LISTED:
            observation["tables_not_listed"] = len(listed) - CALCULATION_BOUND_TABLES_LISTED
    return observation


@dataclass(frozen=True)
class NativeOrchestrationRequest:
    """A server-built native plan and its full original computation question."""

    plan: dict
    user_question: str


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


def build_native_orchestration_request(
    step, context, *, settings, user_id, source_manifest, native_operation, task_type, cancel_requested=None,
):
    """Build an executable native plan from validated v2 arguments, not prose inference."""
    del context, user_id
    _check_cancel(cancel_requested)
    arguments = validate_native_orchestration_arguments(step.get("arguments"))
    if arguments["native_operation"] != native_operation or arguments["task_type"] != task_type:
        raise NativeOrchestrationBridgeError("native_outputs_invalid")
    if (
        type(source_manifest) is not list or len(source_manifest) != 1 or type(source_manifest[0]) is not dict
        or source_manifest[0].get("source_kind") != "tabular"
        or source_manifest[0].get("authorization_status") != "authorized"
        or arguments["document_ids"] != [source_manifest[0].get("document_id")]
    ):
        raise NativeOrchestrationBridgeError("native_selection_unsupported")
    source_format = os.path.splitext(source_manifest[0].get("file_name", ""))[1].lower()
    if "selected_sheet" in arguments and source_format == ".csv":
        raise NativeOrchestrationBridgeError("native_selection_unsupported")
    # Existing planner/contract services are route-free; no native client is created here.
    from functions_analysis_deliverables import build_analysis_deliverable_contract
    from functions_tabular_orchestration import (
        _build_execution_group_id, _build_request_fingerprint, _build_tabular_execution_units,
        plan_tabular_request,
    )
    from functions_tabular_transformations import (
        get_tabular_transformation_model_fields, normalize_tabular_transformation_spec,
    )

    question = arguments["question"]
    columns = arguments.get("columns", [])
    spec = normalize_tabular_transformation_spec(arguments.get("transformation_spec"), public_output_schema=columns)
    analysis = task_type in {"combined", "hierarchical_analysis"}
    action_mode = "analyze" if analysis else None
    hints = {
        "native_operation": native_operation, "query_expression": arguments["query_expression"],
        "public_output_schema": columns, "transformation_spec": spec,
    }
    if "selected_sheet" in arguments:
        hints["selected_sheet"] = arguments["selected_sheet"]
    plan = plan_tabular_request(
        question, source_manifest, action_mode=action_mode, settings=settings,
        caller="orchestration", requested_output_hints=hints,
    )
    execution_contract = (
        "foreground_aggregate" if plan["execution_contract"] == "foreground_aggregate" else task_type
    )
    request_fingerprint = _build_request_fingerprint(
        question, action_mode, execution_contract, None, plan["source_coverage"],
    )
    model_fields = get_tabular_transformation_model_fields(spec, columns)
    transformation_mode = (
        "deterministic" if native_operation == "query" or (spec and not model_fields)
        else "hybrid" if spec.get("deterministic_field_order")
        else "semantic"
    )
    row_output = task_type != "hierarchical_analysis"
    contract = build_analysis_deliverable_contract(
        action_mode=action_mode, analysis_required=analysis, requested_artifacts=[],
        public_output_schema=columns,
        row_cardinality="one_per_source_row" if row_output else "not_applicable",
        ordering="source_order" if row_output else "not_applicable",
        transformation_mode=transformation_mode, transformation_spec=spec,
        validation_profile=(
            "exact_rows_schema_and_rules" if row_output and spec
            else "exact_rows_schema" if row_output else "artifact_set"
        ),
        source_fingerprint=plan["deliverable_contract"]["source_fingerprint"],
        request_fingerprint=request_fingerprint,
    ).to_dict()
    if contract["public_output_schema"] != columns:
        raise NativeOrchestrationBridgeError("native_arguments_invalid")
    plan.update({
        "deliverable_contract": contract, "execution_contract": execution_contract,
        "durable_task_type": task_type, "requested_output_formats": [], "output_format": None,
        "generated_output_requested": False, "hierarchical_analysis_requested": analysis,
        "exhaustive_row_output_requested": False, "row_analysis_mode": "summary", "row_analysis_questions": [],
        "execution_state": "foreground" if execution_contract == "foreground_aggregate" else "declined",
        "reason_code": "bounded_foreground" if execution_contract == "foreground_aggregate" else "durable_intent",
        "safe_failure_details": None, "request_fingerprint": request_fingerprint,
        "execution_group_id": _build_execution_group_id(
            question, action_mode, execution_contract, None, plan["source_coverage"],
        ),
        "execution_units": _build_tabular_execution_units(
            question, source_manifest, action_mode, execution_contract, task_type, None,
            plan["source_coverage"], settings,
        ),
    })
    _check_cancel(cancel_requested)
    return NativeOrchestrationRequest(plan, question)


@dataclass(frozen=True)
class NativeOrchestrationBridge:
    native_operation: str
    task_type: str
    request_builder: Callable
    model_resolver: Callable | None = None
    source_policy: str = "current"
    max_analysis_bytes: int = MAX_VALUE_BYTES
    input_fingerprint_for_step: Callable | None = None

    @property
    def output_specs(self):
        return native_orchestration_output_specs(self.native_operation, task_type=self.task_type)

    def execute(self, step, context, *, settings, user_id, emit=None, cancel_requested=None):
        return execute_native_orchestration_step(
            step, context, settings=settings, user_id=user_id, emit=emit,
            cancel_requested=cancel_requested, binding=self,
        )

    def resume(self, step, context, pending_result, *, settings, user_id, emit=None, cancel_requested=None):
        return resume_native_orchestration_step(
            step, context, pending_result, settings=settings, user_id=user_id,
            emit=emit, cancel_requested=cancel_requested, binding=self,
        )


def build_native_orchestration_bridge(
    *, native_operation, request_builder=None, task_type=None, model_resolver=None,
    source_policy="current", max_analysis_bytes=MAX_VALUE_BYTES, input_fingerprint_for_step=None,
):
    """Bind trusted callbacks, never a browser/model-selected execution function.

    request_builder(step, context, *, settings, user_id, source_manifest,
                    native_operation, task_type, cancel_requested)
        -> NativeOrchestrationRequest
    model_resolver(step, context, *, settings, user_id)
        -> {"gpt_model": str, "model_context": dict | None} (optional)
    input_fingerprint_for_step(step, context) -> the owning checkpoint fingerprint

    Without request_builder the production v2 argument builder is used.
    Without model_resolver the initialized context's gpt_model/model_context are
    used. No route, settings owner, client factory, or model-selection fallback
    is discovered here. Bind .execute/.resume to the parent's dispatch/resolver.
    """
    selected = _task_type(native_operation, task_type)
    if request_builder is None:
        request_builder = build_native_orchestration_request
    if (
        not callable(request_builder)
        or any(value is not None and not callable(value) for value in (model_resolver, input_fingerprint_for_step))
        or source_policy not in ("current", "snapshot")
        or type(max_analysis_bytes) is not int or not 0 < max_analysis_bytes <= MAX_VALUE_BYTES
    ):
        raise NativeOrchestrationBridgeError("native_binding_required")
    return NativeOrchestrationBridge(
        native_operation, selected, request_builder, model_resolver, source_policy,
        max_analysis_bytes, input_fingerprint_for_step,
    )


def _step_result(**values):
    # Schema imports registry metadata; metadata discovery must not import it back.
    from functions_orchestration_schema import build_step_result

    return build_step_result(**values)


def _check_cancel(cancel_requested):
    if cancel_requested is not None:
        if not callable(cancel_requested):
            raise NativeOrchestrationBridgeError("native_runtime_invalid")
        if cancel_requested():
            raise NativeOrchestrationBridgeError("native_cancelled")


def raise_native_orchestration_infrastructure_failure(error):
    """Preserve typed service failures without promoting native validation errors."""
    # Read-side classification is needed only on failure, not during native discovery.
    from functions_orchestration_artifacts import external_authority_failure
    from functions_orchestration_output_store import OutputError, OutputStorageError
    from functions_orchestration_rendering import raise_output_read_infrastructure_failure
    from functions_workflow_result_store import WorkflowResultStorageUnavailableError

    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, WorkflowResultStorageUnavailableError):
            raise OutputStorageError() from error
        try:
            raise_output_read_infrastructure_failure(current)
        except (ScreeningError, OutputStorageError, OutputError, PermissionError):
            raise
        except Exception as failure:
            if external_authority_failure(failure) is not None:
                raise
            # The read helper also raises unknown nested causes. Native validation
            # remains a safe failure, but a deeper recognized outage must not vanish.
        current = current.__cause__


def _failure(step, exc, stage, context=None):
    from functions_orchestration_schema import build_failure
    from functions_tabular_relational import native_error_diagnostics

    raise_native_orchestration_infrastructure_failure(exc)
    service_code = getattr(exc, "code", None)
    service_code = service_code if isinstance(service_code, str) else None
    if isinstance(exc, NativeOrchestrationBridgeError):
        code = exc.code
    elif service_code == "relational_cancelled":
        code = "native_cancelled"
    elif service_code == "relational_match_ambiguous":
        code = "native_relational_ambiguous"
    elif service_code == "relational_schema_changed":
        code = "native_source_schema_mismatch"
    elif service_code and service_code.startswith("relational_"):
        code = "native_relational_limit" if service_code.endswith("_limit") else "native_relational_invalid"
    elif service_code in _SOURCE_LIMIT_CODES:
        code = "native_relational_limit"
    elif service_code in _REQUEST_MISMATCH_CODES:
        code = "native_source_request_mismatch"
    elif service_code in _TABLE_INVALID_CODES:
        code = "native_source_table_invalid"
    elif service_code == "native_compute_query_name_unknown":
        code = "native_query_name_unknown"
    elif service_code == "formula_cache_missing":
        code = "native_formula_value_unavailable"
    elif isinstance(exc, (PermissionError, ScreeningError)) or service_code in _SOURCE_CHANGED_CODES:
        code = "native_access_unavailable"
    elif isinstance(exc, ResultContractError) and "guard" in exc.code:
        code = "native_guard_unavailable"
    else:
        # An exception nothing names is the engine's or the bridge's own fault (from 1.0.221):
        # never ``result_invalid``, whose sentence is about a result the bridge refused.
        code = "native_retention_failed" if stage == "retention" else "native_engine_fault"
    failure_code = (
        "user_cancelled" if code == "native_cancelled"
        else "context_unavailable" if code == "native_access_unavailable"
        else "ownership_lost" if code == "native_guard_unavailable"
        else "analysis_result_not_saved" if code == "native_retention_failed"
        else "source_schema_mismatch" if code == "native_source_schema_mismatch"
        else "filter_outside_data_range" if code == "native_filter_outside_data_range"
        else "calculation_bound_passed" if code == "native_calculation_bound"
        else STORAGE_FAILURE_CODE if code == "native_storage_unavailable"
        else "source_request_mismatch" if code == "native_source_request_mismatch"
        else ENGINE_FAULT if code == "native_engine_fault"
        else "result_invalid"
    )
    step_id = step.get("step_id") if isinstance(step, dict) else None
    log_event(
        "[ORCHESTRATION_ADAPTERS] Native result bridge did not complete.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                turn_id=getattr(context, "turn_id", None),
                step_id=step_id,
            ),
            "native_code": code, "stage": stage,
            "error_type": type(exc).__name__, "failure_code": failure_code,
            "execution_code": service_code or code,
            **({"execution_rule": _failure_rule(exc)} if _failure_rule(exc) else {}),
            **native_error_diagnostics(exc),
            # Whether the failure is one the author is given. With the returned-finding record
            # of the same step this says why it stopped: not returned, told before, or the
            # ceiling on calls.
            **({"finding_returnable": _safe_program_correction(exc) is not None}
               if service_code and service_code.startswith("relational_") else {}),
        },
        level=logging.WARNING,
    )
    result = _step_result(
        status="cancelled" if code == "native_cancelled" else "failed",
        summary=_MESSAGES[code], error=_MESSAGES[code], failure=build_failure(failure_code),
    )
    result["failure"].update({"native_code": code, "retryable": code == "native_storage_unavailable"})
    # The engine's or the bridge's own closed code: with the capability it says what failed,
    # whatever the step was called (from 1.0.189).
    result["failure"]["execution_code"] = service_code if service_code and _CLOSED_CODE.fullmatch(service_code) else code
    if code == "native_engine_fault":
        # What the engine said, the operation the step asked and the table it read (from
        # 1.0.221): the step's observation, which the planner's revision is shown, and the
        # subject of its signature. A stop that stated no code is that, by its own code.
        engine_code = getattr(exc, "engine_code", None) if isinstance(exc, EngineFaultError) else service_code
        arguments = (step.get("arguments") if isinstance(step, dict) else None) or {}
        engine_stage = getattr(exc, "engine_stage", None)
        observation = engine_fault_observation(
            engine_code=engine_code,
            stage=engine_stage if isinstance(exc, EngineFaultError) else engine_stage or stage,
            operation=arguments.get("native_operation"), document_ids=arguments.get("document_ids") or (),
            column=getattr(exc, "column", None),
        )
        result["failure"]["execution_code"] = observation["engine_code"]
        if observation["engine_code"] in ENGINE_CODES_SAME_REQUEST_FAILS_AGAIN:
            result["failure"]["repeats_on_retry"] = True
        result = _with_engine_fault_observation(result, observation, step, context)
    if _same_request_fails_again(code, service_code):
        # The kind is set where the failure is made (from 1.0.189): the same plan fails the
        # same way, so the next attempt is the planner's revision of it. Before, only an
        # unknown row expression and a filter outside the data range were marked, and a
        # preparation that asked for a column its table does not have was run four times.
        result["failure"]["repeats_on_retry"] = True
    if code == "native_query_name_unknown":
        # The expression is the plan's; the planner's revision is told this message (from 0.261.553).
        result["failure"]["message"] = _MESSAGES[code]
    if code == "native_filter_outside_data_range":
        # The values the step selects are the plan's, and the data does not hold them. The
        # planner's revision is given the observation, which the step record keeps (from 1.0.58).
        result = _with_step_observation(result, exc.observation, step, context)
    if code == "native_calculation_bound":
        # The bound is passed by what the plan asked of these tables: the same plan passes it
        # again. The planner's revision is given the bound, its limit and the measure.
        result["failure"]["repeats_on_retry"] = True
        result = _with_bound_observation(result, exc.observation, step, context)
    if code == "native_source_request_mismatch":
        # What the step asked for that the table does not hold, and what it holds (from 1.0.189).
        details = getattr(exc, "details", None) or {}
        result = _with_request_observation(result, request_names_observation(
            _REQUEST_MISMATCH_CODES[service_code], details.get("names_not_found"),
            details.get("names_that_exist"), document_id=details.get("document_id"),
            dataset=details.get("dataset"), engine_code=service_code,
        ), step, context)
    calculation_cause = None
    if _failure_rule(exc) in {"lowering_call_limit", "lowering_call_uncertain", *_REPLY_INCOMPLETE_RULES}:
        calculation_cause = "generation_incomplete"
    elif service_code == "relational_match_ambiguous":
        calculation_cause = "relationship_grain_invalid"
    elif service_code == "relational_schema_changed":
        calculation_cause = None
    elif service_code == PROGRAM_NOT_EXPRESSIBLE and (
        (getattr(exc, "feedback", None) or {}).get("missing") == STATEMENT_RULE
    ):
        # The author's standing statement that the sources do not define a rule the step
        # needs (from 1.0.55): its own outcome, which no automatic attempt repeats.
        calculation_cause = "calculation_rule_undefined"
    elif service_code and service_code.startswith("relational_"):
        calculation_cause = "calculation_program_invalid"
    if calculation_cause is not None:
        result["failure"]["calculation_cause"] = calculation_cause
        if calculation_cause != "generation_incomplete" and _safe_program_correction(exc) is not None:
            # The attempt stopped on a finding that is returned to the author: at the ceiling on
            # calls, or because the finding was one it had been given. It had something to act
            # on, so the next attempt is given that finding and its program once more.
            result["failure"]["calculation_revisable"] = True
        result["summary"] = build_failure(calculation_cause)["message"]
        result["error"] = result["summary"]
    if service_code == PROGRAM_NOT_EXPRESSIBLE and (getattr(exc, "detail", None) or {}).get("check") == "author_statement":
        # The author's statement stood: it is what the step observed, and the planner's revision
        # is given it as the step's observation (from 1.0.222). No subject is set: two attempts
        # that end on a statement are not the same failure by that fact.
        result = _with_statement_observation(
            result, author_statement_observation(getattr(exc, "feedback", None)), step, context,
        )
    return result


def _with_statement_observation(result, observation, step, context):
    """``result`` with an author's standing statement as its observation (from 1.0.222)."""
    from functions_orchestration_turn_ledger import ledger_of

    if observation is None:
        return result
    step_id = step.get("step_id") if isinstance(step, dict) else None
    log_event(
        "[ORCHESTRATION_NATIVE] A calculation author's statement is the step's observation.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step_id,
            ),
            # Closed values and lengths only: the name and the reason are the author's text.
            "stage": "tabular_program_lowering", "observation_code": observation["code"],
            "observed_statement_kind": observation["kind"], "server_check": observation["server_check"],
            "name_given": "name_checked" in observation, "reason_chars": len(observation["author_reason"]),
        },
    )
    ledger_of(context).append(
        "step", "server", "observation", run_id=getattr(context, "run_id", None),
        step_id=step_id, capability_id=step.get("capability_id") if isinstance(step, dict) else None,
        code=observation["code"],
    )
    return {**result, "observation": observation}


def _same_request_fails_again(code, service_code):
    """Whether the same request fails this way again (``NATIVE_CODES_SAME_REQUEST_FAILS_AGAIN``).

    A limit on the sources fails again; a limit the engine met on its time or memory may pass,
    and a limit a calculation's program reached is its program's, decided by its own rule.
    """
    if code == "native_relational_limit":
        return not (service_code and service_code.startswith("relational_"))
    return code in NATIVE_CODES_SAME_REQUEST_FAILS_AGAIN


def _with_engine_fault_observation(result, observation, step, context):
    """``result`` with what its engine said when it stopped (from 1.0.221). Codes only are logged."""
    from functions_orchestration_turn_ledger import ledger_of

    step = step if isinstance(step, dict) else {}
    log_event(
        "[ORCHESTRATION_NATIVE] The engine of a step stopped before it produced a result.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step.get("step_id"),
            ),
            "stage": "tabular_execution", "observation_code": observation["code"],
            "engine_code": observation["engine_code"], "engine_stage": observation["stage"],
            "native_operation": observation.get("operation"),
            "document_count": len(observation.get("document_ids") or ()),
            "column_named": "column" in observation,
        },
        level=logging.WARNING,
    )
    ledger_of(context).append(
        "step", "server", "observation", run_id=getattr(context, "run_id", None),
        step_id=step.get("step_id"), capability_id=step.get("capability_id"),
        code=observation["code"], count=len(observation.get("document_ids") or ()),
    )
    result["failure"]["subject_sha256"] = observation_subject(observation)
    return {**result, "observation": observation}


def _with_request_observation(result, observation, step, context):
    """``result`` with what its request named that the source does not hold (from 1.0.189)."""
    from functions_orchestration_turn_ledger import ledger_of

    if observation is None:
        return result
    log_event(
        "[ORCHESTRATION_NATIVE] A step asked its table for names the table does not hold.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step.get("step_id"),
            ),
            # Counts and the closed kind only: names are the source's own text.
            "stage": "tabular_preparation", "observation_code": observation["code"],
            "name_kind": observation["kind"], "names_not_found_count": len(observation["names_not_found"]),
            "names_that_exist_count": len(observation["names_that_exist"]),
        },
        level=logging.WARNING,
    )
    ledger_of(context).append(
        "step", "server", "observation", run_id=getattr(context, "run_id", None),
        step_id=step.get("step_id"), capability_id=step.get("capability_id"),
        code=observation["code"], count=len(observation["names_not_found"]),
    )
    result["failure"]["subject_sha256"] = observation_subject(observation)
    return {**result, "observation": observation}


def _runtime(step, context, user_id, binding):
    if type(binding) is not NativeOrchestrationBridge:
        raise NativeOrchestrationBridgeError("native_binding_required")
    if (
        type(step) is not dict or step.get("role") != "reason"
        or step.get("enabled", True) is not True or getattr(context, "plan_contract_version", None) != 2
        or not callable(getattr(context, "result_producer", None))
        or not callable(getattr(context, "result_guard_token_for_step", None))
        or type(step.get("inputs", {})) is not dict
    ):
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    prepared = (
        binding.native_operation == "relate"
        and step.get("arguments", {}).get("calculation_mode") == "prepared-v1"
    )
    if step.get("inputs") and not (prepared and set(step["inputs"]) == {"preparation"}):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    if binding.request_builder is build_native_orchestration_request:
        arguments = validate_native_orchestration_arguments(step.get("arguments"))
        if arguments["native_operation"] != binding.native_operation or arguments["task_type"] != binding.task_type:
            raise NativeOrchestrationBridgeError("native_outputs_invalid")
    elif binding.native_operation == "relate":
        raise NativeOrchestrationBridgeError("native_binding_required")
    service = getattr(context, "result_service", None)
    if not isinstance(service, OrchestrationResults):
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    producer = context.result_producer(step)
    if type(producer) is not ProducerIdentity or (
        producer.user_id != user_id or producer.user_id != getattr(context, "user_id", None)
        or producer.conversation_id != getattr(context, "conversation_id", None)
        or producer.run_id != getattr(context, "run_id", None)
        or producer.attempt_index != getattr(context, "attempt_index", None)
        or producer.step_id != step.get("step_id") or producer.capability_id != step.get("capability_id")
        or producer.capability_id not in ("tabular_analyze", "document_analyze")
    ):
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    expected = {spec.name: spec.kind for spec in binding.output_specs}
    declared = step.get("outputs")
    if (
        type(declared) is not list or len(declared) != len(expected)
        or any(type(value) is not dict or set(value) != {"name", "kind"} for value in declared)
        or {value["name"]: value["kind"] for value in declared} != expected
    ):
        raise NativeOrchestrationBridgeError("native_outputs_invalid")
    service.access.authorize_producer(producer)
    return service, producer


def _sources(step, context, service, *, require_current, require_replay=False, multiple=False):
    manifest = getattr(context, "source_manifest", None)
    if (
        type(manifest) is not list or not manifest or (not multiple and len(manifest) != 1)
        or any(type(source) is not dict or source.get("source_kind") != "tabular"
               or source.get("authorization_status") != "authorized" for source in manifest)
    ):
        raise NativeOrchestrationBridgeError("native_selection_unsupported")
    # A schema discovered during planning belongs to that source revision, not to
    # whatever later occupies the same document ID. Older plans have no such fence.
    from functions_orchestration_source_context import source_planning_revision

    revisions = getattr(context, "planning_source_revisions", None) or {}
    for source in manifest:
        expected = revisions.get(source.get("document_id"))
        if expected is not None and expected != source_planning_revision(source):
            raise NativeOrchestrationBridgeError("native_source_changed")
    arguments = step.get("arguments", {})
    if type(arguments) is not dict:
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    selected = arguments.get("document_ids", [])
    if (
        type(selected) is not list or (not multiple and len(selected) > 1)
        or (multiple and selected != [source.get("document_id") for source in manifest])
        or (selected and any(type(value) is not str for value in selected))
        or (not multiple and selected and selected[0] != manifest[0].get("document_id"))
        or arguments.get("left_document_id") or arguments.get("right_document_ids")
    ):
        raise NativeOrchestrationBridgeError("native_selection_unsupported")
    if require_replay:
        for source in manifest:
            locator = source.get("storage_locator")
            if (
                type(source.get("file_name")) is not str
                or os.path.splitext(source["file_name"])[1].lower() not in (".csv", ".xlsx", ".xls", ".xlsm")
                or type(locator) is not dict
                or any(type(locator.get(key)) is not str or not locator[key] for key in ("container", "blob_path"))
            ):
                raise NativeOrchestrationBridgeError("native_selection_unsupported")
    snapshots = analysis_source_snapshot(manifest)
    # The native engine reads the uploaded tabular file itself, so this is an input read.
    service.access.authorize_input_sources(snapshots, require_snapshot=require_current)
    return deepcopy(manifest), snapshots


def _input_fingerprint(step, context, binding):
    if binding.input_fingerprint_for_step is None:
        return None
    value = binding.input_fingerprint_for_step(step, context)
    if type(value) is not str or re.fullmatch(r"[a-f0-9]{64}", value) is None:
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    return value


def _guard(context, service, producer):
    token = context.result_guard_token_for_step(producer.step_id)
    if type(token) is not str or not token.strip() or token != token.strip():
        raise NativeOrchestrationBridgeError("native_guard_unavailable")
    service.access.authorize_producer(producer, for_write=True)
    service.store.prepare_orchestration_result(
        producer.user_id, producer.conversation_id, producer.run_id, producer.step_id, guard_token=token,
    )
    return token


def _validate_wait(wait, producer):
    from functions_native_tabular_compute import validate_native_compute_handle

    if type(wait) is not dict or set(wait) != {"kind", "handle"} or wait["kind"] != NATIVE_WAIT_KIND:
        raise NativeOrchestrationBridgeError("native_wait_invalid")
    try:
        validate_native_compute_handle(wait["handle"], producer.to_dict())
    except (ValueError, PermissionError) as exc:
        raise NativeOrchestrationBridgeError("native_wait_invalid") from exc
    return deepcopy(wait["handle"])


def _pending(native, producer):
    if native.get("reader") is not None or native.get("readers"):
        raise NativeOrchestrationBridgeError("native_result_invalid")
    wait = {"kind": NATIVE_WAIT_KIND, "handle": native.get("handle")}
    _validate_wait(wait, producer)
    return _step_result(
        status="waiting", summary="Native computation is pending; no result is ready to consume.",
        task_result=TaskResult(producer, "reason", "pending", ()), wait=wait,
    )


def _completeness(reader):
    value = reader.completeness
    fields = {"status", "expected_count", "actual_count", "coverage", "validation", "checks", "limitations", "preview"}
    if (
        type(value) is not dict or set(value) != fields
        or type(value["checks"]) is not list or type(value["limitations"]) is not list
        or value["coverage"] != reader.coverage or value["actual_count"] != reader.item_count
    ):
        raise NativeOrchestrationBridgeError("native_result_invalid")
    result = Completeness(
        value["status"], value["expected_count"], value["actual_count"],
        Coverage.from_dict(value["coverage"]), value["validation"],
        tuple(value["checks"]), tuple(value["limitations"]), value["preview"],
    )
    result.require_readable()
    return result


def _records(reader, cancel_requested):
    for index, row in enumerate(reader.iter_records()):
        if index % 256 == 0:
            _check_cancel(cancel_requested)
        yield row
    _check_cancel(cancel_requested)


def _retained_summary(task):
    records = next((item for item in task.outputs if item.output_name == "records"), None)
    return (
        f"Native computation retained all {records.item_count:,} records."
        if records is not None else "Native analysis retained its complete result."
    )


def _retain(
    native, context, service, producer, snapshots, binding, cancel_requested, input_fingerprint,
    zero_rows=None,
):
    """Persist a complete native result.

    ``zero_rows`` is ``(step, observe)`` for a step whose row expression may keep no row:
    when its records output holds none, ``observe()`` gives the filter observation of what
    the expression asked and what the table holds, before anything is published (from
    1.0.58). Outside the data range, the step fails with it; otherwise the result carries it.
    """
    from functions_native_analysis_results import NativeTabularResultReader

    _validate_wait({"kind": NATIVE_WAIT_KIND, "handle": native.get("handle")}, producer)
    expected = {spec.name: spec.kind for spec in binding.output_specs if spec.name != "coverage"}
    readers = native.get("readers")
    if (
        type(readers) is not dict or set(readers) != set(expected)
        or native.get("reader") is not (readers.get("records") or readers.get("analysis"))
    ):
        raise NativeOrchestrationBridgeError("native_result_invalid")
    outputs = []
    coverage = {"sources": deepcopy(snapshots), "outputs": {}}
    counts = []
    limitations = []
    summary = None
    record_count = None
    for name, kind in expected.items():
        reader = readers[name]
        if (
            not isinstance(reader, NativeTabularResultReader) or reader.kind != kind
            or analysis_source_snapshot(reader.sources) != snapshots or reader.sources != snapshots
        ):
            raise NativeOrchestrationBridgeError("native_result_invalid")
        complete = _completeness(reader)
        columns = tuple(RecordColumn.from_dict(column) for column in reader.columns)
        if tuple(column.name for column in columns) != reader.schema:
            raise NativeOrchestrationBridgeError("native_result_invalid")
        if kind == "records-v1":
            value = _records(reader, cancel_requested)
        else:
            _check_cancel(cancel_requested)
            value = reader.read_value(max_bytes=binding.max_analysis_bytes)
            _check_cancel(cancel_requested)
            if type(value) is not dict or not isinstance(value.get("summary"), str):
                raise NativeOrchestrationBridgeError("native_result_invalid")
            summary = value["summary"]
        outputs.append(NamedOutput(name, kind, value, complete, columns))
        if name == "records":
            record_count = complete.actual_count
        coverage["outputs"][name] = complete.to_dict()
        counts.append(complete.coverage)
        limitations.extend(complete.limitations)
    if any(count != counts[0] for count in counts):
        raise NativeOrchestrationBridgeError("native_result_invalid")
    outputs.append(NamedOutput(
        "coverage", "structured-v1", coverage,
        Completeness("complete", 1, 1, counts[0], "valid", ("native_complete_output_coverage",),
                     tuple(dict.fromkeys(limitations))),
    ))
    _check_cancel(cancel_requested)
    observation = None
    if zero_rows is not None and record_count == 0:
        observation = zero_rows[1]()
        _refuse_outside_data_range(observation, record_count)
        _check_cancel(cancel_requested)
    guard_token = _guard(context, service, producer)
    options = {"input_fingerprint": input_fingerprint} if input_fingerprint is not None else {}
    task = service.persist_task_result(
        producer=producer, role="reason", status="complete", outputs=outputs, sources=snapshots,
        origin="grounded", source_policy=binding.source_policy, guard_token=guard_token, **options,
    )
    _check_cancel(cancel_requested)
    result = _step_result(status="completed", summary=summary or _retained_summary(task), task_result=task)
    return _with_step_observation(result, observation, zero_rows[0], context) if observation else result


def _finish(
    native, context, service, producer, snapshots, binding, cancel_requested, input_fingerprint,
    zero_rows=None,
):
    if type(native) is not dict:
        raise NativeOrchestrationBridgeError("native_result_invalid")
    status = native.get("status")
    if status == "pending":
        return _pending(native, producer)
    if status == "cancelled":
        raise NativeOrchestrationBridgeError("native_cancelled")
    if status == "failed":
        if native.get("failure_code") == STORAGE_FAILURE_CODE:
            raise NativeOrchestrationBridgeError("native_storage_unavailable")
        # The engine's code, stage and column go on with the failure (from 1.0.221).
        raise EngineFaultError(native)
    if status != "completed":
        raise NativeOrchestrationBridgeError("native_result_invalid")
    return _retain(
        native, context, service, producer, snapshots, binding, cancel_requested, input_fingerprint,
        zero_rows=zero_rows,
    )


# The native operations whose records are the rows a row expression keeps.
_ROW_EXPRESSION_OPERATIONS = frozenset({"query", "transform"})


def _zero_rows_observer(step, context, manifest, settings, producer, binding, cancel_requested):
    """``(step, observe)`` for ``_retain``, or None for a step without a row expression (from 1.0.58).

    ``observe()`` reads the selected table once more, only when the expression kept no row,
    and returns the filter observation the relational engine gives a filter
    (``filter_conditions_observation``): each column the expression compares with a value it
    writes, and what that column holds. None when the table has no row, and when the
    calculation's reader cannot read this file the native query read (a sheet it does not
    open, a format it does not read): that is logged, and the result is kept as it was.
    """
    if binding.native_operation not in _ROW_EXPRESSION_OPERATIONS:
        return None
    arguments = step.get("arguments") if isinstance(step.get("arguments"), dict) else {}
    expression = arguments.get("query_expression")
    if not isinstance(expression, str) or not expression.strip():
        return None

    def observe():
        from functions_orchestration_merge import build_tabular_merge_sources, tabular_calculation_limits
        from functions_tabular_csv_query import tabular_csv_query_conditions
        from functions_tabular_merge import TabularMergeError, read_tabular_source_records
        from functions_tabular_relational import RelationalRow, filter_conditions_observation

        try:
            sources = build_tabular_merge_sources(
                manifest, producer.user_id, byte_reader=getattr(context, "merge_source_reader", None),
            )
            with read_tabular_source_records(
                sources[0], sheet=arguments.get("selected_sheet"), limits=tabular_calculation_limits(settings),
                cancel_requested=cancel_requested,
            ) as (columns, records, _selected):
                condition = tabular_csv_query_conditions(expression, columns)
                rows = tuple(RelationalRow(values, ()) for _number, values in records)
        except (TabularMergeError, ValueError) as exc:
            log_event(
                "[ORCHESTRATION_NATIVE] A row expression that kept no row could not be observed.",
                extra={
                    **workflow_log_context(
                        run_id=getattr(context, "run_id", None),
                        conversation_id=getattr(context, "conversation_id", None),
                        step_id=step.get("step_id"),
                    ),
                    "stage": "tabular_query_observation", "error_type": type(exc).__name__,
                    "reason": getattr(exc, "code", None) if isinstance(getattr(exc, "code", None), str) else None,
                },
                level=logging.WARNING,
            )
            return None
        if not rows:
            return None
        found = filter_conditions_observation(condition, rows, step.get("step_id"))
        return _calculation_observation({"steps": [{"observation": found}], "output_rows": 0})

    return step, observe


def _execute_relational(step, context, service, producer, manifest, snapshots, binding, settings, cancel_requested):
    """Run the bounded deterministic extension without a provider or native job."""
    from functions_orchestration_merge import build_tabular_merge_sources, tabular_calculation_limits
    from functions_tabular_merge import read_tabular_source_records
    from functions_tabular_relational import calculate_relational_sources

    arguments = validate_native_orchestration_arguments(step["arguments"])
    limits = tabular_calculation_limits(settings)
    fingerprint = _input_fingerprint(step, context, binding)
    sources = build_tabular_merge_sources(
        manifest, producer.user_id, byte_reader=getattr(context, "merge_source_reader", None),
    )
    with orchestration_file_policy(allow_generated_files=False):
        datasets = {}
        for source, selected in zip(sources, arguments["relational_spec"]["datasets"]):
            def open_table(source=source, selected=selected):
                _check_cancel(cancel_requested)
                return read_tabular_source_records(
                    source, sheet=selected.get("sheet"), header_row=selected.get("header_row"),
                    cell_range=selected.get("cell_range"), table_id=selected.get("table_id"),
                    limits=limits, cancel_requested=cancel_requested,
                )

            datasets[selected["alias"]] = open_table
        calculated = calculate_relational_sources(
            arguments["relational_spec"], datasets, limits=limits, cancel_requested=cancel_requested,
        )
    _check_cancel(cancel_requested)
    service.access.authorize_input_sources(snapshots, require_snapshot=True)
    calculated["coverage"]["source_snapshots"] = deepcopy(snapshots)
    coverage = Coverage(len(snapshots), len(snapshots), "sources")
    checks = ("complete_authorized_tables", "validated_relational_operations", "precise_decimal_values",
              "declared_match_cardinality", "exact_row_lineage")
    count = len(calculated["records"])
    empty = _state_columns_without_a_value(calculated)
    _refuse_outside_data_range(_calculation_observation(calculated["coverage"]), count)
    complete = Completeness("complete", count, count, coverage, "valid", checks, ())
    columns = tuple(RecordColumn.from_dict(column) for column in calculated["columns"])
    outputs = [
        NamedOutput("records", "records-v1", calculated["records"], complete, columns),
        NamedOutput("lineage", "records-v1", calculated["lineage"], complete, (
            RecordColumn("result_row", "integer"), RecordColumn("sources", "array"),
        )),
        NamedOutput("coverage", "structured-v1", calculated["coverage"],
                    Completeness("complete", 1, 1, coverage, "valid", checks, ())),
    ]
    token = _guard(context, service, producer)
    options = {"input_fingerprint": fingerprint} if fingerprint is not None else {}
    task = service.persist_task_result(
        producer=producer, role="reason", status="complete", outputs=outputs, sources=snapshots,
        origin="grounded", source_policy=binding.source_policy, guard_token=token, **options,
    )
    _check_cancel(cancel_requested)
    return _with_calculation_observation(
        _step_result(
            status="completed",
            summary=_with_columns_without_a_value(
                f"Calculated and retained {count:,} records from {len(snapshots)} files.", empty, calculated,
            ),
            task_result=task,
        ),
        calculated["coverage"], step, context,
    )


# Where a finding holds its closer look, and what is kept of one once it has been given: which
# part it showed, and whether that part had changed. The part as written is about a program
# its author no longer holds, and the step's saved state has a size limit.
CLOSER_LOOK = "closer_look"
_CLOSER_LOOK_KEPT = ("part", "step", "step_index", "given_before", "part_changed_since_last_given")
# How many other findings of one pass are shown with their part as written. They go back in the
# same message as the first, which is saved with the step, so they are shown without the
# operation's contract and only the first few.
CLOSER_LOOK_OTHERS = 3


def _told(finding):
    """What one finding said, without its program or its position in that program."""
    told = {
        key: deepcopy(finding[key]) for key in ("category", "check", "location", "feedback")
        if key in finding
    }
    look = told["feedback"].get(CLOSER_LOOK) if isinstance(told.get("feedback"), dict) else None
    if isinstance(look, dict):
        told["feedback"][CLOSER_LOOK] = {key: look[key] for key in _CLOSER_LOOK_KEPT if key in look}
    return told


def _without_closer_look(told):
    """A finding as it was told, less the closer look it may have been given with."""
    feedback = told.get("feedback") if isinstance(told, dict) else None
    if not isinstance(feedback, dict) or CLOSER_LOOK not in feedback:
        return told
    plain = {key: value for key, value in told.items() if key != "feedback"}
    rest = {key: value for key, value in feedback.items() if key != CLOSER_LOOK}
    if rest:
        # A finding with no detail of its own has no feedback but its closer look.
        plain["feedback"] = rest
    return plain


def _server_words(told):
    """A finding as it was told, less its closer look and what it repeats of its author's words."""
    plain = _without_closer_look(told)
    feedback = plain.get("feedback") if isinstance(plain, dict) else None
    if not isinstance(feedback, dict) or not any(name in feedback for name in _AUTHOR_WORDS):
        return plain
    return {**plain, "feedback": {key: value for key, value in feedback.items() if key not in _AUTHOR_WORDS}}


def _given_before(told, finding):
    """Whether this step's author has been told this finding, with or without a closer look."""
    plain = _server_words(_told(finding))
    return any(_server_words(item) == plain for item in told or () if isinstance(item, dict))


def _part_changed(look, before, now):
    """Whether the part a closer look shows differs from the same part of the program before it.

    ``None`` when the program before holds no such part to compare: a step is found by its ID,
    since its position may have moved.
    """
    if not isinstance(before, dict) or not isinstance(now, dict):
        return None
    part = look.get("part")
    if part == "step":
        mine = next((
            step for step in now.get("steps") or () if isinstance(step, dict) and step.get("id") == look.get("step")
        ), None)
        theirs = next((
            step for step in before.get("steps") or ()
            if isinstance(step, dict) and step.get("id") == look.get("step")
        ), None)
        return None if mine is None or theirs is None else mine != theirs
    if part in ("output", "rules_not_defined"):
        return before.get(part) != now.get(part)
    return before != now


def _closer_look(candidate, place, error=None, *, again=False, before=None):
    """A closer look at the place a finding names, or None when there is nothing to show.

    A finding its author has been given before, and one that names a rule and holds nothing
    to act on, go back with more (from 1.0.161): the part of the program the finding is about
    as its author wrote it, what the schema allows there, and for a row the data refused, how
    each column the field reads is read. A finding given before (``again``) also says whether
    that part changed since. ``place`` is the finding whose place is shown: the finding itself,
    or for a refused statement the finding its author's last program was returned for.
    ``before`` is the program the author held when it wrote ``candidate``.

    Until then a finding given before ended the step. In run 21 that ended five calculation
    steps of thirty, one of them after two of its 24 calls (FDA-06), and the one finding that
    held no detail ended TRE-14's first attempt on its fourth call.
    """
    from functions_tabular_relational import relational_closer_look

    try:
        look = relational_closer_look(
            candidate, check=place.get("check"), step_index=place.get("step_index"),
            location=place.get("location"),
        ) or {}
    except Exception as exc:
        # A closer look is more of a finding that already stands. One that cannot be built
        # leaves the finding as it is, and is recorded.
        log_event(
            "[ORCHESTRATION_NATIVE] A finding's closer look could not be built.",
            level=logging.WARNING,
            extra={"stage": "tabular_program_lowering", "error_type": type(exc).__name__},
        )
        look = {}
    readings = getattr(error, "closer_look", None)
    if isinstance(readings, dict):
        look.update(deepcopy(readings))
    if not look:
        return None
    if again:
        look["given_before"] = True
        changed = _part_changed(look, before, candidate)
        if isinstance(changed, bool):
            look["part_changed_since_last_given"] = changed
    return look


def _pass_findings(errors, first=None, *, told=()):
    """The other findings of the pass that made ``first``, as corrections without a program.

    One pass over a program states every fault it finds. The first is the correction; these
    go with it. An unread dataset the author has been told about is left out: it stands.
    """
    others, seen = [], {_finding_identity(first)} if isinstance(first, dict) else set()
    for error in errors or ():
        if _unread_stands(error, told):
            continue
        correction = _safe_program_correction(error)
        if correction is None:
            continue
        identity = _finding_identity(correction)
        if identity not in seen:
            seen.add(identity)
            others.append(correction)
    return others[:PASS_FINDINGS_MAX - 1]


RESULT_PROFILE_VALUES_MAX = 12
RESULT_PROFILE_VALUE_CHARS = 80


def _field_values(present):
    """What an output field holds, for its author's review: a range, or its few values."""
    if not present:
        return {}
    numbers = []
    for value in present:
        if type(value) in (int, float):
            value = str(value)
        try:
            number = Decimal(value) if type(value) is str else None
        except InvalidOperation:
            number = None
        if number is None or not number.is_finite():
            numbers = None
            break
        numbers.append(number)
    if numbers:
        return {"lowest": format(min(numbers), "f"), "highest": format(max(numbers), "f")}
    if not all(type(value) in (str, bool) for value in present):
        return {}
    counts = {}
    for value in present:
        counts[value] = counts.get(value, 0) + 1
    if len(counts) > RESULT_PROFILE_VALUES_MAX or any(
        type(value) is str and len(value) > RESULT_PROFILE_VALUE_CHARS for value in counts
    ):
        return {}
    return {"values": [
        {"value": value, "records": count}
        for value, count in sorted(counts.items(), key=lambda item: (-item[1], str(item[0])))
    ]}


def _result_profile(calculated):
    """What a program produced, for its author to read before the result is kept.

    Counts and the author's own names only: rows read from each dataset, rows after each
    step, records returned, and for each output field how many records hold no value and
    how many different values there are. No cell value, except that a filter which kept no
    rows carries its observation: a closed code, the values it asked for and the range of
    each column it compared (from 1.0.46; ``kept_no_rows`` from 0.261.546 before).

    From 0.261.549 an output field of numbers also states its lowest and highest, and a field
    of short text with few different values states each value and how many records hold it.
    A program whose every amount came out zero, or whose status field held one label for
    every record, was accepted by an author that could see only "1 different value" (run 12,
    TRE-04: no overpayment reported where three earlier runs found $1,600).
    """
    coverage = calculated.get("coverage") or {}
    records = calculated.get("records") or []
    fields = []
    for column in calculated.get("columns") or ():
        name = column.get("name")
        values = [record.get(name) for record in records]
        entry = {
            "name": name,
            "records_without_a_value": sum(1 for value in values if not holds_value(value)),
            "different_values": len({json.dumps(value, sort_keys=True, default=str) for value in values}),
        }
        entry.update(_field_values([value for value in values if holds_value(value)]))
        fields.append(entry)
    empty = columns_without_a_value(calculated)
    return {
        "rows_read": [
            {"dataset": item.get("dataset"), "rows": item.get("row_count"),
             "read_by_result": item.get("read_by_result")}
            for item in coverage.get("sources") or ()
        ],
        "rows_after_each_step": [
            {key: value for key, value in item.items() if key != "operation"}
            for item in coverage.get("steps") or () if isinstance(item, dict)
        ],
        "records_returned": len(records),
        "output_fields": fields,
        # The output fields no record holds a value in, by name (from 1.0.229): the same fact
        # the result's per-column counts keep once it is retained.
        **({"output_fields_without_a_value_in_any_record": empty} if empty else {}),
        **({"rules_not_defined": deepcopy(calculated["rules_not_defined"])}
           if calculated.get("rules_not_defined") else {}),
    }


def _state_columns_without_a_value(calculated):
    """Put the columns no record holds a value in into the calculation's coverage; return them.

    From 1.0.229. The coverage is what the answer reads, beside the rules the program states;
    the step's observation is built from it. The retained records keep the same fact per
    column, counted as they are written.
    """
    empty = columns_without_a_value(calculated)
    if empty:
        calculated["coverage"]["columns_without_a_value"] = {
            "columns": empty, "records": len(calculated["records"]),
        }
    return empty


def _with_columns_without_a_value(summary, empty, calculated):
    """The step's summary, stating how many of its columns hold no value (from 1.0.229).

    Before, a result whose columns held nothing read as a full one (run 24, TRE-14 t1:
    "Calculated and retained 152 prepared records", four of nine columns empty in all 152).
    """
    if not empty:
        return summary
    columns = len(calculated.get("columns") or ())
    if len(empty) == 1:
        return f"{summary} 1 of {columns:,} columns holds no value in any record."
    return f"{summary} {len(empty):,} of {columns:,} columns hold no value in any record."


def columns_without_a_value(calculated):
    """The output columns no record of a calculation's result holds a value in (from 1.0.229).

    In column order. Empty for a result with no records: a result that returned nothing is
    already stated by its record count and its filters' observations.
    """
    records = calculated.get("records") or []
    if not records:
        return []
    return [
        column.get("name") for column in calculated.get("columns") or ()
        if not any(holds_value(record.get(column.get("name"))) for record in records)
    ]


# The most a calculation step's observation holds in its step record, which is saved in the
# run and read whole by a plan revision (as much as it shows of one finding).
CALCULATION_OBSERVATION_MAX_CHARS = 6000


def _observation_chars(observation):
    return len(json.dumps(observation, ensure_ascii=False, default=str))


def _calculation_observation(coverage, statement=None):
    """The step result's record of what a completed calculation's result holds, or None.

    From 1.0.46. Each filter's observation is in the coverage the answer reads, by its step.
    The step record carries them to a plan revision, which reads saved step rows and not the
    coverage. A record over ``CALCULATION_OBSERVATION_MAX_CHARS`` keeps each column's range
    and leaves out the values asked for; past that, the codes and counts.

    From 1.0.229 it also states the output columns no record holds a value in
    (``columns_without_a_value``, from the coverage), and ``statement``, the statement its
    author kept the result with when it read the result. A step with neither a filter nor a
    rule observation gets ``calculation_columns_without_a_value`` as its own.
    """
    observation = _filters_and_rules_observation(coverage)
    empty = (coverage or {}).get("columns_without_a_value")
    if not isinstance(empty, dict) or not empty.get("columns"):
        return observation
    stated = _statement_at_review_observation(statement)
    if observation is None:
        from functions_tabular_relational import COLUMNS_WITHOUT_A_VALUE_OBSERVATION

        observation = {
            "code": COLUMNS_WITHOUT_A_VALUE_OBSERVATION, "records_returned": coverage.get("output_rows"),
        }
    observation = {
        **observation, "columns_without_a_value": deepcopy(empty),
        **({"statement_at_review": stated} if stated else {}),
    }
    if _observation_chars(observation) > CALCULATION_OBSERVATION_MAX_CHARS and stated:
        observation["statement_at_review"] = {
            key: value for key, value in stated.items() if key != "author_reason"
        }
    if _observation_chars(observation) > CALCULATION_OBSERVATION_MAX_CHARS:
        observation["columns_without_a_value"] = {
            "column_count": len(empty["columns"]), "records": empty.get("records"),
            "columns_not_listed": "larger_than_a_step_record_carries",
        }
    return observation


# What the server's check established when an author's statement about its own result kept
# that result: the program that ran already states the rule, with every field the rule names
# written and free to hold no value (from 1.0.161; recorded from 1.0.229).
STATEMENT_AT_REVIEW_CHECK = "rule_already_stated_by_the_kept_program"


def _statement_at_review_observation(statement):
    """The author's statement that kept its result, in the shape of a standing statement, or None.

    The kind, the name and what the check established are the server's facts. The reason is
    the author's own words, marked as such, with its bound.
    """
    if not isinstance(statement, dict) or statement.get("kind") not in STATEMENT_KINDS:
        return None
    name = statement.get("name") if isinstance(statement.get("name"), str) else ""
    reason = statement.get("reason") if isinstance(statement.get("reason"), str) else ""
    return {
        "stated_by": "calculation_author",
        "kind": statement["kind"],
        **({"name_checked": name[:STATEMENT_NAME_CHARS]} if name else {}),
        "server_check": STATEMENT_AT_REVIEW_CHECK,
        "author_reason": reason[:AUTHOR_REASON_CHARS],
        "author_reason_is": "the_author_s_own_words_not_checked_by_the_server",
    }


def _filters_and_rules_observation(coverage):
    """The observation of filters that kept no rows and of rules not defined, or None."""
    from functions_tabular_relational import (
        FILTER_MATCHED_NO_ROWS, FILTER_OBSERVATION_CODES, FILTER_OUTSIDE_DATA_RANGE,
        RULES_NOT_DEFINED_OBSERVATION,
    )

    filters = [
        deepcopy(item["observation"]) for item in (coverage or {}).get("steps") or ()
        if isinstance(item, dict) and isinstance(item.get("observation"), dict)
        and item["observation"].get("code") in FILTER_OBSERVATION_CODES
    ]
    rules = [
        {"rule": item.get("name"), "reason": item.get("reason"), "fields": list(item.get("fields") or ())}
        for item in (coverage or {}).get("rules_not_defined") or () if isinstance(item, dict)
    ]
    if not filters and rules:
        # A business rule the sources do not define, as the program stated it (from 1.0.55):
        # the plan revision and the answer state it as a gap.
        observation = {
            "code": RULES_NOT_DEFINED_OBSERVATION, "records_returned": coverage.get("output_rows"),
            "rules_not_defined": rules,
        }
        if _observation_chars(observation) > CALCULATION_OBSERVATION_MAX_CHARS:
            observation["rules_not_defined"] = [{"rule": item["rule"]} for item in rules]
        return observation
    if not filters:
        return None
    outside = sum(1 for item in filters if item["code"] == FILTER_OUTSIDE_DATA_RANGE)
    observation = {
        "code": FILTER_OUTSIDE_DATA_RANGE if outside else FILTER_MATCHED_NO_ROWS,
        "records_returned": coverage.get("output_rows"),
        "filters": filters,
        **({"rules_not_defined": [{"rule": item["rule"]} for item in rules]} if rules else {}),
    }
    if _observation_chars(observation) > CALCULATION_OBSERVATION_MAX_CHARS:
        observation["filters"] = [
            {**item, "columns_compared": [
                {name: value for name, value in column.items() if name != "filter_asks"}
                for column in item.get("columns_compared") or ()
            ]}
            for item in filters
        ]
        observation["values_asked_not_kept"] = "larger_than_a_step_record_carries"
    if _observation_chars(observation) > CALCULATION_OBSERVATION_MAX_CHARS:
        observation = {
            "code": observation["code"], "records_returned": observation["records_returned"],
            "filter_count": len(filters), "outside_data_range_count": outside,
            "detail_not_kept": "larger_than_a_step_record_carries",
        }
    return observation


def _with_calculation_observation(result, coverage, step, context, statement=None):
    """``result`` with the observation of what its result holds, logged and in the ledger.

    Codes and counts only in the log and the ledger: never a column, a value or a range.
    """
    return _with_step_observation(result, _calculation_observation(coverage, statement), step, context)


def _refuse_outside_data_range(observation, record_count):
    """Raise ``FilterOutsideDataRangeError`` for a step that kept no row because of it (from 1.0.58).

    A filter that keeps no row while what it asks lies inside the data is an answer ("no
    flight was delayed that long") and the step completes with its observation, as from
    1.0.46. One whose values the data cannot hold has selected the wrong thing, so the
    step's result is not published as an empty answer: before, it was, and the observation
    went only to the answer, which read an empty result as "nothing matched".
    """
    from functions_tabular_relational import FILTER_OUTSIDE_DATA_RANGE

    if record_count == 0 and isinstance(observation, dict) and observation.get("code") == FILTER_OUTSIDE_DATA_RANGE:
        raise FilterOutsideDataRangeError(observation)


def _with_bound_observation(result, observation, step, context):
    """``result`` with a passed bound's typed facts, logged and in the ledger (from 1.0.208)."""
    from functions_orchestration_turn_ledger import ledger_of

    log_event(
        "[ORCHESTRATION_NATIVE] A calculation passed a resource bound.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step["step_id"],
            ),
            "stage": "tabular_calculation", "observation_code": observation["code"],
            "bound": observation["bound"], "bound_limit": observation["limit"],
            "bound_measure": observation["measure"], "table_count": observation["tables"],
        },
        level=logging.WARNING,
    )
    ledger_of(context).append(
        "step", "server", "observation", run_id=getattr(context, "run_id", None),
        step_id=step["step_id"], capability_id=step.get("capability_id"),
        code=observation["code"], count=observation["tables"],
    )
    return {**result, "observation": observation}


def _with_step_observation(result, observation, step, context):
    """``result`` with a filter observation, logged and in the ledger, or as it was for None."""
    from functions_orchestration_turn_ledger import ledger_of

    if observation is None:
        return result
    filters = observation.get("filters")
    rules = observation.get("rules_not_defined")
    empty = observation.get("columns_without_a_value")
    empty_count = (
        len(empty["columns"]) if isinstance(empty, dict) and isinstance(empty.get("columns"), list)
        else empty.get("column_count", 0) if isinstance(empty, dict) else 0
    )
    count = (
        len(filters) if isinstance(filters, list) else observation["filter_count"]
        if "filter_count" in observation else len(rules) if isinstance(rules, list) else empty_count
    )
    log_event(
        "[ORCHESTRATION_NATIVE] A calculation filter kept none of the rows it was given."
        if filters is not None or "filter_count" in observation
        else "[ORCHESTRATION_NATIVE] A calculation stated rules its sources do not define."
        if rules is not None
        else "[ORCHESTRATION_NATIVE] A calculation result has columns no record holds a value in.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step["step_id"],
            ),
            "stage": "tabular_calculation", "observation_code": observation["code"],
            "filter_count": len(filters) if isinstance(filters, list) else observation.get("filter_count", 0),
            "record_count": observation.get("records_returned"),
            "rule_count": len(rules) if isinstance(rules, list) else 0,
            # From 1.0.229: output columns no record holds a value in, and whether the author
            # kept the result with a statement when it read it.
            "columns_without_a_value_count": empty_count,
            "statement_at_review": "statement_at_review" in observation,
            "observation_complete": "detail_not_kept" not in observation
            and "values_asked_not_kept" not in observation
            and not (isinstance(empty, dict) and "columns_not_listed" in empty),
        },
    )
    ledger_of(context).append(
        "step", "server", "observation", run_id=getattr(context, "run_id", None),
        step_id=step["step_id"], capability_id=step.get("capability_id"),
        code=observation["code"], count=count,
    )
    return {**result, "observation": observation}


def _earlier_findings(told, correction):
    """The findings this step's author was given before the one it is being given now.

    Each call to the author is a new message, so without these it holds only the latest
    finding and can undo an earlier correction while making this one. A step position is
    left out: it named a step of a program the author no longer has.
    """
    current = _told(correction) if isinstance(correction, dict) else None
    earlier = []
    for finding in told or ():
        if finding != current and finding not in earlier and finding.get("category") != "generation_incomplete":
            earlier.append(finding)
    also = [_told(item) for item in (correction or {}).get("also") or () if isinstance(item, dict)]
    return [item for item in earlier if item not in also][-EARLIER_FINDINGS_MAX:]


ESTABLISHED_PROGRAMS_MAX = 3


_PROGRAM_TABLE_KEYS = ("input", "left", "right", "result")


def _program_in_these_names(program, prepared_sources):
    """An earlier program restated with this turn's dataset names, or None when it cannot be.

    The planner names each source afresh every turn, so a program accepted earlier may call
    the same document by another name (run 10: ``contracts`` then ``contract_lines``). Its
    author copied the old name and the program was refused. The renaming is exact: a
    dataset is matched by its document, a table reference is one of the program's own
    table keys, and a column reference is renamed only when it is that dataset's name
    followed by one of that document's own headers. The datasets are put in this turn's
    order. A program that then fails this turn's checks is left out by the caller.
    """
    if not isinstance(program, dict) or not isinstance(program.get("datasets"), list):
        return None
    current = {
        item.get("document_id"): item for item in prepared_sources or ()
        if isinstance(item, dict) and isinstance(item.get("alias"), str)
    }
    renamed, columns, datasets = {}, {}, {}
    for dataset in program["datasets"]:
        if not isinstance(dataset, dict) or dataset.get("document_id") not in current:
            return None
        now = current[dataset["document_id"]]
        old, new = dataset.get("alias"), now["alias"]
        if not isinstance(old, str):
            return None
        renamed[old] = new
        for header in now.get("headers") or ():
            columns[f"{old}.{header}"] = f"{new}.{header}"
        datasets[dataset["document_id"]] = {**deepcopy(dataset), "alias": new}
    if len(set(renamed.values())) != len(renamed):
        return None
    step_ids = {
        item.get("id") for item in program.get("steps") or () if isinstance(item, dict)
    }
    if step_ids & set(renamed.values()) - set(renamed):
        return None

    def restate(value, key=None):
        if isinstance(value, dict):
            return {name: restate(item, name) for name, item in value.items()}
        if isinstance(value, list):
            return [restate(item, key) for item in value]
        if isinstance(value, str):
            if key in _PROGRAM_TABLE_KEYS and value in renamed:
                return renamed[value]
            return columns.get(value, value)
        return value

    restated = {
        name: restate(value, name) for name, value in program.items() if name != "datasets"
    }
    restated["datasets"] = [
        datasets[item["document_id"]] for item in prepared_sources
        if isinstance(item, dict) and item.get("document_id") in datasets
    ]
    return restated


def _established_programs(context, store, step, arguments, user_id, prepared_sources=None):
    """Programs accepted for earlier questions of this conversation over these same sources.

    Every calculation was authored from nothing, so two turns of one conversation could
    count the same population differently and give two figures for one thing (from
    0.261.524 the author is given what was accepted before it). Read only: the earlier
    runs are this person's, in this conversation, and each program is read from the record
    its own step saved. The newest ``ESTABLISHED_PROGRAMS_MAX`` are returned, newest first.
    Anything that cannot be read is left out; a calculation never fails for it.
    """
    conversation_id = getattr(context, "conversation_id", None)
    run_id = getattr(context, "run_id", None)
    wanted = sorted(arguments.get("document_ids") or ())
    if not conversation_id or not user_id or not wanted:
        return []
    found = []
    left_out = 0
    try:
        # Imported here so that a caller without the run store gets no earlier programs, not
        # a failed calculation.
        from functions_orchestration_checkpoints import CheckpointStore
        from functions_orchestration_runs import list_conversation_runs

        runs = list_conversation_runs(conversation_id, user_id, limit=40)
        for run in reversed(runs or []):
            if len(found) >= ESTABLISHED_PROGRAMS_MAX:
                break
            if not isinstance(run, dict) or run.get("id") == run_id or run.get("status") != "completed":
                continue
            if run.get("turn_id") == getattr(context, "turn_id", None):
                continue
            for planned in (run.get("plan") or {}).get("steps") or ():
                planned_arguments = planned.get("arguments") if isinstance(planned, dict) else None
                if (
                    not isinstance(planned_arguments, dict)
                    or planned.get("capability_id") != "tabular_analyze"
                    or planned_arguments.get("native_operation") != "relate"
                    # A program over some of these sources counts the rows of those sources
                    # (from 0.261.540). Run 10's TRE-09 calculated one baseline from two
                    # files and another from nine, 21 rows and then 23, because the
                    # second author was never shown the first program.
                    or not planned_arguments.get("document_ids")
                    or not set(planned_arguments.get("document_ids") or ()) <= set(wanted)
                    or not isinstance(planned.get("step_id"), str)
                ):
                    continue
                earlier = CheckpointStore(
                    store.container, run_id=run["id"], user_id=user_id, conversation_id=conversation_id,
                    turn_id=run.get("turn_id"), authorize=store.authorize,
                ).read_authoring_record(planned["step_id"])
                if isinstance(earlier, dict) and earlier.get("phase") == "retained" and isinstance(
                    earlier.get("program"), dict,
                ):
                    # From 0.261.540 the author is given the program in this turn's names,
                    # and only one that passes this turn's own checks.
                    program = _program_in_these_names(earlier["program"], prepared_sources)
                    try:
                        from functions_tabular_relational import (
                            check_relational_columns, normalize_relational_spec,
                        )
                        program = normalize_relational_spec(program, [
                            item for item in arguments["document_ids"]
                            if item in planned_arguments["document_ids"]
                        ])
                        check_relational_columns(program, {
                            item["alias"]: item["headers"] for item in prepared_sources
                            if isinstance(item, dict)
                        })
                    except Exception:
                        left_out += 1
                        continue
                    found.append({
                        "question": str(planned_arguments.get("question") or "")[:2000],
                        "program": program,
                    })
                    if len(found) >= ESTABLISHED_PROGRAMS_MAX:
                        break
    except Exception as exc:
        log_event(
            "[ORCHESTRATION_NATIVE] Earlier accepted programs could not be read.",
            level=logging.WARNING,
            extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id, step_id=step["step_id"]),
                "stage": "tabular_program_lowering", "error_type": type(exc).__name__,
            },
        )
        return []
    if found or left_out:
        log_event(
            "[ORCHESTRATION_NATIVE] Calculation author given earlier accepted programs.",
            extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id, step_id=step["step_id"]),
                "stage": "tabular_program_lowering", "established_program_count": len(found),
                # Earlier programs that do not fit this turn's sources as it reads them.
                "established_program_left_out_count": left_out,
            },
        )
    return found


# How long one established program may run to state its figures. It ran inside the step limit
# when it was accepted; here it is run once more for each later calculation, before that
# calculation's author is called, so it is given less. One that takes longer states no figure.
ESTABLISHED_FIGURES_SECONDS = 30


def _established_program_figures(program, datasets, limits, cancel_requested, context, step):
    """The figures an established program publishes on these sources now, or none when it does not run.

    The program was accepted for an earlier question and is restated in this turn's names. It is
    run here on the same tables the step's own program reads, so the figures are the earlier
    definition applied to today's data, never a number remembered from an earlier day. They
    are given to the step's author with the program, and every result of the step is checked
    against them (from 1.0.161). Nothing else it produces is kept. A program the data now
    refuses, or one that runs too long, publishes no figure, which is recorded. A run the
    person stopped stops here too.
    """
    from functions_tabular_relational import (
        TabularRelationalError, calculate_relational_sources, relational_result_figures,
    )
    from functions_tabular_transformations import TabularTransformationEvaluationError

    started = time.monotonic()
    figures, outcome = {}, "evaluated"
    try:
        figures = relational_result_figures(calculate_relational_sources(
            # An established program reads every dataset it declares: _established_programs
            # admits only one that passes normalization without allow_unread.
            program, {item["alias"]: datasets[item["alias"]] for item in program["datasets"]},
            limits=limits, cancel_requested=cancel_requested, max_seconds=ESTABLISHED_FIGURES_SECONDS,
        ))
    except (TabularRelationalError, TabularTransformationEvaluationError) as exc:
        if getattr(exc, "code", None) == "relational_cancelled":
            raise
        outcome = getattr(exc, "code", None) or type(exc).__name__
    except Exception as exc:
        # An earlier program is something the author is given, never something this step
        # depends on: one that cannot be run here states no figure, and the step goes on.
        outcome = type(exc).__name__
    log_event(
        "[ORCHESTRATION_NATIVE] Established program evaluated for the figures it publishes.",
        level=logging.INFO if outcome == "evaluated" else logging.WARNING,
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step["step_id"],
            ),
            "stage": "tabular_program_lowering",
            "evaluation_ms": int((time.monotonic() - started) * 1000),
            "evaluation_outcome": str(outcome)[:80], "figure_count": len(figures),
            "program_step_count": len(program.get("steps") or []),
        },
    )
    return figures


_ESTABLISHED_INSTRUCTIONS = (
    " established_programs holds programs accepted for earlier questions in this conversation "
    "over these sources or some of them, written with this preparation's dataset names, each "
    "with the question it answered and, in figures, each number field that holds one value in "
    "every record of its result on these sources now: the figures it published. A figure this "
    "question shares with an earlier one must come out the same: where this question needs the "
    "same population, joins or derived values, use the same steps, and change only what this "
    "question asks for. That is checked: a program that writes a field under the name of one "
    "of those figures must give it that value, however this question words it. A different "
    "figure takes another field name."
)


def _prepared_program_prompt(
    question, context_value, schema, *, correction=None, earlier=None, established=None,
):
    instructions = (
        "Author one closed deterministic tabular relational program for the approved question. "
        "Use only the exact preparation below and the supplied schema. Return JSON only, with no "
        "prose or additional wrapper. Do not hardcode fixture outcomes, document IDs outside the "
        "selection, new sources, SQL, Python, tools, or an external action. Keep every declared "
        "source, preserve exact identifiers and signed decimal values, and declare complete records, "
        "lineage and coverage through the relational result/output contract. Classify the complete "
        "relevant population before filtering: retain explicit unknown and excluded dispositions "
        "instead of turning an excluded record into a missing one or dropping it. If no program "
        "in the supplied schema can compute what the question asks from this preparation, return "
        'exactly {"cannot_be_written": {"missing": "<operation, column, dataset, limit or rule>", '
        '"name": "<the name of that one thing>", "reason": "<why it is needed>"}} and no program. '
        "The name is checked against the schema and the preparation."
    )
    if (correction or {}).get("category") == RESULT_REVIEW:
        instructions += (
            " The program in reviewed_program passed every check and ran on the complete "
            "sources. result_review states what it produced: the rows read from each dataset, "
            "the rows after each step, the records returned, and for each output field how "
            "many records hold no value and how many different values there are. Read it "
            "against the question. If that is the result the question needs, return exactly "
            '{"result_accepted": true}. If it shows the program does not answer the question, '
            "return the whole corrected program instead. Do not change the approved sources, "
            "question, horizon, output fields, token budget or requested effects."
        )
        if earlier:
            instructions += (
                " earlier_rejections lists what earlier programs for this same calculation "
                "were rejected for. Each still applies to a program you return."
            )
        payload = {
            "instructions": instructions, "question": question,
            "program_schema": schema, "complete_preparation": context_value,
            "reviewed_program": deepcopy(correction.get("program")),
            "result_review": deepcopy(correction.get("review")),
        }
        if earlier:
            payload["earlier_rejections"] = deepcopy(earlier)
        if established:
            payload["instructions"] += _ESTABLISHED_INSTRUCTIONS
            payload["established_programs"] = deepcopy(established)
        return json.dumps(payload, sort_keys=True, ensure_ascii=False)
    if correction is not None:
        instructions += (
            f" Correct the prior authored program. The closed validation category is "
            f"{correction.get('category')}, check {correction.get('check')}, "
            f"step index {correction.get('step_index')}. When a rejection object is supplied, it "
            "states what was wrong; use it. Do not change the approved sources, "
            "question, horizon, output fields, token budget or requested effects."
        )
        if correction.get("reply_incomplete") is True:
            instructions += (
                " The reply after that finding ended before it held a whole program, so nothing "
                "was read from it. Return the whole corrected program."
            )
        if correction.get("prior_attempt") is True:
            instructions += (
                " The rejected program and its finding are from the previous attempt at this "
                "same calculation."
            )
        if correction.get("also"):
            instructions += (
                " other_rejections lists every other fault the same pass found in the same "
                "program, each with its step index. Correct all of them in the program you "
                "return."
            )
        if isinstance((correction.get("feedback") or {}).get(CLOSER_LOOK), dict):
            instructions += (
                " rejection.feedback.closer_look is a closer look at the place that finding "
                "names: that part of the rejected program as it was written, what the schema "
                "allows there, and for a row the data refused how each column its field reads "
                "is read. Where it says given_before, this finding was given before, and "
                "part_changed_since_last_given says whether that part differs from the program "
                "it was last given for."
            )
        if earlier:
            instructions += (
                " earlier_rejections lists what earlier programs for this same calculation "
                "were rejected for. Each still applies to the program you return."
            )
    payload = {
        "instructions": instructions, "question": question,
        "program_schema": schema, "complete_preparation": context_value,
    }
    if isinstance((correction or {}).get("program"), dict):
        payload["rejected_program"] = deepcopy(correction["program"])
    rejection = {
        key: deepcopy(correction[key]) for key in ("location", "feedback")
        if isinstance((correction or {}).get(key), dict)
    }
    if rejection:
        # What was wrong, in the terms the authoring model already has: its own program and the
        # prepared headers. Never logged; the telemetry path reads the closed detail only.
        payload["rejection"] = rejection
    others = [
        {key: deepcopy(item[key]) for key in ("category", "check", "step_index", "location", "feedback")
         if key in item}
        for item in (correction or {}).get("also") or () if isinstance(item, dict)
    ]
    if others:
        payload["other_rejections"] = others
    if correction is not None and earlier:
        payload["earlier_rejections"] = deepcopy(earlier)
    if established:
        payload["instructions"] += _ESTABLISHED_INSTRUCTIONS
        payload["established_programs"] = deepcopy(established)
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _prepared_state(store, step_id, binding, fingerprint):
    from functions_orchestration_checkpoints import CheckpointError

    try:
        return store.load_lowering_state(
            step_id, binding=binding, input_fingerprint=fingerprint,
        )
    except CheckpointError as exc:
        if exc.code == "checkpoint_unavailable":
            return {
                "version": "tabular-program-lowering-v1",
                "phase": "context_checked", "calls_used": 0,
                "completion_contract_version": "harness-stop-v1",
            }
        raise


def _evaluation_correction(error):
    """A well-formed program that could not evaluate a row of the real data.

    The finding is the evaluator's own: which step and operand, the kind of value it expected
    and the kind it found. It carries no cell value. The author already holds its program and
    the kinds each column holds, so this is enough to revise the step.
    """
    from functions_tabular_relational import safe_native_detail

    detail = safe_native_detail(getattr(error, "detail", None))
    correction = {
        "category": error.code, "check": detail.get("check") or "step_evaluation",
        "step_index": detail.get("step_index", 0), "origin": "evaluation",
    }
    location = {key: value for key, value in detail.items() if key not in ("check", "step_index")}
    if location:
        correction["location"] = location
    # The author's own names, for the author only: the field and the columns it reads.
    if isinstance(getattr(error, "feedback", None), dict) and error.feedback:
        correction["feedback"] = deepcopy(error.feedback)
    else:
        # At least the rule in words (from 0.261.553). Every message of this class is a
        # fixed phrase with no value, header or name in it; three findings in one test run
        # reached their author as a code and a step number.
        correction["feedback"] = {"rule_broken": str(error)[:200]}
    return correction


def _saved_correction_admissible(correction):
    """Whether a correction read back from saved state is one this code would have saved."""
    from functions_tabular_relational import TabularRelationalError

    if correction.get("category") == RESULT_REVIEW:
        return isinstance(correction.get("review"), dict)
    if correction.get("origin") == "evaluation":
        return (
            isinstance(correction.get("category"), str)
            and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", correction["category"]) is not None
        )
    return _safe_program_correction(TabularRelationalError(
        correction["category"], detail={
            key: correction[key] for key in ("check", "step_index") if key in correction
        },
    )) is not None


# Faults in how the program is written or in which column it reads, each for one named check.
# Two tables sharing a column name, datasets that are not the planned documents in their
# planned order, and an effective-date column whose cell is not a date are corrected by
# changing the program.
#
# A join whose matches contradict the cardinality its author declared is returned too (from
# 0.261.477). The declaration is the author's statement about the data and the finding is the
# data's answer: which side repeats. It was held back because the easy correction is to
# declare the looser cardinality. Holding it back did not prevent that program: an author that
# declares the looser cardinality first is never stopped. It only ended the run for an author
# that declared the stricter one, without telling it what the data holds.
#
# Overlapping effective intervals and an invalid allocation or cumulative value are not
# listed: those are statements about the reference data itself, not about the program.
# A key column whose cell is empty or is not a text or number value is returned as well (from
# 0.261.478): the author named that column as the key, and the finding says which role and row.
# The column a cumulative sum is ordered by is the same kind of choice (from 0.261.481): the
# author named it as the date to order on, like the effective-date column, and a cell in it
# that is not a date is corrected by ordering on another column or filtering first.
#
# From 0.261.514 the list is the other way round: every finding goes back unless it is named
# below. What the reference data holds (overlapping intervals, an allocation the data cannot
# support) is told to the author too: it chose the tables, the keys and the filters, and the
# finding says what the data answered.
# The author's own statement that no program in the schema can compute the step (from
# 0.261.554). It is not a fault in a program, so it is not handed back to the author: it is
# kept as the step's last finding, which the planner is given when it revises the plan.
PROGRAM_NOT_EXPRESSIBLE = "relational_not_expressible"
AUTHOR_REASON_CHARS = 800
_NOT_RETURNED_CODES = frozenset({
    "relational_cancelled", "relational_schema_changed", PROGRAM_NOT_EXPRESSIBLE,
})


def _author_statement(program):
    """The reason an author gave for writing no program, or None when the reply is not one."""
    if not isinstance(program, dict) or set(program) != {"cannot_be_written"}:
        return None
    said = program["cannot_be_written"]
    reason = said.get("reason") if isinstance(said, dict) else said
    reason = " ".join(reason.split()) if isinstance(reason, str) else ""
    return reason[:AUTHOR_REASON_CHARS]


# The author's statement names one thing it says is missing, and the server checks the name
# (from 1.0.2). In one test run the statement ended 24 of 47 calculations: 20 on the author's
# first call and 4 after its own program had run, and 11 of those turns were then calculated
# on a later attempt. A statement was taken as said. One the schema or the preparation
# contradicts is now a finding for its author, like any other.
STATEMENT_REFUTED = "relational_statement_refuted"
# ``rule`` from 1.0.55: a business rule the question needs that the sources do not define (how to
# value accepted goods, a materiality threshold). In run 17 such statements were made as a
# limit or with no kind, refuted as such, and the step failed after its calls (TRIB-04, TRE-14).
STATEMENT_KINDS = ("operation", "column", "dataset", "limit", "rule")
STATEMENT_RULE = "rule"
STATEMENT_NAME_CHARS = 200
# A statement of no kind the server checks, made again after it was answered (from 1.0.189).
STATEMENT_NOT_NAMED = "not_named"
# What the server's check established when a statement of each kind stands, one value per
# branch of ``_judge_author_statement`` that returns (from 1.0.222). It is the part of the
# statement that is a fact; the author's reason is not checked.
STATEMENT_STANDS_BECAUSE = {
    # Not an operation of the schema, said again after every operation's contract was given.
    "operation": "not_an_operation_of_the_schema",
    # No prepared dataset has that alias.
    "dataset": "not_a_prepared_dataset",
    # No prepared dataset holds a column of that name.
    "column": "not_a_column_of_the_prepared_datasets",
    # A program of this step reached that limit.
    "limit": "limit_reached_by_a_program_of_this_step",
    # The sources may not define a rule, which no schema check can refute. It stands for an
    # author that holds no program and was told what a program can state.
    STATEMENT_RULE: "rule_not_checkable_and_no_program_held",
    # It named nothing, said again after the author was told what each kind names.
    STATEMENT_NOT_NAMED: "named_nothing_after_told_what_each_kind_names",
}


def author_statement_observation(feedback):
    """The step's observation for an author's statement that stands (from 1.0.222), or None.

    ``feedback`` is the standing statement's: ``author_reason``, ``missing`` and ``name``. The
    kind, the name and what the check established are the server's facts. The reason is the
    author's words, shown to the planner as such and never as a fact; it keeps its bound.
    """
    if not isinstance(feedback, dict):
        return None
    kind = feedback.get("missing")
    if kind not in STATEMENT_STANDS_BECAUSE:
        return None
    name = feedback.get("name")
    name = " ".join(name.split())[:STATEMENT_NAME_CHARS] if isinstance(name, str) else ""
    reason = feedback.get("author_reason")
    reason = " ".join(reason.split())[:AUTHOR_REASON_CHARS] if isinstance(reason, str) else ""
    return {
        "code": AUTHOR_STATEMENT_STANDS,
        "stated_by": "calculation_author",
        "kind": kind,
        **({"name_checked": name} if name else {}),
        "server_check": STATEMENT_STANDS_BECAUSE[kind],
        "author_reason": reason,
        "author_reason_is": "the_author_s_own_words_not_checked_by_the_server",
    }


def _names_nothing_was_answered(told):
    """Whether this step's author was told once that its statement named nothing (from 1.0.189)."""
    return any(
        isinstance(item, dict) and item.get("category") == STATEMENT_REFUTED
        and item.get("check") == "statement_names_nothing"
        for item in told or ()
    )


def _operation_contracts_were_given(told):
    """Whether this step's author has been given every operation's contract (from 1.0.46)."""
    return any(
        isinstance(item, dict) and item.get("category") == STATEMENT_REFUTED
        and item.get("check") == "statement_operation_unknown"
        for item in told or ()
    )


def _rule_contract_was_given(told):
    """Whether this step's author has been told it may compute the rest and state the rule (from 1.0.55)."""
    return any(
        isinstance(item, dict) and item.get("category") == STATEMENT_REFUTED
        and item.get("check") == "statement_rule_declarable"
        for item in told or ()
    )


def _rules_refuted_as_declarable(told):
    """The rules this step's author stated that the server answered as declarable (from 1.0.88)."""
    return {
        item["feedback"].get("rule")
        for item in told or ()
        if isinstance(item, dict) and item.get("category") == STATEMENT_REFUTED
        and item.get("check") == "statement_rule_declarable" and isinstance(item.get("feedback"), dict)
    }


def _limit_was_reached(told, name):
    """Whether a program of this step was returned for being longer than the named limit."""
    return any(
        isinstance(item, dict) and item.get("check") == "schema"
        and (item.get("location") or {}).get("schema_keyword") == "maxitems"
        and (item.get("location") or {}).get("schema_path") == name
        for item in told or ()
    )


# The finding a program was returned for, kept with a refused statement that its author made
# after it (from 1.0.95): what a rule stated again is answered with, and what the next attempt
# starts from.
OPEN_FINDING_KEYS = ("category", "check", "step_index", "location", "feedback", "also", "origin")
PROGRAM_FINDING = "program_finding"


def _program_open_finding(correction):
    """The finding the author's last program stands on, or None when it has none.

    A program the server returned for a finding stands on that finding. A refused statement
    made after it leaves it standing: the refusal carries it. A program that ran and was given
    for review has none.
    """
    if not isinstance(correction, dict) or not isinstance(correction.get("program"), dict):
        return None
    category = correction.get("category")
    if category == STATEMENT_REFUTED:
        carried = correction.get(PROGRAM_FINDING)
        return deepcopy(carried) if isinstance(carried, dict) else None
    if category in (RESULT_REVIEW, "generation_incomplete") or not isinstance(category, str):
        return None
    return {key: deepcopy(correction[key]) for key in OPEN_FINDING_KEYS if key in correction}


def _declares_rule(rule_fields_gap, name):
    """Whether a program's rules_not_defined states the named rule with no rule_fields gap."""
    return (
        rule_fields_gap.get("written") is True
        and name in (rule_fields_gap.get("rules_not_defined") or ())
        and not any(gap.get("rule") == name for gap in rule_fields_gap.get("rule_fields_gap") or ())
    )


# Kept with a refused statement made about a program that ran (from 1.0.161): its result is
# still its author's to keep.
PROGRAM_RAN = "program_ran"


def _program_ran(correction):
    """Whether the program its author holds ran and its result is still that author's to keep.

    True while the result is under review, and after a statement about it was refused: the
    refusal changes nothing about the result, which had passed every check and run.
    """
    if not isinstance(correction, dict) or not isinstance(correction.get("program"), dict):
        return False
    category = correction.get("category")
    return category == RESULT_REVIEW or (category == STATEMENT_REFUTED and correction.get(PROGRAM_RAN) is True)


def _statement_name(said):
    name = said.get("name") if isinstance(said, dict) else None
    return " ".join(name.split())[:STATEMENT_NAME_CHARS] if isinstance(name, str) else ""


def _rule_a_program_states(reply, program):
    """The rule a reply states that ``program`` already states fully, or None.

    The reply is the author's statement that no program can be written for want of a rule;
    ``program`` is the one whose result it was given to read. A rule that program names in
    ``rules_not_defined``, with every field it names written by the output and free to hold no
    value, is already everything the statement says. The name is compared as written.

    From 1.0.161. In run 21 a program that stated its rule this way ran four times in one
    attempt, and each time its author answered the result with the same rule (TRE-14 t1). The
    statement was refused as one a program can state, which this program did, until the same
    refusal came back and the step ended with no result.
    """
    from functions_tabular_relational import relational_rule_fields_gap

    said = reply.get("cannot_be_written") if isinstance(reply, dict) and set(reply) == {"cannot_be_written"} else None
    if not isinstance(said, dict) or said.get("missing") != STATEMENT_RULE:
        return None
    name = _statement_name(said)
    return name if name and _declares_rule(relational_rule_fields_gap(program), name) else None


def _judge_author_statement(
    program, source_headers, told, *, last_program=None, last_finding=None, last_program_ran=False,
):
    """Check what an author's statement names. Returns what stands, or raises the finding.

    What stands is the statement with the fact that was checked: an operation the schema does
    not have, a column or dataset the preparation does not hold, a limit a program of this
    step has reached, or a rule the server cannot refute. Anything else is refuted with what
    the schema or the preparation holds. ``last_program`` is the program its author holds: the
    last one it wrote in this step, or None. ``last_finding`` is the finding that program was
    returned for, or None. ``last_program_ran`` says that program ran and its result was
    given to its author to review.

    An operation is named in the author's words, and its name says nothing of what it means.
    From 1.0.46 an operation the schema names is refuted with that operation's contract, and
    the first statement of any other gets every operation's contract
    (``statement_operation_unknown``): the operations it could mean, with no list that maps
    words to operations. A statement made after that stands. Before, any name but an exact
    one stood: run 16 had "union" and "full outer join" statements while ``stack`` and
    ``join`` how full existed.
    """
    from functions_tabular_relational import (
        TabularRelationalError, relational_operation_contracts, relational_operation_names,
        relational_program_limits, relational_rule_fields_gap, relational_spec_schema,
    )

    said = program.get("cannot_be_written") if isinstance(program, dict) else None
    kind = said.get("missing") if isinstance(said, dict) else None
    name = said.get("name") if isinstance(said, dict) else None
    name = " ".join(name.split())[:STATEMENT_NAME_CHARS] if isinstance(name, str) else ""

    def refuted(check, **feedback):
        return TabularRelationalError(
            STATEMENT_REFUTED, detail={"check": check}, feedback=feedback,
        )

    if kind not in STATEMENT_KINDS or not name:
        if _names_nothing_was_answered(told):
            # Answered once with what each kind names; made again, it is the author's standing
            # statement, which the planner is given with its reason (from 1.0.189). Before, the
            # same refusal came back, the step ended revisable and the same plan ran again: in
            # run 23 (TRE-14 t1 and t5) each such attempt repeated the same two calls.
            return {"missing": STATEMENT_NOT_NAMED, "name": ""}
        raise refuted(
            "statement_names_nothing", kinds=list(STATEMENT_KINDS),
            given_kind=kind if isinstance(kind, str) else type(kind).__name__,
            name_given=bool(name),
            # What a name of each kind is checked against (from 1.0.189).
            what_each_kind_names={
                "operation": {"one_of": list(relational_operation_names())},
                "dataset": {"one_of": sorted(source_headers or {})},
                "column": {"a_header_of": {
                    alias: list(names) for alias, names in (source_headers or {}).items()
                    if isinstance(names, (list, tuple))
                }},
                "limit": {"one_of": sorted(relational_program_limits())},
                "rule": {"stated_in": "rules_not_defined"},
            },
            statement_stands_when_made_again=True,
        )
    headers = {
        alias: tuple(names) for alias, names in (source_headers or {}).items()
        if isinstance(names, (list, tuple))
    }
    # The datasets that hold a column of the stated name, as alias.header or as the header.
    holders = sorted(
        alias for alias, names in headers.items()
        if name in names or any(name == f"{alias}.{column}" for column in names)
    )
    if kind == "operation":
        operations = relational_operation_names()
        if name in operations:
            raise refuted(
                "statement_operation_exists", operation=name, operations=list(operations),
                contract=next(
                    contract for contract in relational_operation_contracts() if contract["operation"] == name
                ),
            )
        if not _operation_contracts_were_given(told):
            raise refuted(
                "statement_operation_unknown", operation=name,
                operation_contracts=relational_operation_contracts(),
                statement_stands_when_made_again=True,
            )
    elif kind == "dataset":
        if name in (source_headers or {}):
            raise refuted("statement_dataset_exists", dataset=name, datasets=sorted(source_headers))
    elif kind == "column":
        if holders:
            raise refuted("statement_column_exists", column=name, datasets=holders)
    elif kind == STATEMENT_RULE:
        # A rule no source defines cannot be checked against the schema. The first such
        # statement is answered with the program part that states it, because most of what a
        # question asks can still be computed.
        #
        # Until 1.0.88 a rule stated again stood as its own outcome. In run 18 an author was
        # told a rule was declarable, wrote a program whose rules_not_defined named fields its
        # output did not write (rule_fields), then stated the same rule again, and the step
        # ended calculation_rule_undefined (TRIB-04). Now the refuted statement does not
        # stand when it is made again: the refusal is returned with what the author's last
        # program lacks to state the rule. A rule the preparation holds as a column is refuted
        # too (TRE-14 stated "source_rule", a column whose values it had not been shown). What
        # stood until 1.0.161 was another rule, after the author was given the program part.
        # Each refusal costs a call, so the step's call budget, and the rule on a finding given
        # before, bound how often it is made.
        #
        # From 1.0.95 a rule made again that the last program already states fully is
        # answered with the finding that program was returned for. In run 19 (TRE-14, TRE-10)
        # an author declared the rule, was given an effective_interval_overlap or rule_fields
        # finding, and stated the declared rule five to seventeen times: each refusal told it
        # only that the rule was declarable, which its program already did.
        #
        # From 1.0.161 whether a rule statement stands is decided by what its author holds, not
        # by the name it gives the rule. A program is where a rule the sources do not define is
        # stated, so an author that holds a program is answered with that program: what it
        # lacks to state the rule, and the finding it was returned for or that it ran. Only an
        # author with no program, told once what a program can do, is taken at its word. In
        # run 21 two statements stood under another name while their authors held programs
        # with findings to correct (TRE-14 t1 and t3), and one author that never wrote a
        # program stated one rule ten times because the name was the same.
        made_again = name in _rules_refuted_as_declarable(told)
        holds_a_program = isinstance(last_program, dict)
        if holds_a_program or holders or not _rule_contract_was_given(told):
            schema = relational_spec_schema()["properties"]
            gap = relational_rule_fields_gap(last_program)
            states_it = _declares_rule(gap, name)
            returned_for = isinstance(last_finding, dict)
            raise refuted(
                "statement_rule_declarable", rule=name,
                rules_not_defined=_parameter_contract_of(schema["rules_not_defined"]),
                what_a_program_can_do=(
                    "Compute everything the question asks that does not depend on the rule, leave "
                    "the fields that do without a value, and state the rule in rules_not_defined; the "
                    "answer then states it as a gap."
                ),
                # What the same statement meets next: it stands only for an author with no program.
                statement_stands_when_made_again=not holds_a_program and not holders,
                **({"statement_made_again": True} if made_again else {}),
                **({"datasets_holding_a_column_of_this_name": holders} if holders else {}),
                last_program=gap,
                **({
                    "last_program_states_this_rule": states_it,
                    "last_program_finding": {
                        key: deepcopy(last_finding[key])
                        for key in ("category", "check", "step_index", "location", "feedback", "also")
                        if key in last_finding
                    },
                    "what_blocks_the_last_program": (
                        "The last program already states this rule in rules_not_defined. It was "
                        "returned for last_program_finding, not for the rule. Return that program "
                        "with last_program_finding corrected."
                    ) if states_it else (
                        "The last program was returned for last_program_finding. State this rule in "
                        "that program's rules_not_defined, correct last_program_finding and return "
                        "the program."
                    ),
                } if returned_for else {}),
                **({
                    "last_program_ran": True,
                    "what_keeps_or_changes_its_result": (
                        'The last program ran and its result was given for review. Return exactly '
                        '{"result_accepted": true} to keep that result, or return that program with '
                        "this rule stated in rules_not_defined to state the rule with it."
                    ),
                } if last_program_ran and not returned_for else {}),
            )
    else:
        limits = relational_program_limits()
        if name not in limits:
            raise refuted("statement_limit_unknown", limit=name, limits=limits)
        if not _limit_was_reached(told, name):
            raise refuted("statement_limit_not_reached", limit=name, allowed=limits[name])
    return {"missing": kind, "name": name}


def _parameter_contract_of(schema):
    from functions_tabular_relational import relational_parameter_contract

    return relational_parameter_contract(schema)


def _unreturned_failure(error):
    """What is kept of a failure its author is not given again."""
    kept = {"category": error.code}
    if error.code == PROGRAM_NOT_EXPRESSIBLE:
        kept.update({"check": "author_statement", "feedback": deepcopy(getattr(error, "feedback", None) or {})})
    return kept
# No program was read, or the fault is the server's own.
_NOT_RETURNED_CHECKS = frozenset({
    "json_parse", "json_object", "unexpected", "saved_program_normalization", "saved_program_selection",
})
_RETURNED_WITHOUT_A_CHECK = frozenset({
    "relational_spec_invalid", "relational_expression_invalid", "relational_source_unused",
})
# What the author is given when its program ran: not a rejection.
RESULT_REVIEW = "result_review"


def _prior_attempt_correction(context, store, step):
    """The last program of the previous attempt and what it was told, for a new attempt.

    A next attempt authors the program again. Without this it starts from nothing and can spend
    its calls finding what the previous attempt had already been told. The program is model
    input only: it is shown to the author as rejected and is never run. Nothing is carried when
    the previous attempt left no confirmed program with a finding this code would return.
    """
    from functions_orchestration_checkpoints import CheckpointError

    try:
        prior = store.load_prior_attempt_lowering(step["step_id"])
    except CheckpointError:
        return None
    if not isinstance(prior, dict):
        return None
    correction = deepcopy(prior["last_failure"])
    # An attempt that ended on a refused statement after its program was returned starts the
    # next one from that program and the finding it was returned for (from 1.0.95). Carrying
    # the refusal instead had the next author state the same rule again, and attempts 2 and 3
    # of TRE-14 and TRE-10 in run 19 ended within one or two calls.
    if correction.get("category") == STATEMENT_REFUTED and isinstance(correction.get(PROGRAM_FINDING), dict):
        correction = deepcopy(correction[PROGRAM_FINDING])
    correction.pop(PROGRAM_FINDING, None)
    if correction.pop(PROGRAM_RAN, None) is True and isinstance(correction.get("feedback"), dict):
        # The result that refused statement was about belonged to the previous attempt. This
        # attempt holds no result to keep, so the refusal is carried without the offer to keep it.
        for name in ("last_program_ran", "what_keeps_or_changes_its_result"):
            correction["feedback"].pop(name, None)
    correction["program"] = deepcopy(prior["program"])
    # What the previous attempt's author had been given, for this attempt's author to hold.
    correction["told_before"] = [
        _told(item) for item in prior.get("told") or () if isinstance(item, dict)
    ]
    try:
        if not _saved_correction_admissible(correction):
            return None
    except Exception:
        return None
    correction["prior_attempt"] = True
    log_event(
        "[ORCHESTRATION_NATIVE] Calculation program carried from the previous attempt.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step["step_id"],
            ),
            "stage": "tabular_program_lowering",
            "correction_category": correction["category"],
            "correction_check": correction.get("check"),
            "correction_origin": correction.get("origin") or "validation",
        },
    )
    return correction


# What a finding repeats of its author's own words. They are not something the server found, so
# they are no part of what makes a finding the same one again (from 1.0.161). In run 21 an
# author stated one rule ten times and was given one refusal ten times: each counted as new,
# because it quoted the reason back and the reason was worded differently (TRE-14 t3).
_AUTHOR_WORDS = ("author_reason",)


def _finding_identity(correction):
    """What the author is told by one finding, as the ledger's key. The program is not part of it."""
    from functions_orchestration_correction import finding_identity

    told = {
        key: correction[key] for key in (
            "category", "check", "step_index", "location", "feedback", "reply_tokens", "also", "review",
        ) if key in correction
    }
    if isinstance(told.get("feedback"), dict) and any(name in told["feedback"] for name in _AUTHOR_WORDS):
        told["feedback"] = {key: value for key, value in told["feedback"].items() if key not in _AUTHOR_WORDS}
    return finding_identity(told)


def _unread_stands(error, told):
    """Whether a program that leaves a dataset unread is accepted as written.

    Only when its result is a real dataset or step, at least one dataset is read, and its
    author has already been given an unread-dataset finding in this step or the attempt before.
    """
    feedback = getattr(error, "feedback", None) or {}
    return (
        getattr(error, "code", None) == "relational_source_unused"
        and feedback.get("result_is_a_dataset_or_step") is True
        and bool(feedback.get("datasets_the_result_reads"))
        and any(item.get("category") == "relational_source_unused" for item in told or ())
    )


def _unread_dataset_positions(correction):
    """Which planned documents a program's result did not read, as positions in the plan's order.

    Integers the server counted, never the names the author gave its datasets.
    """
    positions = ((correction or {}).get("feedback") or {}).get("positions_of_datasets_not_read")
    if type(positions) is not list or not all(type(item) is int and 0 <= item < 1000 for item in positions):
        return {}
    return {"unread_dataset_positions": ",".join(str(item) for item in positions[:50])}


class _EvaluationTimer:
    """How long one run of a calculation program took, and how often it asked whether its run
    was stopped (from 0.261.553).

    No record held either. In one test run a step over 300 rows reached the engine's time
    limit thirteen times, and the cause (a database read behind every such question) had to
    be found by running the engine outside the application.
    """

    def __init__(self, cancel_requested):
        self.cancel_requested = cancel_requested
        self.started = time.monotonic()
        self.asked = getattr(cancel_requested, "asked", None)

    def log(self, context, step, program, state, *, outcome):
        from functions_tabular_relational import RELATIONAL_EVALUATION_SECONDS

        counts = {}
        now = getattr(self.cancel_requested, "asked", None)
        if isinstance(self.asked, int) and isinstance(now, int):
            # How many times this run of the program read the run to ask whether it was stopped.
            counts["stop_check_reads"] = now - self.asked
        log_event(
            "[ORCHESTRATION_NATIVE] Calculation program evaluated.",
            extra={
                **workflow_log_context(
                    run_id=getattr(context, "run_id", None),
                    conversation_id=getattr(context, "conversation_id", None),
                    step_id=step["step_id"],
                ),
                "stage": "tabular_program_lowering",
                "evaluation_ms": int((time.monotonic() - self.started) * 1000),
                "evaluation_limit_ms": RELATIONAL_EVALUATION_SECONDS * 1000,
                "evaluation_outcome": str(outcome)[:80],
                "program_step_count": len(program.get("steps") or []) if isinstance(program, dict) else 0,
                "dataset_count": len(program.get("datasets") or []) if isinstance(program, dict) else 0,
                "calls_used": (state or {}).get("calls_used"),
                **counts,
            },
            level=logging.INFO,
        )


def _log_program_returned(context, step, correction, state, *, given=None, new=None, calls_limit=None):
    """Record a finding going back to the author: where it is, and whether it is the same again.

    ``given`` is the finding the author held when it wrote this program. The same finding at
    the same place means the revision did not change what was wrong. ``new`` says whether the
    author has been given this finding at any point in this step, which decides whether it is
    asked again.
    """
    from functions_tabular_relational import NATIVE_DIAGNOSTIC_KEYS, safe_native_detail

    place = safe_native_detail({
        "step_index": correction.get("step_index"), **(correction.get("location") or {}),
    })
    same = ("category", "check", "step_index", "location")
    log_event(
        "[ORCHESTRATION_NATIVE] Calculation program returned to its author.",
        extra={
            **workflow_log_context(
                run_id=getattr(context, "run_id", None),
                conversation_id=getattr(context, "conversation_id", None),
                step_id=step["step_id"],
            ),
            "stage": "tabular_program_lowering",
            "correction_category": correction["category"],
            "correction_check": correction.get("check"),
            "correction_origin": correction.get("origin") or "validation",
            "calls_used": state["calls_used"],
            "calls_limit": calls_limit if type(calls_limit) is int else LOWERING_MAX_CALLS,
            # How many findings of this pass went back together, this one included.
            "pass_finding_count": 1 + len(correction.get("also") or ()),
            **({"finding_new": new} if isinstance(new, bool) else {}),
            # Whether the finding went back with a closer look at the place it names, and
            # whether that was because its author had been given it before (from 1.0.161).
            "closer_look_given": isinstance((correction.get("feedback") or {}).get(CLOSER_LOOK), dict),
            "finding_given_before": ((correction.get("feedback") or {}).get(CLOSER_LOOK) or {}).get(
                "given_before",
            ) is True,
            # Named a budget, not tokens: the log layer keeps only the presence of a "token" field.
            **({"reply_budget": correction["reply_tokens"]} if type(correction.get("reply_tokens")) is int else {}),
            **{NATIVE_DIAGNOSTIC_KEYS[key]: value for key, value in place.items() if key != "check"},
            "correction_repeated": isinstance(given, dict) and all(
                given.get(key) == correction.get(key) for key in same
            ),
            **_unread_dataset_positions(correction),
        },
    )


def _safe_program_correction(error):
    from functions_tabular_relational import PROGRAM_SIZE_LIMIT_CODES, TabularRelationalError
    from functions_tabular_transformations import TabularTransformationEvaluationError

    if isinstance(error, TabularTransformationEvaluationError):
        return _evaluation_correction(error)
    if not isinstance(error, TabularRelationalError):
        return None
    category = error.code
    detail = error.detail or {}
    check = detail.get("check")
    # Every finding goes back to the program's author unless it is marked here (from
    # 0.261.514). Before, a finding went back only if its check was listed, and the list kept
    # missing some: a step ended on the first unlisted one without its author being told.
    if (
        type(category) is not str or category in _NOT_RETURNED_CODES
        # A limit on the sources is the plan's. A limit the program's own steps reached is its
        # author's to correct, and says how many rows each step produced (from 0.261.546).
        or category.endswith("_limit") and not (
            category in PROGRAM_SIZE_LIMIT_CODES and isinstance(getattr(error, "feedback", None), dict)
        )
        or check in _NOT_RETURNED_CHECKS
        # Which documents the program reads is the plan's, except their order, which it wrote.
        # and the names it gave the datasets, which the preparation fixed (from 0.261.540).
        or category == "relational_selection_invalid" and check not in (
            "document_ids_mismatch", "dataset_names_mismatch",
        )
        # A fault with no check is not located in the program: a source that changed under
        # the run, or a table the reader could not use. Four codes went back without one.
        or not check and category not in _RETURNED_WITHOUT_A_CHECK
    ):
        return None
    correction = {
        "category": category,
        "check": detail.get("check") or "closed_validation",
        "step_index": detail.get("step_index", 0),
    }
    location = {key: value for key, value in detail.items() if key not in ("check", "step_index")}
    if location:
        correction["location"] = location
    if isinstance(getattr(error, "feedback", None), dict):
        correction["feedback"] = deepcopy(error.feedback)
    return correction


def _approved_preparation_request_digest(context, request, *, question=None):
    approved_request = getattr(context, "resolved_message", None) or getattr(
        context, "user_message", None,
    ) or question
    if not isinstance(approved_request, str) or not approved_request.strip():
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    return hashlib.sha256(canonical_bytes({
        "question": approved_request, "request": request,
    })).hexdigest()


def _preparation_sources_match(value, snapshots, prepared_sources, manifest):
    if (
        type(value) is not list
        or type(prepared_sources) is not list
        or len(value) != len(prepared_sources)
        or len(value) != len(snapshots)
        or len(value) != len(manifest)
    ):
        return False
    for bound, prepared, snapshot, source in zip(value, prepared_sources, snapshots, manifest):
        if (
            not isinstance(bound, dict) or not isinstance(prepared, dict)
            or bound.get("document_id") != prepared.get("document_id")
            or bound.get("document_id") != snapshot.get("document_id")
            or bound.get("document_id") != source.get("document_id")
            or bound.get("content_sha256") != prepared.get("content_sha256")
            or {key: item for key, item in bound.items() if key != "content_sha256"} != snapshot
        ):
            return False
    return True


def _bound_preparation_step(context, step):
    binding = (step.get("inputs") or {}).get("preparation") or {}
    step_id = (binding.get("binding") or {}).get("step_id")
    plan_steps = getattr(context, "plan_steps", None)
    if not isinstance(step_id, str) or type(plan_steps) is not list:
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    preparation_step = next(
        (candidate for candidate in plan_steps
         if isinstance(candidate, dict) and candidate.get("step_id") == step_id),
        None,
    )
    if (
        not isinstance(preparation_step, dict)
        or preparation_step.get("capability_id") != "tabular_analyze"
    ):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    preparation_arguments = validate_native_orchestration_arguments(
        preparation_step.get("arguments"),
    )
    if preparation_arguments.get("native_operation") != "prepare":
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    return preparation_step, preparation_arguments


def _source_with_content_fence(source, expected_digest):
    from functions_tabular_merge import TabularMergeSource

    if re.fullmatch(r"[a-f0-9]{64}", expected_digest or "") is None:
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")

    def load():
        content = source.load_bytes()
        if isinstance(content, bytearray):
            content = bytes(content)
        if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != expected_digest:
            raise NativeOrchestrationBridgeError("native_source_changed")
        return content

    return TabularMergeSource(
        source.source_id, source.file_name, load, extension=source.extension,
    )


def _execute_prepared_relational(
    step, context, service, producer, manifest, snapshots, binding, settings, cancel_requested,
):
    """Lower one prepared calculation, with a durable call ceiling and no tools."""
    from functions_orchestration_checkpoints import CheckpointError, CheckpointStore
    from functions_orchestration_merge import build_tabular_merge_sources, tabular_calculation_limits
    from functions_orchestration_source_names import SourceNames, sources_by_name_enabled
    from functions_orchestration_turn_ledger import Exchange, finding_has_detail, ledger_of
    from functions_orchestration_result_runtime import read_complete_input, resolve_step_inputs
    from functions_tabular_merge import TabularMergeSource, read_tabular_source_records
    from functions_tabular_relational import (
        RELATIONAL_EVALUATION_SECONDS,
        TabularRelationalError, calculate_relational_sources, check_relational_columns,
        normalize_relational_spec, relational_established_figure_changes, relational_program_findings,
        relational_spec_schema, with_operation_version,
    )
    from functions_orchestration_correction import calls_left_in_turn
    from functions_tabular_transformations import TabularTransformationEvaluationError

    invoke = getattr(context, "invoke_prompt", None)
    store = getattr(context, "completeness_store", None)
    checkpoint_binding = getattr(context, "completeness_binding", None)
    if (
        not callable(invoke) or getattr(invoke, "enforces_complete_generation", False) is not True
        or not isinstance(store, CheckpointStore) or not isinstance(checkpoint_binding, str)
    ):
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    readers = resolve_step_inputs(step, context)
    if set(readers) != {"preparation"}:
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    reader = readers["preparation"]
    if reader.reference.output_name != "context" or reader.reference.producer.capability_id != "tabular_analyze":
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    context_value = read_complete_input(reader, max_bytes=96 * 1024)
    _preparation_step, preparation_arguments = _bound_preparation_step(context, step)
    arguments = validate_native_orchestration_arguments(step["arguments"])
    if (
        type(context_value) is not dict
        or context_value.get("version") != "tabular-calculation-context-v1"
        or context_value.get("complete") is not True
        or context_value.get("analytical_request_sha256")
        != _approved_preparation_request_digest(
            context, preparation_arguments["preparation_request"],
            question=arguments["question"],
        )
    ):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    preparation_binding = step["inputs"]["preparation"]["binding"]
    preparation_task = context.task_results.get(preparation_binding["step_id"])
    if (
        preparation_task is None
        or [output.output_name for output in preparation_task.outputs] != ["context", "coverage"]
    ):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    coverage_reader = service.open_result(
        preparation_task.output("coverage"), require_current_sources=True,
    )
    coverage_reader.recheck()
    preparation_coverage = read_complete_input(coverage_reader)
    if (
        type(preparation_coverage) is not dict
        or preparation_coverage.get("complete") is not True
        or preparation_coverage.get("source_snapshots") != context_value.get("source_snapshots")
        or preparation_coverage.get("profile_sha256") != context_value.get("profile_sha256")
        or preparation_coverage.get("analytical_request_sha256")
        != context_value.get("analytical_request_sha256")
    ):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    prepared_sources = context_value.get("datasets")
    requested_sources = preparation_arguments["preparation_request"].get("datasets")
    if (
        type(prepared_sources) is not list
        or type(requested_sources) is not list
        or [item.get("document_id") for item in prepared_sources] != [
            item.get("document_id") for item in manifest
        ]
        or [item.get("document_id") for item in requested_sources] != [
            item.get("document_id") for item in manifest
        ]
        or [item.get("document_id") for item in preparation_coverage.get("datasets") or []]
        != [item.get("document_id") for item in manifest]
        or preparation_arguments.get("document_ids") != arguments["document_ids"]
        or any(
            prepared.get("alias") != requested.get("alias")
            or prepared.get("selection") != {
                key: requested[key]
                for key in ("header_row", "cell_range", "table_id") if key in requested
            }
            or [
                item.get("column") for item in prepared.get("context_columns") or []
                if isinstance(item, dict)
            ] != requested.get("context_columns")
            or [
                {"name": item.get("name"), "columns": item.get("columns")}
                for item in prepared.get("key_profiles") or []
                if isinstance(item, dict)
            ] != requested.get("key_profiles")
            or (
                "sheet" in requested
                and prepared.get("sheet") != requested["sheet"]
            )
            for prepared, requested in zip(prepared_sources, requested_sources)
        )
        or not _preparation_sources_match(
            context_value.get("source_snapshots"), snapshots, prepared_sources, manifest,
        )
        or context_value.get("profile_sha256") != hashlib.sha256(canonical_bytes({
            "datasets": prepared_sources,
            "source_snapshots": context_value.get("source_snapshots"),
            "analytical_request_sha256": context_value.get("analytical_request_sha256"),
        })).hexdigest()
    ):
        raise NativeOrchestrationBridgeError("native_inputs_unsupported")
    fingerprint = _input_fingerprint(step, context, binding)
    state = _prepared_state(store, step["step_id"], checkpoint_binding, fingerprint)
    limits = tabular_calculation_limits(settings)
    if fingerprint is None:
        raise NativeOrchestrationBridgeError("native_runtime_invalid")
    source_headers = {
        item["alias"]: item["headers"] for item in prepared_sources if isinstance(item, dict)
    }
    if state["phase"] in {"program_saved", "evaluating"}:
        try:
            # A saved program already passed the check below, which may have let an unread
            # dataset stand after its author was told.
            saved_program = normalize_relational_spec(
                state.get("program"), arguments["document_ids"], allow_unread=True,
            )
            check_relational_columns(saved_program, source_headers)
            if saved_program != state.get("program"):
                raise TabularRelationalError(
                    "relational_spec_invalid", detail={"check": "saved_program_normalization"},
                )
            prepared_by_id = {
                item["document_id"]: item for item in prepared_sources
                if isinstance(item, dict)
            }
            for dataset in saved_program["datasets"]:
                prepared = prepared_by_id[dataset["document_id"]]
                expected_selectors = {
                    "sheet": prepared.get("sheet"),
                    **prepared.get("selection"),
                }
                if (
                    dataset["alias"] != prepared["alias"]
                    or any(
                        dataset.get(name) != value
                        for name, value in expected_selectors.items()
                        if name in dataset
                    )
                    or "columns" in dataset and dataset["columns"] != prepared["headers"]
                ):
                    raise TabularRelationalError(
                        "relational_selection_invalid",
                        detail={"check": "saved_program_selection"},
                    )
        except (KeyError, TypeError, TabularRelationalError) as exc:
            raise CheckpointError("checkpoint_invalid") from exc
    sources = build_tabular_merge_sources(
        manifest, producer.user_id, byte_reader=getattr(context, "merge_source_reader", None),
    )
    sources = [
        _source_with_content_fence(source, prepared["content_sha256"])
        for source, prepared in zip(sources, prepared_sources)
    ]
    verified_sources = []
    for source in sources:
        content = source.load_bytes()
        verified_sources.append(TabularMergeSource(
            source.source_id, source.file_name, lambda value=content: value,
            extension=source.extension,
        ))
    service.access.authorize_input_sources(snapshots, require_snapshot=True)
    with orchestration_file_policy(allow_generated_files=False):
        datasets = {}
        for source, prepared in zip(verified_sources, prepared_sources):
            def open_table(source=source, prepared=prepared):
                return read_tabular_source_records(
                    source, sheet=prepared.get("sheet") or None,
                    header_row=prepared["selection"].get("header_row"),
                    cell_range=prepared["selection"].get("cell_range"),
                    table_id=prepared["selection"].get("table_id"),
                    limits=limits, cancel_requested=cancel_requested,
                )

            datasets[prepared["alias"]] = open_table

        correction = None
        if state["phase"] == "failure_saved":
            if (
                state.get("completion_confirmed") is not True
                or not isinstance(state.get("last_failure"), dict)
                or not isinstance(state.get("program"), dict)
                # The step already stopped on a finding its author had been given before.
                or state.get("finding_repeated") is True
            ):
                last_failure = state.get("last_failure") or {}
                failure_detail = {
                    key: last_failure[key] for key in (
                        "check", "step_index", "role", "missing_count", "category",
                    ) if key in last_failure
                } if isinstance(last_failure, dict) else {}
                raise TabularRelationalError(
                    last_failure.get("category", "relational_spec_invalid")
                    if isinstance(last_failure.get("category"), str)
                    else "relational_spec_invalid",
                    detail=failure_detail,
                )
            correction = deepcopy(state["last_failure"])
            correction["program"] = deepcopy(state["program"])
            if not _saved_correction_admissible(correction):
                raise TabularRelationalError(
                    correction["category"], detail={
                        key: correction[key] for key in ("check", "step_index")
                        if key in correction
                    },
                )
        elif state["phase"] == "context_checked" and state["calls_used"] == 0:
            correction = _prior_attempt_correction(context, store, step)
        # What every finding of this step said, in the order given. Restored with the state,
        # and started from the previous attempt's when its program is carried in.
        told = [dict(item) for item in state.get("told") or () if isinstance(item, dict)]
        if not told and isinstance(correction, dict):
            told = list(correction.pop("told_before", ()))
            # A reviewed result is not a rejection: it is not among what the author was told
            # was wrong.
            if correction.get("category") != RESULT_REVIEW and (not told or told[-1] != _told(correction)):
                told.append(_told(correction))
            del told[:-(LOWERING_MAX_CALLS + 1)]
        elif isinstance(correction, dict):
            correction.pop("told_before", None)
        # This step's author: its calls and the findings it has been given, restored from the
        # checkpoint and recorded in the turn's ledger. The checkpoint stays the authority a
        # resumed step reads. A finding carried from the previous attempt was given too, so
        # meeting it again here is a repeat.
        exchange = Exchange(
            ledger_of(context), "step", "program_author", LOWERING_MAX_CALLS,
            calls=state["calls_used"], given=state.get("findings"),
            run_id=getattr(context, "run_id", None), step_id=step["step_id"],
            capability_id=step.get("capability_id"),
        )
        seen = exchange.given
        if not seen and (correction or {}).get("prior_attempt") is True:
            exchange.carried(
                correction, code=correction.get("category"), rule=correction.get("check"),
                identity=_finding_identity(correction),
            )
        larger_budget = getattr(invoke, "larger_output_tokens", None)
        # Sources by name: the author reads and writes a label in place of each document ID,
        # in the preparation, in a rejected program and in the program it returns.
        names = SourceNames.of(sources_by_name_enabled(settings), arguments["document_ids"])

        # What was accepted for earlier questions over these sources, read once for the step.
        established = _established_programs(
            context, store, step, arguments, producer.user_id, prepared_sources,
        )

        # The figures each established program publishes on these sources now, read once for
        # the step. The author is given them with the program, by name and value, before it
        # writes anything, and each result of the step is checked against them.
        established_figures = [
            _established_program_figures(item["program"], datasets, limits, cancel_requested, context, step)
            for item in established
        ]
        for item, figures in zip(established, established_figures):
            if figures:
                item["figures"] = {name: format(value, "f") for name, value in figures.items()}

        def established_figure_changes(program, calculated):
            """The finding for a figure this result publishes with another value than an established one."""
            return relational_established_figure_changes(program, calculated, [
                {"position": position, "question": item.get("question"), "program": item["program"],
                 "figures": figures}
                for position, (item, figures) in enumerate(zip(established, established_figures)) if figures
            ])

        def calls_limit():
            """The most calls this step's author may make: its own so far and what the turn has left."""
            return min(
                LOWERING_MAX_CALLS, state["calls_used"] + calls_left_in_turn(exchange.ledger, settings),
            )

        def given_finding(finding, *, candidate=None, error=None, before=None):
            """Enter a finding in the ledger. Returns whether the author is asked again.

            A finding its author has been given, and one that holds nothing to act on, is
            entered with a closer look at the place it names in ``candidate``, the program it
            is about (from 1.0.161). The author is then asked again unless that same closer
            look has been given too: the part came back as it was, and there is no more to
            show. ``before`` is the program the author held when it wrote ``candidate``.
            """
            exchange.calls = state["calls_used"]
            exchange.ceiling = calls_limit()
            again = _given_before(told, finding)
            # A refused statement names no place of its own: its place is the finding its
            # author's last program was returned for.
            place = (
                (finding.get("feedback") or {}).get("last_program_finding")
                if finding.get("category") == STATEMENT_REFUTED else finding
            )
            look = None
            if isinstance(place, dict) and finding.get("category") != "generation_incomplete" and (
                again or finding_has_detail(finding) is False
            ):
                look = _closer_look(candidate, place, error, again=again, before=before)
            if look:
                finding["feedback"] = {**(finding.get("feedback") or {}), CLOSER_LOOK: look}
            others = 0
            for other in finding.get("also") or ():
                # Another finding of the same pass that names a rule and nothing else: the
                # part it is about, as written.
                if others < CLOSER_LOOK_OTHERS and isinstance(other, dict) and finding_has_detail(other) is False:
                    shown = _closer_look(candidate, other)
                    if shown:
                        shown.pop("contract", None)
                        other["feedback"] = {CLOSER_LOOK: shown}
                        others += 1
            told.append(_told(finding))
            told.extend(_told(item) for item in finding.get("also") or ())
            del told[:-4 * (LOWERING_MAX_CALLS + 1)]
            return exchange.finding(
                finding, identity=_finding_identity(finding),
                code=finding.get("category"), rule=finding.get("check"),
                closer_look=True if look else None,
            )

        while True:
            if state["phase"] == "call_reserved":
                raise NativeOrchestrationBridgeError(
                    "native_execution_failed", rule="lowering_call_uncertain",
                )
            if state["phase"] in ("program_saved", "evaluating") and (
                isinstance(state.get("program"), dict)
                and state.get("completion_confirmed") is True
            ):
                program = deepcopy(state["program"])
            else:
                if state["calls_used"] >= calls_limit():
                    raise NativeOrchestrationBridgeError(
                        "native_execution_failed", rule="lowering_call_limit",
                    )
                reservation = deepcopy(state)
                reservation.pop("program", None)
                reservation.pop("program_sha256", None)
                reservation.pop("last_failure", None)
                reservation.update({
                    "phase": "call_reserved", "calls_used": state["calls_used"] + 1,
                    "completion_confirmed": False, "findings": list(seen), "told": deepcopy(told),
                })
                state = store.save_lowering_state(
                    step["step_id"], reservation,
                    binding=checkpoint_binding, input_fingerprint=fingerprint,
                )
                # The output budget of this call: the binding's own, or the larger one a cut
                # reply was answered with.
                reply_tokens = state.get("reply_tokens")
                if not reply_tokens and callable(larger_budget):
                    # A whole program is a long reply: the author starts one step above the
                    # binding's own budget (from 0.261.514; 14 first replies of one test run
                    # were cut at it).
                    first_budget = larger_budget(getattr(invoke, "output_tokens", None))
                    reply_tokens = first_budget if type(first_budget) is int and first_budget > 0 else None
                exchange.call(calls=state["calls_used"], reply_budget=reply_tokens)

                def reserve_response_format_retry():
                    nonlocal state
                    if state["calls_used"] >= calls_limit():
                        raise NativeOrchestrationBridgeError(
                            "native_execution_failed", rule="lowering_call_limit",
                        )
                    retry_reservation = deepcopy(state)
                    retry_reservation.pop("program", None)
                    retry_reservation.pop("program_sha256", None)
                    retry_reservation.pop("last_failure", None)
                    retry_reservation.update({
                        "phase": "call_reserved", "calls_used": state["calls_used"] + 1,
                        "completion_confirmed": False,
                    })
                    state = store.save_lowering_state(
                        step["step_id"], retry_reservation,
                        binding=checkpoint_binding, input_fingerprint=fingerprint,
                    )
                    exchange.call(calls=state["calls_used"], reply_budget=reply_tokens)

                try:
                    response = invoke(
                        names.outbound(_prepared_program_prompt(
                            arguments["question"], context_value, relational_spec_schema(),
                            correction=correction, earlier=_earlier_findings(told, correction),
                            established=established,
                        )),
                        stage="tabular_program_lowering",
                        metadata={
                            "json_output": True, "complete_saved_analysis_input": True,
                            "require_complete_generation": True,
                            "before_response_format_retry": reserve_response_format_retry,
                            **({"output_tokens": reply_tokens} if reply_tokens else {}),
                        },
                    )
                    program = names.inbound(json.loads(response))
                    if _program_ran(correction):
                        # The author read what its program produced. It keeps the program, or
                        # returns another, which is checked and run as any program is.
                        kept = program == {"result_accepted": True}
                        # A rule the program that ran already states fully, stated again in
                        # reply to its result, keeps the result too (from 1.0.161): the program
                        # says everything the statement does.
                        restated = None if kept else _rule_a_program_states(program, correction["program"])
                        reply = program
                        if kept or restated:
                            program = deepcopy(correction["program"])
                        outcome = "accepted" if kept else "rule_already_stated" if restated else "revised"
                        if restated:
                            # The author answered its result with a statement, and the program
                            # that ran already states it, so the result is kept. The statement
                            # is kept with it for the step's observation (from 1.0.229). Before,
                            # it was recorded as the review's outcome and dropped (run 24,
                            # TRE-14 t1: four columns empty in all 152 records, kept this way).
                            state["statement_at_review"] = {
                                "kind": STATEMENT_RULE, "name": restated[:STATEMENT_NAME_CHARS],
                                "reason": _author_statement(reply) or "",
                            }
                        else:
                            state.pop("statement_at_review", None)
                        if outcome != "revised" or correction.get("category") == RESULT_REVIEW:
                            exchange.ledger.append(
                                "step", "program_author", "observation", code=RESULT_REVIEW,
                                outcome=outcome, attempt=state["calls_used"], **exchange.where,
                            )
                            log_event(
                                "[ORCHESTRATION_NATIVE] Calculation result reviewed by its author.",
                                extra={
                                    **workflow_log_context(
                                        run_id=getattr(context, "run_id", None),
                                        conversation_id=getattr(context, "conversation_id", None),
                                        step_id=step["step_id"],
                                    ),
                                    "stage": "tabular_program_lowering", "calls_used": state["calls_used"],
                                    "review_outcome": outcome,
                                    # The reply came after a statement about the result was refused.
                                    "after_refused_statement": correction.get("category") != RESULT_REVIEW,
                                },
                            )
                    statement = _author_statement(program)
                    if statement is not None:
                        said = program["cannot_be_written"]
                        statement_log = {
                            **workflow_log_context(
                                run_id=getattr(context, "run_id", None),
                                conversation_id=getattr(context, "conversation_id", None),
                                step_id=step["step_id"],
                            ),
                            "stage": "tabular_program_lowering", "calls_used": state["calls_used"],
                            "reason_chars": len(statement),
                            # The kind is one of STATEMENT_KINDS or not one of them; the name it
                            # gives is the author's text and is not logged.
                            "statement_kind": said.get("missing") if isinstance(said, dict)
                            and said.get("missing") in STATEMENT_KINDS else "not_named",
                            "after_result_review": (correction or {}).get("category") == RESULT_REVIEW,
                            # The author holds a program that ran, whose result is still its to keep.
                            "program_ran": _program_ran(correction),
                            # Whether the author had been given every operation's contract.
                            "after_operation_contracts": _operation_contracts_were_given(told),
                        }
                        try:
                            named = _judge_author_statement(
                                program, source_headers, told,
                                last_program=(correction or {}).get("program"),
                                last_finding=_program_open_finding(correction),
                                last_program_ran=_program_ran(correction),
                            )
                        except TabularRelationalError as refuted:
                            log_event(
                                "[ORCHESTRATION_NATIVE] Calculation author's statement was checked and returned.",
                                extra={
                                    **statement_log, "statement_check": refuted.detail.get("check"),
                                    # A rule refuted before and stated again (from 1.0.88).
                                    "statement_made_again": (refuted.feedback or {}).get("statement_made_again") is True,
                                    # Answered with the last program's open finding (from 1.0.95).
                                    "last_program_finding_given": isinstance(
                                        (refuted.feedback or {}).get("last_program_finding"), dict,
                                    ),
                                },
                            )
                            refuted.feedback = {**(refuted.feedback or {}), "author_reason": statement}
                            # The statement is not a program. The program its author is shown
                            # with the finding is the last one it wrote, where there is one.
                            program = (
                                deepcopy(correction["program"])
                                if isinstance((correction or {}).get("program"), dict) else None
                            )
                            raise refuted
                        exchange.ledger.append(
                            "step", "program_author", "observation", code=PROGRAM_NOT_EXPRESSIBLE,
                            outcome="stated", attempt=state["calls_used"], **exchange.where,
                        )
                        log_event(
                            "[ORCHESTRATION_NATIVE] Calculation author said no program can compute the step.",
                            extra=statement_log,
                        )
                        raise TabularRelationalError(
                            PROGRAM_NOT_EXPRESSIBLE, detail={"check": "author_statement"},
                            feedback={"author_reason": statement, **named},
                        )
                    if not isinstance(program, dict):
                        raise TabularRelationalError("relational_spec_invalid", detail={"check": "json_object"})
                    # This path admits both operation sets, so the version follows from the
                    # operations and is stated here, not checked against what was written.
                    program, authored_version = with_operation_version(program)
                    if authored_version != program.get("version"):
                        log_event(
                            "[ORCHESTRATION_NATIVE] Calculation program version set from its operations.",
                            level=logging.DEBUG,
                            extra={
                                **workflow_log_context(
                                    run_id=getattr(context, "run_id", None),
                                    conversation_id=getattr(context, "conversation_id", None),
                                    step_id=step["step_id"],
                                ),
                                "stage": "tabular_program_lowering",
                                "program_version": program.get("version"),
                                "authored_version_valid": authored_version in (
                                    "tabular-relate-v1", "tabular-relate-v2",
                                ),
                            },
                        )
                    try:
                        program = normalize_relational_spec(program, arguments["document_ids"])
                    except TabularRelationalError as unread:
                        # An unread dataset is told to the author once, as any finding is. A
                        # program that leaves one unread after that stands: the calculation
                        # runs and its coverage reports the datasets it did not read. Before
                        # 0.261.510 it was refused every time, and one program over eight to
                        # ten tables was the largest group of failed calculations in each run.
                        if not _unread_stands(unread, told):
                            raise
                        program = normalize_relational_spec(
                            program, arguments["document_ids"], allow_unread=True,
                        )
                        exchange.finding(
                            _told(_safe_program_correction(unread)), kind="observation", correctable=False,
                            code=unread.code, rule="unread_dataset_stands",
                        )
                        log_event(
                            "[ORCHESTRATION_NATIVE] Calculation program accepted with datasets unread.",
                            extra={
                                **workflow_log_context(
                                    run_id=getattr(context, "run_id", None),
                                    conversation_id=getattr(context, "conversation_id", None),
                                    step_id=step["step_id"],
                                ),
                                "stage": "tabular_program_lowering", "calls_used": state["calls_used"],
                                "unread_dataset_count": unread.detail.get("missing_count"),
                                "dataset_count": unread.detail.get("value_count"),
                                **_unread_dataset_positions({"feedback": unread.feedback}),
                            },
                        )
                    check_relational_columns(program, source_headers)
                    state = store.save_lowering_state(
                        step["step_id"], {
                            **state, "phase": "program_saved",
                            "program": deepcopy(program),
                            "program_sha256": hashlib.sha256(canonical_bytes(program)).hexdigest(),
                            "completion_confirmed": True,
                            "token_usage": deepcopy(getattr(context, "prompt_token_usage", {}) or {}),
                        }, binding=checkpoint_binding, input_fingerprint=fingerprint,
                    )
                except Exception as exc:
                    # Read the already-loaded class instead of importing here: an import that
                    # fails inside this handler would replace the authoring fault being handled.
                    # No instance can exist unless that module is loaded.
                    HarnessExecutionError = getattr(
                        sys.modules.get("functions_orchestration_execution"), "HarnessExecutionError", None,
                    ) or _NoHarnessExecutionError

                    if not isinstance(exc, (json.JSONDecodeError, TabularRelationalError, HarnessExecutionError)):
                        raise
                    if _program_ran(correction) and (
                        isinstance(exc, (json.JSONDecodeError, HarnessExecutionError))
                        or (getattr(exc, "detail", None) or {}).get("check") == "json_object"
                    ):
                        # The author could not be asked, or its reply was neither a program nor
                        # the word that keeps one. The result it was shown had passed every
                        # check and run, so it stands, as it does when no call is left to ask
                        # with. A good result is never lost to the call that reads it. That
                        # holds after a statement about the result was refused too (from
                        # 1.0.161): the refusal changed nothing about the result.
                        program = deepcopy(correction["program"])
                        exchange.ledger.append(
                            "step", "program_author", "observation", code=RESULT_REVIEW,
                            outcome="unavailable", attempt=state["calls_used"], **exchange.where,
                        )
                        log_event(
                            "[ORCHESTRATION_NATIVE] Calculation result reviewed by its author.",
                            level=logging.WARNING,
                            extra={
                                **workflow_log_context(
                                    run_id=getattr(context, "run_id", None),
                                    conversation_id=getattr(context, "conversation_id", None),
                                    step_id=step["step_id"],
                                ),
                                "stage": "tabular_program_lowering", "calls_used": state["calls_used"],
                                "review_outcome": "unavailable", "error_type": type(exc).__name__,
                                "execution_rule": _failure_rule(exc),
                            },
                        )
                        state = store.save_lowering_state(
                            step["step_id"], {
                                **state, "phase": "program_saved", "program": deepcopy(program),
                                "program_sha256": hashlib.sha256(canonical_bytes(program)).hexdigest(),
                                "completion_confirmed": True,
                                "token_usage": deepcopy(getattr(context, "prompt_token_usage", {}) or {}),
                            }, binding=checkpoint_binding, input_fingerprint=fingerprint,
                        )
                        correction = None
                    else:
                        reply_rule = _failure_rule(exc) if isinstance(exc, HarnessExecutionError) else None
                        if isinstance(exc, HarnessExecutionError) and reply_rule not in _REPLY_INCOMPLETE_RULES:
                            raise
                        if isinstance(exc, json.JSONDecodeError):
                            exc = TabularRelationalError(
                                "relational_spec_invalid", detail={"check": "json_parse"},
                            )
                        elif isinstance(exc, HarnessExecutionError):
                            incomplete = {
                                "category": "generation_incomplete",
                                "check": "complete_generation" if reply_rule == "generation_incomplete" else reply_rule,
                                "step_index": 0,
                            }
                            if reply_rule == "generation_incomplete":
                                # The reply was cut at the budget the server gave it, so the
                                # server corrects it: the next call has a larger budget. When the
                                # budget cannot grow, this finding is the last one again.
                                used = reply_tokens or getattr(invoke, "output_tokens", None)
                                next_tokens = larger_budget(used) if callable(larger_budget) else used
                                if type(next_tokens) is int and next_tokens > 0:
                                    incomplete["reply_tokens"] = next_tokens
                            new, again = given_finding(incomplete)
                            _log_program_returned(context, step, incomplete, state, new=new)
                            # A finding the author was already given still stands: this reply held
                            # no program, so it changed nothing about the last one.
                            correction = (
                                {**correction, "reply_incomplete": True}
                                if isinstance((correction or {}).get("program"), dict) else incomplete
                            )
                            failed = deepcopy(state)
                            failed.pop("program", None)
                            failed.pop("program_sha256", None)
                            failed.update({
                                "phase": "failure_saved",
                                "last_failure": incomplete,
                                "completion_confirmed": False,
                                "findings": list(seen), "finding_repeated": not new, "told": deepcopy(told),
                                **({"reply_tokens": incomplete["reply_tokens"]} if "reply_tokens" in incomplete else {}),
                                "token_usage": deepcopy(
                                    getattr(context, "prompt_token_usage", {}) or {}
                                ),
                            })
                            state = store.save_lowering_state(
                                step["step_id"], failed,
                                binding=checkpoint_binding, input_fingerprint=fingerprint,
                            )
                            if not again:
                                raise
                            continue
                        candidate = program if isinstance(locals().get("program"), dict) else None
                        given = correction
                        # The finding the last program was returned for, kept with a refused
                        # statement about it (from 1.0.95).
                        open_finding = _program_open_finding(given)
                        # A statement the server refuted goes back whether or not its author
                        # has written a program yet.
                        statement_refuted = getattr(exc, "code", None) == STATEMENT_REFUTED
                        correction = (
                            _safe_program_correction(exc)
                            if candidate is not None or statement_refuted else None
                        )
                        new = again = False
                        if correction is not None:
                            # Every other fault the same pass finds in this program goes back with
                            # it (from 0.261.514). One finding a call cost a call for each fault.
                            try:
                                also = [] if statement_refuted else _pass_findings(relational_program_findings(
                                    candidate, arguments["document_ids"], source_headers,
                                ), correction, told=told)
                            except Exception:
                                also = []
                            if also:
                                correction["also"] = also
                            new, again = given_finding(
                                correction, candidate=candidate, error=exc, before=(given or {}).get("program"),
                            )
                            _log_program_returned(
                                context, step, correction, state, given=given, new=new, calls_limit=calls_limit(),
                            )
                        failed = deepcopy(state)
                        if correction is None or candidate is None:
                            failed.pop("program", None)
                            failed.pop("program_sha256", None)
                        else:
                            correction["program"] = deepcopy(candidate)
                            if statement_refuted and open_finding is not None:
                                correction[PROGRAM_FINDING] = open_finding
                            if statement_refuted and _program_ran(given):
                                # The program ran, and a statement about its result was
                                # refused: the result is still its author's to keep.
                                correction[PROGRAM_RAN] = True
                            failed["program"] = deepcopy(candidate)
                            failed["program_sha256"] = hashlib.sha256(canonical_bytes(candidate)).hexdigest()
                        failed.update({
                            "phase": "failure_saved",
                            "last_failure": correction or _unreturned_failure(exc),
                            # A saved finding is one to correct from only with the program
                            # it is about. A refuted statement before any program has none.
                            "completion_confirmed": correction is not None and candidate is not None,
                            "findings": list(seen), "finding_repeated": correction is not None and not new,
                            "told": deepcopy(told),
                            "token_usage": deepcopy(
                                getattr(context, "prompt_token_usage", {}) or {}
                            ),
                        })
                        state = store.save_lowering_state(
                            step["step_id"], failed,
                            binding=checkpoint_binding, input_fingerprint=fingerprint,
                        )
                        if not again:
                            raise
                        continue
            state = store.save_lowering_state(
                step["step_id"], {**state, "phase": "evaluating"},
                binding=checkpoint_binding, input_fingerprint=fingerprint,
            )
            refused_steps = []
            evaluation = _EvaluationTimer(cancel_requested)
            try:
                try:
                    calculated = calculate_relational_sources(
                        program, datasets, limits=limits, cancel_requested=cancel_requested,
                        allow_unread=True, findings=refused_steps,
                        max_seconds=RELATIONAL_EVALUATION_SECONDS,
                    )
                    evaluation.log(context, step, program, state, outcome="evaluated")
                except BaseException as raised:
                    evaluation.log(
                        context, step, program, state,
                        outcome=getattr(raised, "code", None) or type(raised).__name__,
                    )
                    raise
                # A figure an earlier question published keeps its value under its name
                # (from 1.0.161). A result that changes one is a finding for its author.
                changed = established_figure_changes(program, calculated)
                if changed is not None:
                    raise changed
            except (TabularRelationalError, TabularTransformationEvaluationError) as exc:
                given = correction
                correction = _safe_program_correction(exc)
                new = again = False
                if correction is not None:
                    # Every step the data refused in this run of the program, not the first.
                    also = _pass_findings(refused_steps, correction, told=told)
                    if also:
                        correction["also"] = also
                    new, again = given_finding(
                        correction, candidate=program, error=exc, before=(given or {}).get("program"),
                    )
                    correction["program"] = deepcopy(program)
                    _log_program_returned(
                        context, step, correction, state, given=given, new=new, calls_limit=calls_limit(),
                    )
                failed = deepcopy(state)
                if correction is None:
                    failed.pop("program", None)
                    failed.pop("program_sha256", None)
                failed.update({
                    "phase": "failure_saved",
                    "last_failure": correction or _unreturned_failure(exc),
                    "completion_confirmed": correction is not None,
                    "findings": list(seen), "finding_repeated": correction is not None and not new,
                    "told": deepcopy(told),
                    "token_usage": deepcopy(
                        getattr(context, "prompt_token_usage", {}) or {}
                    ),
                })
                state = store.save_lowering_state(
                    step["step_id"], failed,
                    binding=checkpoint_binding, input_fingerprint=fingerprint,
                )
                if not again:
                    raise
                continue
            # The program ran. Its author reads what it produced before the result is kept
            # (from 0.261.514): a program can pass every check and still not answer the
            # question, and nothing after this step can tell. Each different result is read
            # once; a result the author has read, or one there is no call left to read, stands.
            review = {
                "category": RESULT_REVIEW, "check": "result_profile", "step_index": 0,
                "origin": "review", "review": _result_profile(calculated),
            }
            review_identity = _finding_identity(review)
            if review_identity not in seen and state["calls_used"] < calls_limit():
                exchange.calls = state["calls_used"]
                exchange.ceiling = calls_limit()
                exchange.finding(
                    review, identity=review_identity, kind="observation",
                    code=RESULT_REVIEW, rule="result_profile",
                )
                correction = {**review, "program": deepcopy(program)}
                state = store.save_lowering_state(
                    step["step_id"], {
                        **state, "phase": "failure_saved", "last_failure": deepcopy(correction),
                        "completion_confirmed": True, "findings": list(seen),
                        "finding_repeated": False, "told": deepcopy(told),
                        "token_usage": deepcopy(getattr(context, "prompt_token_usage", {}) or {}),
                    }, binding=checkpoint_binding, input_fingerprint=fingerprint,
                )
                log_event(
                    "[ORCHESTRATION_NATIVE] Calculation result given to its author to review.",
                    extra={
                        **workflow_log_context(
                            run_id=getattr(context, "run_id", None),
                            conversation_id=getattr(context, "conversation_id", None),
                            step_id=step["step_id"],
                        ),
                        "stage": "tabular_program_lowering", "calls_used": state["calls_used"],
                        "calls_limit": calls_limit(), "record_count": len(calculated["records"]),
                        "output_field_count": len(review["review"]["output_fields"]),
                        "output_field_without_a_value_count": sum(
                            1 for field in review["review"]["output_fields"]
                            if field["records_without_a_value"] == len(calculated["records"]) > 0
                        ),
                    },
                )
                continue
            break
    service.access.authorize_input_sources(snapshots, require_snapshot=True)
    calculated["coverage"]["source_snapshots"] = deepcopy(context_value["source_snapshots"])
    calculated["coverage"]["preparation_profile_sha256"] = context_value["profile_sha256"]
    coverage = Coverage(len(snapshots), len(snapshots), "sources")
    checks = (
        "complete_authorized_tables", "complete_preparation_context",
        "complete_generation_confirmed", "validated_relational_operations",
        "precise_decimal_values", "declared_match_cardinality", "exact_row_lineage",
    )
    count = len(calculated["records"])
    empty = _state_columns_without_a_value(calculated)
    _refuse_outside_data_range(_calculation_observation(calculated["coverage"]), count)
    complete = Completeness("complete", count, count, coverage, "valid", checks, ())
    outputs = [
        NamedOutput(
            "records", "records-v1", calculated["records"], complete,
            tuple(RecordColumn.from_dict(column) for column in calculated["columns"]),
        ),
        NamedOutput("lineage", "records-v1", calculated["lineage"], complete, (
            RecordColumn("result_row", "integer"), RecordColumn("sources", "array"),
        )),
        NamedOutput(
            "coverage", "structured-v1", calculated["coverage"],
            Completeness("complete", 1, 1, coverage, "valid", checks, ()),
        ),
    ]
    token = _guard(context, service, producer)
    task = service.persist_task_result(
        producer=producer, role="reason", status="complete", outputs=outputs, sources=snapshots,
        origin="grounded", source_policy=binding.source_policy, guard_token=token,
        input_fingerprint=fingerprint,
    )
    store.save_lowering_state(
        step["step_id"], {**state, "phase": "retained", "completion_confirmed": True},
        binding=checkpoint_binding, input_fingerprint=fingerprint,
    )
    return _with_calculation_observation(
        _step_result(
            status="completed",
            summary=_with_columns_without_a_value(
                f"Calculated and retained {count:,} prepared records.", empty, calculated,
            ),
            task_result=task,
        ),
        calculated["coverage"], step, context, statement=state.get("statement_at_review"),
    )


def _execute_preparation(
    step, context, service, producer, manifest, snapshots, binding, settings, cancel_requested,
):
    """Commit complete, exact analytical context before any model authors a program."""
    from functions_orchestration_merge import build_tabular_merge_sources, tabular_calculation_limits
    from functions_tabular_merge import (
        TABULAR_CALCULATION_CONTEXT_MAX_BYTES, TabularMergeError, prepare_tabular_source_context,
        prepared_table_parts, withdraw_text_column_listings,
    )

    arguments = validate_native_orchestration_arguments(step["arguments"])
    request = arguments["preparation_request"]
    limits = tabular_calculation_limits(settings)
    fingerprint = _input_fingerprint(step, context, binding)
    sources = build_tabular_merge_sources(
        manifest, producer.user_id, byte_reader=getattr(context, "merge_source_reader", None),
    )
    datasets = []
    with orchestration_file_policy(allow_generated_files=False):
        for source, requested in zip(sources, request["datasets"]):
            _check_cancel(cancel_requested)
            try:
                datasets.append(prepare_tabular_source_context(
                    source, requested, limits=limits, cancel_requested=cancel_requested,
                ))
            except TabularMergeError as exc:
                details = exc.details if isinstance(getattr(exc, "details", None), dict) else {}
                if exc.code != "calculation_context_too_large" or "bound" not in details:
                    # Which dataset of the request was refused (from 1.0.189), for the observation.
                    exc.details.setdefault("document_id", requested.get("document_id"))
                    exc.details.setdefault("dataset", requested.get("alias"))
                    raise
                # One table's own preparation passed its bound (from 1.0.208).
                raise CalculationBoundError(calculation_bound_observation(
                    details["bound"], details["limit"], details["measure"], tables=len(request["datasets"]),
                    by_table=[{
                        "dataset": requested.get("alias"), "bytes": details["measure"],
                        **{name: details[name] for name in (
                            "rows", "rows_read", "context_columns", "context_column_bytes",
                            "column_values_bytes", "key_profile_bytes",
                        ) if name in details},
                    }],
                )) from exc
    service.access.authorize_input_sources(snapshots, require_snapshot=True)
    request_digest = _approved_preparation_request_digest(
        context, request, question=arguments["question"],
    )
    source_snapshots = [
        {**deepcopy(snapshot), "content_sha256": dataset["content_sha256"]}
        for snapshot, dataset in zip(snapshots, datasets)
    ]
    context_value = {
        "version": "tabular-calculation-context-v1",
        "analytical_request_sha256": request_digest,
        "source_snapshots": deepcopy(source_snapshots),
        "datasets": datasets,
        "complete": True, "limitations": [],
    }
    # The text columns' listed values give way to the preparation's size limit, last first and
    # each saying so, before that limit refuses the preparation (from 1.0.88). The digest is a
    # fixed length, so it is counted before it is known.
    withdraw_text_column_listings(
        datasets, len(canonical_bytes({**context_value, "profile_sha256": "0" * 64})),
        TABULAR_CALCULATION_CONTEXT_MAX_BYTES, lambda value: len(canonical_bytes(value)),
    )
    context_value["profile_sha256"] = hashlib.sha256(
        canonical_bytes({
            "datasets": datasets, "source_snapshots": source_snapshots,
            "analytical_request_sha256": request_digest,
        })
    ).hexdigest()
    measured = len(canonical_bytes(context_value))
    if measured > TABULAR_CALCULATION_CONTEXT_MAX_BYTES:
        # The tables together passed the preparation's bound once every value list that may
        # give way had given way (from 1.0.208: with its measure and each table's parts).
        def size(value):
            return len(canonical_bytes(value))

        raise CalculationBoundError(calculation_bound_observation(
            "preparation_bytes", TABULAR_CALCULATION_CONTEXT_MAX_BYTES, measured, tables=len(datasets),
            by_table=[
                {"dataset": item["alias"], "bytes": size(item), **prepared_table_parts(item, size)}
                for item in datasets
            ],
        ))
    coverage = {
        "version": "structured-v1",
        "source_snapshots": deepcopy(source_snapshots),
        "analytical_request_sha256": request_digest,
        "profile_sha256": context_value["profile_sha256"],
        "datasets": [
            {
                "alias": item["alias"], "document_id": item["document_id"],
                "headers": deepcopy(item["headers"]), "row_count": item["physical_row_count"],
                "selection": deepcopy(item["selection"]),
                "complete": True,
            }
            for item in datasets
        ],
        "input_rows": sum(item["physical_row_count"] for item in datasets),
        "complete": True,
    }
    result_coverage = Coverage(len(snapshots), len(snapshots), "sources")
    complete = Completeness(
        "complete", 1, 1, result_coverage, "valid",
        ("complete_authorized_tables", "complete_context_columns", "complete_key_profiles"),
        (),
    )
    outputs = [
        NamedOutput("context", "structured-v1", context_value, complete),
        NamedOutput("coverage", "structured-v1", coverage, complete),
    ]
    token = _guard(context, service, producer)
    options = {"input_fingerprint": fingerprint} if fingerprint is not None else {}
    task = service.persist_task_result(
        producer=producer, role="reason", status="complete", outputs=outputs, sources=snapshots,
        origin="grounded", source_policy=binding.source_policy, guard_token=token, **options,
    )
    return _step_result(
        status="completed",
        summary=(
            f"Prepared complete calculation context from {len(snapshots)} files "
            f"and {coverage['input_rows']:,} rows."
        ),
        task_result=task,
    )


def execute_native_orchestration_step(
    step, context, *, settings, user_id, emit=None, cancel_requested=None, binding=None,
):
    """Execute only through an explicitly server-bound native request factory."""
    del emit
    stage = "admission"
    try:
        _check_cancel(cancel_requested)
        service, producer = _runtime(step, context, user_id, binding)
        relational = binding.native_operation == "relate"
        multiple = binding.native_operation in ("prepare", "relate")
        manifest, snapshots = _sources(
            step, context, service, require_current=True, require_replay=True, multiple=multiple,
        )
        input_fingerprint = _input_fingerprint(step, context, binding)
        _guard(context, service, producer)
        if relational:
            stage = "execution"
            if step.get("arguments", {}).get("calculation_mode") == "prepared-v1":
                return _execute_prepared_relational(
                    step, context, service, producer, manifest, snapshots,
                    binding, settings, cancel_requested,
                )
            return _execute_relational(
                step, context, service, producer, manifest, snapshots, binding, settings, cancel_requested,
            )
        if binding.native_operation == "prepare":
            stage = "execution"
            return _execute_preparation(
                step, context, service, producer, manifest, snapshots, binding, settings, cancel_requested,
            )
        with orchestration_file_policy(allow_generated_files=False):
            if binding.model_resolver is None:
                model = {
                    "gpt_model": getattr(context, "gpt_model", None),
                    "model_context": getattr(context, "model_context", None),
                }
            else:
                model = binding.model_resolver(step, context, settings=settings, user_id=user_id)
            if (
                type(model) is not dict or not set(model).issubset({"gpt_model", "model_context"})
                or type(model.get("gpt_model")) is not str or not model["gpt_model"].strip()
                or (model.get("model_context") is not None and type(model["model_context"]) is not dict)
            ):
                raise NativeOrchestrationBridgeError("native_model_unavailable")
            _check_cancel(cancel_requested)
            request = binding.request_builder(
                step, context, settings=settings, user_id=user_id, source_manifest=manifest,
                native_operation=binding.native_operation, task_type=binding.task_type,
                cancel_requested=cancel_requested,
            )
            if (
                type(request) is not NativeOrchestrationRequest or type(request.plan) is not dict
                or type(request.user_question) is not str or not request.user_question.strip()
            ):
                raise NativeOrchestrationBridgeError("native_request_invalid")
            # These services require bootstrap-owned native clients only when invoked.
            from functions_native_tabular_compute import (
                NativeTabularComputeError,
                _compute_request,
            )
            from functions_native_tabular_compute_callback import build_native_tabular_compute_callback
            from functions_tabular_orchestration import execute_tabular_plan

            try:
                normalized = _compute_request(request.plan, request.user_question)
            except NativeTabularComputeError as exc:
                raise NativeOrchestrationBridgeError("native_request_invalid") from exc
            if normalized["operation"] != binding.native_operation or normalized["task_type"] != binding.task_type:
                raise NativeOrchestrationBridgeError("native_outputs_invalid")
            _check_cancel(cancel_requested)
            callback = build_native_tabular_compute_callback(
                user_id=producer.user_id, conversation_id=producer.conversation_id,
                producer=producer.to_dict(), source_manifest=manifest,
                gpt_model=model["gpt_model"], model_context=model.get("model_context"),
                settings=settings, cancel_requested=cancel_requested,
            )
            stage = "execution"
            result = execute_tabular_plan(
                request.plan, execution_policy="data_only", durable_execution_callback=callback,
                user_question=request.user_question,
            )
            stage = "retention"
            return _finish(
                result.get("native_compute_result"), context, service, producer,
                snapshots, binding, cancel_requested, input_fingerprint,
                zero_rows=_zero_rows_observer(step, context, manifest, settings, producer, binding, cancel_requested),
            )
    except Exception as exc:
        return _failure(step, exc, stage, context)


def resume_native_orchestration_step(
    step, context, pending_result, *, settings, user_id, emit=None, cancel_requested=None, binding=None,
):
    """Read one original handle once; never plan, select a model, or submit work."""
    del emit
    stage = "resume"
    try:
        _check_cancel(cancel_requested)
        service, producer = _runtime(step, context, user_id, binding)
        manifest, snapshots = _sources(step, context, service, require_current=binding.source_policy == "current")
        pending = pending_result.get("task_result") if type(pending_result) is dict else None
        if (
            type(pending) is not TaskResult or pending.producer != producer
            or pending.role != "reason" or pending.status != "pending" or pending.outputs
            or pending_result.get("status") != "waiting"
        ):
            raise NativeOrchestrationBridgeError("native_wait_invalid")
        handle = _validate_wait(pending_result.get("wait"), producer)
        input_fingerprint = _input_fingerprint(step, context, binding)
        from functions_native_analysis_results import open_native_tabular_result

        native = open_native_tabular_result(
            user_id=producer.user_id, conversation_id=producer.conversation_id,
            handle=handle, producer=producer.to_dict(), require_current_sources=binding.source_policy == "current",
        )
        _check_cancel(cancel_requested)
        if type(native) is not dict:
            raise NativeOrchestrationBridgeError("native_result_invalid")
        retained = (getattr(context, "task_results", None) or {}).get(producer.step_id)
        if retained is not None and type(retained) is not TaskResult:
            raise NativeOrchestrationBridgeError("native_wait_invalid")
        if native.get("status") == "completed" and input_fingerprint is not None:
            recovered = service.recover_task_result(producer=producer, input_fingerprint=input_fingerprint)
            _check_cancel(cancel_requested)
            if retained is not None and retained.status == "complete" and recovered != retained:
                raise NativeOrchestrationBridgeError("native_wait_invalid")
            if recovered is not None:
                retained = recovered
        if retained is not None and retained.status == "complete":
            expected = {spec.name: spec.kind for spec in binding.output_specs}
            if (
                type(retained) is not TaskResult or retained.producer != producer or retained.role != "reason"
                or native.get("status") != "completed"
                or {item.output_name: item.kind for item in retained.outputs} != expected
            ):
                raise NativeOrchestrationBridgeError("native_wait_invalid")
            for reference in retained.outputs:
                _check_cancel(cancel_requested)
                service.open_result(reference, require_current_sources=binding.source_policy == "current").recheck()
            _check_cancel(cancel_requested)
            return _step_result(status="completed", summary=_retained_summary(retained), task_result=retained)
        if retained is not None and retained.status not in {"pending", "complete"}:
            raise NativeOrchestrationBridgeError("native_wait_invalid")
        stage = "retention"
        with orchestration_file_policy(allow_generated_files=False):
            return _finish(
                native, context, service, producer, snapshots, binding, cancel_requested, input_fingerprint,
                zero_rows=_zero_rows_observer(
                    step, context, manifest, settings, producer, binding, cancel_requested,
                ),
            )
    except Exception as exc:
        return _failure(step, exc, stage, context)
