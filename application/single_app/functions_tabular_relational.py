# functions_tabular_relational.py
"""Bounded, deterministic relationships over complete tabular sources.

Expressions use the existing precise transformation grammar, never executable
Python or SQL. Source authorization and result persistence belong to the caller.
"""

from collections import defaultdict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, DecimalException, InvalidOperation, ROUND_HALF_UP, localcontext
import hashlib
import json
import math
import re
import time

from jsonschema import Draft202012Validator

from functions_schema_diagnostics import innermost_schema_error, schema_error_location
from functions_tabular_date_formats import (
    DATE_FORMAT_ELEMENTS,
    DATE_FORMAT_GRAMMAR,
    DATE_FORMAT_MAX_LENGTH,
    DATE_FORMAT_SEPARATORS,
    DateFormatError,
    compile_date_format,
    date_formats_reading_every_cell,
    iso_date_text,
    read_date_with_format,
)
from functions_tabular_transformations import (
    TabularTransformationEvaluationError,
    TabularTransformationSpecError,
    aggregate_precise_tabular_values,
    evaluate_tabular_transformation_row,
    get_tabular_transformation_model_fields,
    get_tabular_transformation_source_references,
    normalize_tabular_transformation_spec,
    read_tabular_comparison_value,
    TABULAR_AGGREGATE_VALUE_TYPES,
    TABULAR_VALUE_KINDS,
    tabular_column_reading,
    tabular_comparison_value_text,
    tabular_text_reads_only_with_a_point,
    tabular_value_kind,
    tabular_value_reads_as,
    is_no_value,
    read_formatted_number,
    tabular_number_readings,
)


RELATIONAL_VERSION = "tabular-relate-v1"
RELATIONAL_VERSION_V2 = "tabular-relate-v2"
# One program over eight to ten tables reaches 32 steps: in one test run four programs were
# exactly that long and five were returned for being longer (from 1.0.2).
MAX_RELATIONAL_STEPS = 64
MAX_RELATIONAL_SOURCES = 100
# What the planner is told about columns and expressions. Both mirror the runtime below and are
# pinned to it by functional tests, so they must change with it.
RELATIONAL_COLUMN_RULES = (
    "Every dataset column is named alias.header. A join outputs the left columns then the right "
    "columns (how=anti outputs only the left) and its two inputs must share no column name; on[].left "
    "and effective.value name left columns, on[].right and effective.start/end name right columns. "
    "filter keeps its input columns. derive keeps its input columns and adds stepid.field for every "
    "transform field. project replaces all columns with stepid.field. aggregate outputs only "
    "stepid.name for each by/measures name. A step may use only the columns its input has, and output "
    "may use only the result step's columns, so a column dropped by project or aggregate cannot be "
    "used later. allocate preserves both inputs and adds stepid.allocated_amount and "
    "stepid.allocation_status; cumulative_sum preserves its input and adds stepid.cumulative_value "
    "and stepid.cumulative_status. allocation_status holds complete, or one of unknown_no_detail, "
    "unknown_missing_amount, unknown_weight, unknown_nonpositive_denominator, and allocated_amount "
    "is then no value. cumulative_status holds complete, excluded, unknown_partition, unknown_order "
    "or unknown_amount. Shared-ancestor branches may rejoin only after their output column namespaces are "
    "provably disjoint, usually through project or aggregate. Aggregated sum/min/max values are "
    "decimal strings. A min or max measure with value_type date reads its column as dates and its "
    "value is the ISO 8601 day. With value_type datetime it orders whole instants and its value "
    "is the cell that holds the earliest or latest one, as the table writes it, so it equals "
    "that row's cell; a measure without value_type reads numbers. A split step outputs its input "
    "columns and stepid.name: one row for each value of the cell at column, cut at delimiter "
    "and trimmed, so a cell that lists several values can be joined, filtered and counted value "
    "by value. A row whose cell is empty is kept once with no value. A stack step appends the "
    "rows of its inputs in their order. Each input column is named by the text after its first "
    "dot; every input must hold the same names, each once, and no two inputs may read one of "
    "them as different ones of number, date and boolean. It outputs stepid.<that name> for each, "
    "in the first input's order, then stepid.name, which holds the input (dataset alias or step "
    "id) each row came from. Inputs whose columns differ are a finding that names them."
)
RELATIONAL_EXPRESSION_GRAMMAR = (
    "Expressions (filter predicate, transform and output fields) are deterministic "
    "tabular-transform-v2: a literal, {\"source\":\"alias.header\"} for a column of the step input, "
    "{\"field\":\"name\"} for an earlier field of the same transform, {\"value\":literal}, or an object "
    "with exactly these keys: copy{op,source}; round{op,value,scale 0-12,mode half_up|half_even}; "
    "case{op,branches:[{when,then}],else}; coalesce{op,values}; all|any{op,values}; not|is_null{op,value}; "
    "in{op,value,values,case_sensitive?}; eq|ne|lt|lte|gt|gte{op,left,right,value_type?,case_sensitive?}; "
    "add|subtract|multiply|divide{op,values} or {op,left,right}; "
    "date_diff{op,start,end,unit days|seconds}; date_add{op,value,amount,unit days|seconds}. "
    "Operands nest with the same grammar. "
    "An empty cell is no value, in every program alike. Arithmetic, round, date_diff and date_add on "
    "no value give no value; a comparison with value_type number, integer, date or datetime against "
    "no value is false; sum, min and max leave it out, and over cells that are all empty give no "
    "value. coalesce supplies a value where the question wants one. The coverage counts, for each "
    "field and measure, the rows where this happened (empty_values). A left row whose "
    "effective.value is empty matches no interval. A date is a date cell or ISO 8601 text that "
    "begins YYYY-MM-DD, in an expression, a join's effective dates and cumulative_sum order_by "
    "alike. Arithmetic on a boolean fails. "
    "A numeric operand is a number or text that writes one: a currency symbol, commas between groups "
    "of three digits, a minus sign or parentheses for a negative, and a trailing percent sign (divided "
    "by 100) are read. Comparing text that writes a number with a number needs value_type number. "
    "The decimal mark of a column is read from the whole column: a column in which some cell can "
    "only be read with a decimal comma and none only with a point is read with a comma, without "
    "being declared (column_values[].decimal_mark in the preparation says so). Any other column is "
    "read with a point unless the dataset declares it in comma_decimal_columns. "
    "A division whose exact quotient does not terminate must be the direct value of a round expression. "
    "A numeric output must be exactly representable as a JSON number; otherwise round it or declare "
    "type string. "
    "A date is ISO 8601 text: YYYY-MM-DD, or a date and time. Arithmetic does not read a date. "
    "date_diff is the number end minus start: unit days counts calendar days and leaves the time "
    "of day out, unit seconds reads the date and time. date_add is the date moved by a whole "
    "amount of the unit. Comparing with value_type date orders calendar days; value_type datetime "
    "orders the date and time. A date value without a time is read as its midnight. A field of "
    "type date holds the calendar day only; a date and time is held in a field of type string. "
    "A dataset declares the format of a column that writes dates another way in date_formats "
    "(column_values[].date_formats in the preparation lists the formats that read every cell); "
    "every cell of that column is then read under its format wherever a date is read, and a "
    "cell the format does not read is a finding. "
    "A reading the program declares for a column (comma_decimal_columns, a measure's value_type "
    "or its default number, a comparison's value_type) that does not read every filled cell of "
    "a column read as something else (column_values[].reads_as) is a finding; a column that "
    "reads correctly either way is the program's to declare."
)
RELATIONAL_EXPRESSION_POINTER = "A deterministic expression; its grammar is in the relational_spec description."
_NAME = {"type": "string", "pattern": r"^[A-Za-z][A-Za-z0-9_]{0,47}$"}
_COLUMN = {"type": "string", "minLength": 1, "maxLength": 128}
_TRANSFORM = {
    "type": "object", "required": ["version", "fields"], "additionalProperties": False,
    "properties": {
        "version": {"const": "tabular-transform-v2"},
        "fields": {"type": "array", "minItems": 1, "maxItems": 50, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["name", "type", "expression"],
            "properties": {
                "name": _COLUMN, "type": {"enum": ["string", "number", "integer", "date", "boolean", "object", "array"]},
                "mode": {"const": "deterministic"}, "nullable": {"type": "boolean"},
                "expression": {"description": RELATIONAL_EXPRESSION_POINTER},
            },
        }},
    },
}


def _object(properties, required):
    return {
        "type": "object", "additionalProperties": False,
        "properties": properties, "required": required,
    }


def relational_spec_schema():
    """The versioned, model-visible executable contract."""
    selector = _object({
        "alias": _NAME, "document_id": {"type": "string", "minLength": 1, "maxLength": 256},
        "sheet": {"type": "string", "minLength": 1, "maxLength": 128},
        "header_row": {"type": "integer", "minimum": 1, "maximum": 1000},
        "cell_range": {"type": "string", "pattern": r"^[A-Z]{1,3}[1-9][0-9]{0,6}:[A-Z]{1,3}[1-9][0-9]{0,6}$"},
        "table_id": {"type": "string", "minLength": 1, "maxLength": 128},
        "columns": {
            "type": "array", "minItems": 1, "maxItems": 256, "uniqueItems": True, "items": _COLUMN,
            "description": (
                "Optional assertion of the complete ordered native header, including unused columns. "
                "This is not a projection or a list of columns needed by the calculation. "
                "Omit it when the complete header is not known; use a project step to select fields."
            ),
        },
        "comma_decimal_columns": {
            "type": "array", "minItems": 1, "maxItems": 256, "uniqueItems": True, "items": _COLUMN,
            "description": (
                "Native headers of this dataset whose text cells write numbers with a decimal comma "
                "(1.250,00). Each such cell is read under that convention before any step; every "
                "other column is read with a decimal point. Declare a column only when its cells "
                "are written that way."
            ),
        },
        "date_formats": {
            "type": "array", "minItems": 1, "maxItems": 256,
            "items": _object({
                "column": _COLUMN,
                "format": {"type": "string", "minLength": 1, "maxLength": DATE_FORMAT_MAX_LENGTH},
            }, ["column", "format"]),
            "description": (
                "Native headers of this dataset whose cells write dates other than as ISO 8601, "
                f"each with its format, built from {DATE_FORMAT_GRAMMAR} (03/15/2026 is "
                "MM/DD/YYYY, 15 Mar 2026 2:30 PM is D MMM YYYY h:mm A). Each filled cell of such "
                "a column is read under its format before any step; a cell the format does not "
                "read is a finding. Declare a format only for a column whose cells are written "
                "that way."
            ),
        },
    }, ["alias", "document_id"])
    join = _object({
        "id": _NAME, "op": {"const": "join"}, "left": _NAME, "right": _NAME,
        "how": {"enum": ["left", "inner", "anti", "full"]},
        "cardinality": {"enum": ["one_to_one", "many_to_one", "one_to_many", "many_to_many"]},
        "on": {
            "type": "array", "minItems": 1, "maxItems": 8,
            "items": _object({"left": _COLUMN, "right": _COLUMN}, ["left", "right"]),
        },
        "normalization": {"enum": ["exact", "trim_casefold"]},
        "unmatched": {"enum": ["allow", "error"]},
        "effective": _object({
            "value": _COLUMN, "start": _COLUMN, "end": _COLUMN, "end_inclusive": {"type": "boolean"},
        }, ["value", "start", "end", "end_inclusive"]),
    }, ["id", "op", "left", "right", "how", "cardinality", "on"])
    filtering = _object({
        "id": _NAME, "op": {"const": "filter"}, "input": _NAME,
        "predicate": {"description": RELATIONAL_EXPRESSION_POINTER},
    }, ["id", "op", "input", "predicate"])
    deriving = _object({
        "id": _NAME, "op": {"const": "derive"}, "input": _NAME, "transform": _TRANSFORM,
    }, ["id", "op", "input", "transform"])
    projecting = _object({
        "id": _NAME, "op": {"const": "project"}, "input": _NAME, "transform": _TRANSFORM,
    }, ["id", "op", "input", "transform"])
    aggregate = _object({
        "id": _NAME, "op": {"const": "aggregate"}, "input": _NAME,
        "by": {
            "type": "array", "maxItems": 8,
            "items": _object({"name": _NAME, "column": _COLUMN}, ["name", "column"]),
        },
        "measures": {
            "type": "array", "minItems": 1, "maxItems": 32,
            "items": _object({
                "name": _NAME, "operation": {"enum": ["count", "sum", "min", "max", "distinct_count"]},
                "column": _COLUMN,
                "value_type": {
                    "enum": list(TABULAR_AGGREGATE_VALUE_TYPES),
                    "description": (
                        "What a min or max measure reads its column as: number when omitted, "
                        "date for calendar days, datetime for a date and time."
                    ),
                },
            }, ["name", "operation"]),
        },
    }, ["id", "op", "input", "by", "measures"])
    allocate = _object({
        "id": _NAME, "op": {"const": "allocate"}, "left": _NAME, "right": _NAME,
        "on": {
            "type": "array", "minItems": 1, "maxItems": 8,
            "items": _object({"left": _COLUMN, "right": _COLUMN}, ["left", "right"]),
        },
        "event_key": _COLUMN, "detail_key": _COLUMN, "amount": _COLUMN, "weight": _COLUMN,
        "detail_order": {"type": "array", "minItems": 1, "maxItems": 8, "uniqueItems": True, "items": _COLUMN},
        "weight_mode": {"const": "absolute"}, "scale": {"type": "integer", "minimum": 0, "maximum": 12},
        "rounding": {"const": "half_up"},
    }, [
        "id", "op", "left", "right", "on", "event_key", "detail_key", "amount", "weight",
        "detail_order", "weight_mode", "scale", "rounding",
    ])
    cumulative = _object({
        "id": _NAME, "op": {"const": "cumulative_sum"}, "input": _NAME,
        "partition_by": {"type": "array", "maxItems": 8, "uniqueItems": True, "items": _COLUMN},
        "order_by": _COLUMN, "value": _COLUMN,
        "include_when": {"description": RELATIONAL_EXPRESSION_POINTER},
        "frame": {"const": "unbounded_preceding_through_date_peers"},
    }, ["id", "op", "input", "partition_by", "order_by", "value", "include_when", "frame"])
    splitting = _object({
        "id": _NAME, "op": {"const": "split"}, "input": _NAME, "column": _COLUMN,
        "delimiter": {"type": "string", "minLength": 1, "maxLength": MAX_SPLIT_DELIMITER_CHARS},
        "name": _NAME,
    }, ["id", "op", "input", "column", "delimiter", "name"])
    stacking = _object({
        "id": _NAME, "op": {"const": "stack"},
        "inputs": {
            "type": "array", "minItems": 2, "maxItems": MAX_RELATIONAL_SOURCES, "uniqueItems": True,
            "items": _NAME,
        },
        "name": _NAME,
    }, ["id", "op", "inputs", "name"])
    schema = _object({
        "version": {"enum": [RELATIONAL_VERSION, RELATIONAL_VERSION_V2]},
        "datasets": {"type": "array", "minItems": 1, "maxItems": MAX_RELATIONAL_SOURCES, "items": selector},
        "steps": {
            "type": "array", "minItems": 1, "maxItems": MAX_RELATIONAL_STEPS,
            "items": {"oneOf": [
                join, filtering, deriving, projecting, aggregate, allocate, cumulative, splitting, stacking,
            ]},
        },
        "result": _NAME, "output": _TRANSFORM,
    }, ["version", "datasets", "steps", "result", "output"])
    schema["description"] = f"{RELATIONAL_COLUMN_RULES} {RELATIONAL_EXPRESSION_GRAMMAR}"
    return schema


def relational_operation_names():
    """The operations a program step may name, read from the schema itself."""
    return tuple(sorted(
        item["properties"]["op"]["const"]
        for item in relational_spec_schema()["properties"]["steps"]["items"]["oneOf"]
    ))


# What an operation's contract keeps of the schema: what each parameter is, the values it
# takes and its bounds. Text patterns and lengths are left out.
_CONTRACT_KEYWORDS = ("type", "const", "enum", "minItems", "maxItems", "minimum", "maximum", "description")


def _parameter_contract(schema):
    kept = {key: deepcopy(schema[key]) for key in _CONTRACT_KEYWORDS if key in schema}
    if isinstance(schema.get("items"), dict):
        kept["items"] = _parameter_contract(schema["items"])
    if isinstance(schema.get("properties"), dict):
        kept["properties"] = {name: _parameter_contract(value) for name, value in schema["properties"].items()}
        kept["required"] = list(schema.get("required") or ())
    return kept


def relational_operation_contracts():
    """Every operation a program step may name, with its parameters, read from the schema itself.

    From 1.0.46. For each operation: the parameters a step of it takes, which of them are
    required, and the values each closed one takes (``join`` ``how`` is left, inner, anti or
    full). In one test run 18 of 20 calculations that ended unwritten did so on the author's
    statement that the grammar had no operation for what it needed, such as stacking rows or
    a full outer join, and both were in it. An author who states that is given these once.
    """
    contracts = []
    for item in relational_spec_schema()["properties"]["steps"]["items"]["oneOf"]:
        contracts.append({
            "operation": item["properties"]["op"]["const"],
            "parameters": {
                name: _parameter_contract(value)
                for name, value in item["properties"].items() if name not in ("id", "op")
            },
            "required": [name for name in item["required"] if name not in ("id", "op")],
        })
    return sorted(contracts, key=lambda contract: contract["operation"])


def relational_program_limits():
    """The schema's limits on a program's own size, by the property each one bounds."""
    properties = relational_spec_schema()["properties"]
    return {name: properties[name]["maxItems"] for name in ("steps", "datasets")}


_DETAIL_TOKEN = re.compile(r"[a-z][a-z0-9_]{0,79}")
# Detail is limited to code-owned names: a check, a role, a category, an operation and positions.
_DETAIL_KEYS = frozenset({
    "check", "role", "category", "step_index", "step_op", "transform_code", "missing_count",
    "field_index", "expression_index", "value_index", "measure_index",
    "left_category", "right_category", "expected_type",
    "schema_keyword", "schema_problem_count", "schema_path",
    "value_kind", "unreadable_value_count", "value_count",
})
NATIVE_DIAGNOSTIC_KEYS = {
    "check": "native_check", "role": "native_role", "category": "native_category",
    "step_index": "native_step_index", "step_op": "native_step_op",
    "transform_code": "native_transform_code", "missing_count": "native_missing_count",
    "field_index": "native_field_index", "expression_index": "native_expression_index",
    "value_index": "native_value_index", "measure_index": "native_measure_index",
    "left_category": "native_left_category", "right_category": "native_right_category",
    "expected_type": "expected_type",
    "schema_keyword": "native_schema_keyword", "schema_problem_count": "native_schema_problem_count",
    "schema_path": "native_schema_path",
    "value_kind": "native_value_kind", "unreadable_value_count": "native_unreadable_value_count",
    "value_count": "native_value_count",
}


MODEL_FEEDBACK_MAX_NAMES = 200
MODEL_FEEDBACK_MAX_SCHEMA_PROBLEMS = 8


def safe_native_detail(detail):
    """Keep only closed tokens and counts, so a source value or model-supplied name never rides along."""
    safe = {}
    for key, value in (detail or {}).items():
        if key not in _DETAIL_KEYS or isinstance(value, bool):
            continue
        if isinstance(value, int) and 0 <= value <= 1_000_000:
            safe[key] = value
        elif isinstance(value, str) and _DETAIL_TOKEN.fullmatch(value):
            safe[key] = value
    return safe


class TabularRelationalError(ValueError):
    """A stable failure code and content-free location, without source values or storage locations.

    ``feedback`` is for the model that authored the rejected program only. It may name columns
    that model was already given, so it must never be logged or shown outside that correction.
    """

    def __init__(self, code, *, detail=None, feedback=None):
        self.code = code
        self.detail = safe_native_detail(detail)
        self.feedback = deepcopy(feedback) if isinstance(feedback, dict) and feedback else None
        super().__init__("The complete cross-file calculation could not be completed.")


def native_error_diagnostics(error):
    """Loggable keys for a failure's detail, or nothing when it has none."""
    detail = getattr(error, "detail", None)
    safe = safe_native_detail(detail) if isinstance(detail, dict) else {}
    return {NATIVE_DIAGNOSTIC_KEYS[key]: value for key, value in safe.items()}


@contextmanager
def _locating(check, operation, position=None):
    """Merge a step location into a transformation or relational failure."""
    try:
        yield
    except (
        TabularTransformationSpecError,
        TabularTransformationEvaluationError,
        TabularRelationalError,
    ) as exc:
        detail = {"check": check, "step_op": operation, "step_index": position}
        detail.update(getattr(exc, "detail", {}) if isinstance(getattr(exc, "detail", None), dict) else {})
        exc.detail = safe_native_detail(detail)
        raise


def _require(condition, code="relational_spec_invalid", **detail):
    if not condition:
        raise TabularRelationalError(code, detail=detail)


def _precise_spec(value, columns=None, **detail):
    """Normalize a deterministic spec. With ``detail`` (planning time) a grammar failure names its rule."""
    try:
        normalized = normalize_tabular_transformation_spec(value, source_schema=columns)
    except TabularTransformationSpecError as exc:
        if not detail:
            raise
        # The rule in words and the part of the expression that broke it (from 0.261.553).
        # The finding held the rule's code and the step, and half of the findings that came
        # back with nothing to act on in one test run were this one.
        raise TabularRelationalError(
            "relational_spec_invalid", detail={**detail, "transform_code": exc.code},
            feedback={
                "rule_broken": str(exc),
                **({"part": detail["check"]} if isinstance(detail.get("check"), str) else {}),
                **(exc.where if isinstance(exc.where, dict) else {}),
            },
        ) from exc
    _require(
        normalized.get("version") == "tabular-transform-v2"
        and not get_tabular_transformation_model_fields(normalized),
        "relational_expression_invalid", **detail,
    )
    return normalized


V2_OPERATIONS = ("allocate", "cumulative_sum", "split", "stack")
# A cell that holds several values is cut at this text. Longer than a few characters is not a
# separator between values.
MAX_SPLIT_DELIMITER_CHARS = 8


def relational_step_inputs(step):
    """The datasets and steps one step reads, in the order it names them."""
    if step["op"] in ("join", "allocate"):
        return [step["left"], step["right"]]
    if step["op"] == "stack":
        return list(step["inputs"])
    return [step["input"]]


def with_operation_version(value):
    """Return the program with the format version its operations determine.

    The version is not a choice: a program that uses an operation of ``V2_OPERATIONS`` is the
    second format and any other program is the first. Where a program may use either set, the
    server states the version instead of asking its author to restate what the operations
    already say. A value that is not a program with a list of step objects is returned
    unchanged, for the normalizer to reject.

    Returns ``(program, authored_version)``.
    """
    if not isinstance(value, dict) or not isinstance(value.get("steps"), list) or not all(
        isinstance(step, dict) for step in value["steps"]
    ):
        return value, None
    authored = value.get("version")
    derived = RELATIONAL_VERSION_V2 if any(
        step.get("op") in V2_OPERATIONS for step in value["steps"]
    ) else RELATIONAL_VERSION
    return {**value, "version": derived}, authored


def _undefined_properties(error):
    """The properties an object holds that its schema does not define, by name.

    The shared location gives their count, because it is also logged. These names are the
    program author's own and go back only to that author (from 0.261.553): told "one extra
    property" twice, an author that had wrapped its whole program in one returned the same
    reply, and the step ended with 18 of its 24 calls unused.
    """
    try:
        inner, _, _, _ = innermost_schema_error(error)
        if inner.validator != "additionalProperties" or not isinstance(inner.instance, dict):
            return {}
        defined = set(inner.schema.get("properties") or {})
        extra = sorted(str(name)[:128] for name in inner.instance if name not in defined)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return {}
    return {"properties_the_schema_does_not_define": extra[:MODEL_FEEDBACK_MAX_NAMES]} if extra else {}


def _schema_failure(value):
    """The failure for a program that departs from its schema, or None when it conforms.

    Every departure is located by the schema's own names: its keyword, its property path, the
    operation a step names and what the schema allows there. The first is the failure's detail;
    up to ``MODEL_FEEDBACK_MAX_SCHEMA_PROBLEMS`` go back to the program's author.
    """
    errors = sorted(
        Draft202012Validator(relational_spec_schema()).iter_errors(value),
        key=lambda error: [(type(part) is str, part) for part in error.absolute_path],
    )
    if not errors:
        return None
    problems = []
    for error in errors[:MODEL_FEEDBACK_MAX_SCHEMA_PROBLEMS]:
        path = list(error.absolute_path)
        problem = {
            **({"step_index": path[1]} if len(path) > 1 and path[0] == "steps" and type(path[1]) is int else {}),
            **schema_error_location(error),
            **_undefined_properties(error),
        }
        # One problem stated once. A program wrapped in one extra property was told the
        # same five missing properties five times.
        if problem not in problems:
            problems.append(problem)
    first = problems[0]
    return TabularRelationalError("relational_spec_invalid", detail={
        "check": "schema", "schema_keyword": first["argument_keyword"],
        # Schema-defined names and positions only, so the log says which array or object it was.
        # Written as one token so the log keeps it: steps, output_fields, steps_4_on.
        "schema_path": re.sub(r"[^a-z0-9]+", "_", str(first.get("argument_path") or "").lower()).strip("_")[:80],
        "schema_problem_count": len(errors),
        **({"step_index": first["step_index"]} if "step_index" in first else {}),
        **({"step_op": first["argument_branch"]} if "argument_branch" in first else {}),
    }, feedback={"schema_problems": problems, "schema_problem_count": len(errors)})


def result_datasets(spec):
    """The aliases of the declared datasets a normalized program's result derives from."""
    origins = {item["alias"]: {item["alias"]} for item in spec["datasets"]}
    for step in spec["steps"]:
        origins[step["id"]] = set().union(*(origins.get(item, set()) for item in relational_step_inputs(step)))
    return origins.get(spec["result"], set())


def normalize_relational_spec(value, document_ids=None, *, allow_unread=False, findings=None):
    """Reject malformed/ambiguous graphs before any file is read.

    A result that does not derive from every declared dataset is refused unless
    ``allow_unread`` is set. The caller sets it only after the program's author has been
    told which datasets are unread; the calculation then reports them in its coverage.

    With ``findings`` (a list), a fault in one step is appended to it and the pass goes on to
    the next step, so one pass states every fault it can find. The program is then returned
    whether or not it has findings; the caller reads the list. A program that departs from
    its schema, or names its datasets wrongly, is still raised: nothing after it can be read.
    """
    def fail(error):
        if findings is None:
            raise error
        findings.append(error)

    def _require(condition, code="relational_spec_invalid", feedback=None, **detail):
        # Shadows the module's ``_require`` for this pass: the same check, collected.
        if not condition:
            fail(TabularRelationalError(code, detail=detail, feedback=feedback))
        return bool(condition)

    def _checked_spec(expression, **detail):
        try:
            _precise_spec(expression, **detail)
        except TabularRelationalError as error:
            fail(error)

    try:
        failure = _schema_failure(value)
        if failure is not None:
            raise failure
        if len(json.dumps(value, allow_nan=False).encode("utf-8")) > 65536:
            raise TabularRelationalError("relational_spec_invalid", detail={"check": "size_limit"})
        spec = deepcopy(value)
        datasets = spec["datasets"]
        identifiers = [item["document_id"] for item in datasets]
        aliases = [item["alias"] for item in datasets]
        if len(set(identifiers)) != len(identifiers) or len(set(aliases)) != len(aliases):
            raise TabularRelationalError("relational_spec_invalid", detail={"check": "duplicate_dataset"})
        if any(
            "cell_range" in item and ("header_row" not in item or "table_id" in item)
            for item in datasets
        ):
            raise TabularRelationalError("relational_spec_invalid", detail={"check": "cell_range_selector"})
        if document_ids is not None and identifiers != document_ids:
            raise TabularRelationalError(
                "relational_selection_invalid", detail={"check": "document_ids_mismatch"},
            )
        for dataset in datasets:
            _check_date_formats(dataset, _require, fail)
        origins = {alias: {alias} for alias in aliases}
        namespaces = {alias: {alias} for alias in aliases}
        for position, step in enumerate(spec["steps"]):
            where = {"step_index": position, "step_op": step["op"]}
            name = step["id"]
            inputs = relational_step_inputs(step)
            if not (
                _require(name not in origins, check="duplicate_step_id", **where)
                and _require(all(item in origins for item in inputs), check="unknown_input", **where)
            ):
                # Only reached while collecting. The step is left out of what later steps may
                # read, so a step that reads it is found as reading an unknown input.
                continue
            if step["op"] == "join":
                overlap = origins[inputs[0]] & origins[inputs[1]]
                if overlap:
                    _require(
                        not (namespaces[inputs[0]] & namespaces[inputs[1]]),
                        check="join_inputs_overlap",
                        feedback={
                            "step": name, "left": inputs[0], "right": inputs[1],
                            "column_prefixes_both_sides_carry": sorted(
                                namespaces[inputs[0]] & namespaces[inputs[1]]
                            )[:MODEL_FEEDBACK_MAX_NAMES],
                            "datasets_both_sides_derive_from": sorted(overlap)[:MODEL_FEEDBACK_MAX_NAMES],
                        },
                        **where,
                    )
                next_namespaces = namespaces[inputs[0]] if step["how"] == "anti" else (
                    namespaces[inputs[0]] | namespaces[inputs[1]]
                )
            elif step["op"] in ("allocate", "cumulative_sum"):
                if step["op"] == "allocate":
                    _require(
                        step["detail_key"] in step["detail_order"],
                        check="allocation_detail_order", **where,
                    )
                next_namespaces = (
                    namespaces[inputs[0]] | namespaces[inputs[1]] | {name}
                    if step["op"] == "allocate"
                    else namespaces[inputs[0]] | {name}
                )
                if step["op"] == "cumulative_sum":
                    _checked_spec(_predicate_spec(step["include_when"]), check="include_when", **where)
            elif step["op"] == "split":
                next_namespaces = namespaces[inputs[0]] | {name}
            elif step["op"] == "stack":
                # Every column is renamed under the step, so its inputs may share ancestors.
                next_namespaces = {name}
            elif step["op"] in ("derive", "project"):
                _checked_spec(step["transform"], check="transform", **where)
                next_namespaces = ({name} if step["op"] == "project"
                                   else namespaces[inputs[0]] | {name})
            elif step["op"] == "filter":
                _checked_spec(_predicate_spec(step["predicate"]), check="predicate", **where)
                next_namespaces = namespaces[inputs[0]]
            else:
                names = [item["name"] for item in step["by"] + step["measures"]]
                _require(len(names) == len(set(names)), check="duplicate_output_name", **where)
                _require(all(
                    item["operation"] == "count" or "column" in item
                    for item in step["measures"]
                ), check="measure_column_required", **where)
                # Only an ordering reads dates: a sum or a count of dates is not a date.
                _require(all(
                    item.get("value_type", "number") == "number" or item["operation"] in ("min", "max")
                    for item in step["measures"]
                ), check="measure_value_type", **where)
                next_namespaces = {name}
            origins[name] = set().union(*(origins[item] for item in inputs))
            namespaces[name] = next_namespaces
        if spec["result"] not in origins or (origins[spec["result"]] != set(aliases) and not allow_unread):
            # Named, so the author knows which dataset to bring into the result and two different
            # omissions are two different findings.
            read = origins.get(spec["result"], set())
            unread = [alias for alias in aliases if alias not in read]
            fail(TabularRelationalError("relational_source_unused", detail={
                "check": "result_sources", "missing_count": len(unread), "value_count": len(aliases),
            }, feedback={
                "result": spec["result"], "result_is_a_dataset_or_step": spec["result"] in origins,
                # Positions in the declared order, which is the planned document order: the
                # only part of this finding that is logged, so a run's record says which file.
                "positions_of_datasets_not_read": [
                    position for position, alias in enumerate(aliases) if alias not in read
                ][:MODEL_FEEDBACK_MAX_NAMES],
                "datasets_the_result_does_not_read": unread[:MODEL_FEEDBACK_MAX_NAMES],
                "datasets_the_result_reads": [alias for alias in aliases if alias in read][:MODEL_FEEDBACK_MAX_NAMES],
                "steps_reading_an_unread_dataset": [
                    step["id"] for step in spec["steps"]
                    if origins.get(step["id"], set()) & set(unread)
                ][:MODEL_FEEDBACK_MAX_NAMES],
            }))
        new_operations = any(step["op"] in V2_OPERATIONS for step in spec["steps"])
        _require(
            new_operations == (spec["version"] == RELATIONAL_VERSION_V2),
            check="version_operations",
        )
        _checked_spec(spec["output"], check="output")
        return spec
    except (TypeError, ValueError, RecursionError) as exc:
        if isinstance(exc, TabularRelationalError):
            raise
        raise TabularRelationalError("relational_spec_invalid", detail={"check": "unexpected"}) from exc


def _check_date_formats(dataset, require, fail):
    """A dataset's declared date formats: each column once, read one way, by a valid format.

    ``require`` and ``fail`` are the normalizer's, so a fault here is collected like any other.
    """
    alias = dataset["alias"]
    declared = [item["column"] for item in dataset.get("date_formats") or ()]
    require(
        len(declared) == len(set(declared)), check="date_format_column_repeated",
        feedback={
            "dataset": alias,
            "columns_declared_more_than_once": sorted({
                column for column in declared if declared.count(column) > 1
            })[:MODEL_FEEDBACK_MAX_NAMES],
        },
    )
    both = sorted(set(dataset.get("comma_decimal_columns") or ()) & set(declared))
    require(
        not both, check="date_format_comma_decimal",
        feedback={
            "dataset": alias, "columns_declared_both_ways": both[:MODEL_FEEDBACK_MAX_NAMES],
            "rule_broken": "A column is read as numbers with a decimal comma or as dates in a format, not both.",
        },
    )
    for item in dataset.get("date_formats") or ():
        try:
            compile_date_format(item["format"])
        except DateFormatError as exc:
            fail(TabularRelationalError("relational_spec_invalid", detail={
                "check": "date_format", "category": exc.rule,
            }, feedback={
                "dataset": alias, "column": item["column"], "format": item["format"],
                "rule_broken": str(exc), "a_date_format_is": DATE_FORMAT_GRAMMAR,
                "elements": list(DATE_FORMAT_ELEMENTS), "separators": list(DATE_FORMAT_SEPARATORS),
            }))


def _predicate_spec(expression):
    return {"version": "tabular-transform-v2", "fields": [{
        "name": "keep", "type": "boolean", "nullable": False, "expression": expression,
    }]}


@dataclass(frozen=True)
class RelationalRow:
    values: dict
    lineage: tuple


@dataclass(frozen=True)
class RelationalTable:
    columns: tuple
    rows: tuple


# How long one program may run on the complete tables. A program that multiplies rows can
# stay inside every size limit and still run for the whole step (26 minutes in one test
# run): its author is told while calls remain, instead of the step ending on its timeout.
RELATIONAL_EVALUATION_SECONDS = 180
# Limits a program's own steps reach. Each is a finding for its author, with the rows each
# step produced. Limits on the sources themselves are the plan's and are not listed.
PROGRAM_SIZE_LIMIT_CODES = frozenset({
    "relational_row_limit", "relational_memory_limit", "relational_work_limit", "relational_time_limit",
})


# How long one answer to "was this run stopped?" is used inside a loop over rows. In a run
# the question reads the conversation and the whole run record. The engine asked it on every
# row: one program of five steps over 300 rows asked 3,921 times and spent the engine's 180
# seconds waiting on those reads (0.261.552 test run: about 330 reads a second for one run,
# and three attempts of one turn ended on the time limit).
STOP_CHECK_INTERVAL_SECONDS = 1.0


def paced_stop_check(cancel_requested, *, interval=STOP_CHECK_INTERVAL_SECONDS, monotonic=time.monotonic):
    """``cancel_requested`` for a loop over rows: asked of the run at most once per ``interval``.

    The first call asks. A stop, once seen, is returned from then on. A check that raises
    (the lease is lost, the record cannot be read) raises every time it is made and is never
    remembered as "not stopped". Only loops use it: between pieces of work a step asks the
    run directly, so a stop there is seen at once. ``asked`` and ``answered`` count the
    questions and the ones that reached the run.
    """
    if cancel_requested is None:
        return None
    state = {"at": None, "stopped": False}

    def check():
        check.asked += 1
        if state["stopped"]:
            return True
        now = monotonic()
        if state["at"] is not None and now - state["at"] < interval:
            return False
        stopped = bool(cancel_requested())
        check.answered += 1
        state["at"], state["stopped"] = now, stopped
        return stopped

    check.asked = 0
    check.answered = 0
    return check


class _Budget:
    def __init__(self, limits, cancel_requested, max_seconds=None, monotonic=time.monotonic):
        self.limits = limits
        self.cancel_requested = paced_stop_check(cancel_requested, monotonic=monotonic)
        self.monotonic = monotonic
        self.deadline = None if max_seconds is None else monotonic() + max_seconds
        self.work = 0
        self.bytes = 0
        # Aliases and step ids, and the running step's position, only to describe a missing column.
        self.prefixes = frozenset()
        # The dataset aliases alone: where a column's date format can be declared.
        self.datasets = frozenset()
        self.position = None
        # For the running step: fields and measures that met an empty cell, and in how many rows.
        self.empty_values = []

    def check(self, amount=1):
        self.work += amount
        _require(self.work <= self.limits.max_total_rows * MAX_RELATIONAL_STEPS * 3, "relational_work_limit")
        if self.deadline is not None and self.work % 512 == 0:
            _require(self.monotonic() <= self.deadline, "relational_time_limit")
        if self.cancel_requested is not None and self.cancel_requested():
            raise TabularRelationalError("relational_cancelled")

    def account(self, value):
        self.bytes += len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        _require(self.bytes <= self.limits.max_source_bytes, "relational_memory_limit")

    def append(self, rows, row):
        self.check()
        _require(len(rows) < self.limits.max_total_rows, "relational_row_limit")
        self.account(row.values)
        self.account(row.lineage)
        rows.append(row)

    def table(self, columns, rows):
        _require(len(columns) <= self.limits.max_columns, "relational_column_limit")
        _require(len(rows) <= self.limits.max_total_rows, "relational_row_limit")
        return RelationalTable(tuple(columns), tuple(rows))


def _column_category(name, columns, prefixes):
    """Why a requested column is absent, judged only from names the plan itself declared."""
    if "." not in name:
        return "unqualified_name"
    prefix = name.split(".", 1)[0]
    if prefix not in prefixes:
        return "unknown_prefix"
    if any(column.startswith(f"{prefix}.") for column in columns):
        return "name_not_in_prefix"
    return "prefix_not_in_input"


def _missing_columns_error(columns, requested, role, prefixes, where):
    """The failure for requested names a table does not have, or None when it has them all."""
    available = set(columns)
    missing = [name for name in requested if name not in available]
    if not missing:
        return None
    return TabularRelationalError("relational_column_missing", detail={
        "check": "column_missing", "role": role, "missing_count": len(missing),
        "category": _column_category(missing[0], columns, prefixes), **where,
    }, feedback={
        "missing_columns": missing[:MODEL_FEEDBACK_MAX_NAMES],
        "available_columns": list(columns)[:MODEL_FEEDBACK_MAX_NAMES],
    })


def _require_columns(columns, requested, role, budget, step):
    where = {"step_op": step["op"], **({} if budget.position is None else {"step_index": budget.position})}
    error = _missing_columns_error(columns, requested, role, budget.prefixes, where)
    if error is not None:
        raise error


def _key(row, columns, normalization):
    values = tuple(row.values[name] for name in columns)
    if any(value is None or value == "" for value in values):
        return None
    _require(all(type(value) in (str, int, float, bool) for value in values), "relational_key_invalid")
    if normalization == "trim_casefold":
        values = tuple(value.strip().casefold() if isinstance(value, str) else value for value in values)
    if any(value == "" for value in values):
        return None
    return tuple((type(value).__name__, value) for value in values)


def _date(value, *, optional=False, detail=None):
    """The date a cell writes, read as every expression reads one (from 0.261.540).

    A date, a date and time, or ISO 8601 text that begins YYYY-MM-DD. Before, a join's
    effective date and a running total's order accepted only the ten-character form, so a
    column the preparation called a date was refused here.
    """
    if optional and is_no_value(value):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = value.strip() if isinstance(value, str) else ""
    _require(re.match(r"\d{4}-\d{2}-\d{2}(?!\d)", text) is not None,
             "relational_date_invalid", **(detail or {}))
    try:
        return date.fromisoformat(text[:10])
    except ValueError as exc:
        raise TabularRelationalError("relational_date_invalid", detail=detail) from exc


def _column_dates(rows, column, *, check, role, empty_is_no_value):
    """Every row's date in one column, with None where the cell is empty.

    A column with cells that are not dates is one finding for the whole column: how many
    rows, how many of them are empty, and what kinds the others are (from 0.261.540).
    Before, the finding named the first such row, and an author corrected one row at a time.
    """
    dates, kinds, empty, first = [], defaultdict(int), 0, None
    for position, row in enumerate(rows):
        value = row.values[column]
        if is_no_value(value):
            empty += 1
            dates.append(None)
            if not empty_is_no_value and first is None:
                first = position
            continue
        try:
            dates.append(_date(value))
        except TabularRelationalError:
            dates.append(None)
            kinds[tabular_value_kind(value)] += 1
            if first is None:
                first = position
    unread = sum(kinds.values()) + (0 if empty_is_no_value else empty)
    if unread:
        raise TabularRelationalError("relational_date_invalid", detail={
            "check": check, "role": role, "value_index": first,
            "unreadable_value_count": unread, "value_count": len(rows),
        }, feedback={
            "column": column, "rows": len(rows), "rows_not_read_as_a_date": unread,
            "empty_cells": empty,
            "empty_cells_are": "no value" if empty_is_no_value else "not allowed here",
            "kinds_of_the_other_cells": dict(sorted(kinds.items())),
            "a_date_is": "a date cell, or ISO 8601 text that begins YYYY-MM-DD",
        })
    return dates, empty


def _decimal(value, *, role, position, scale=None):
    if type(value) is bool:
        raise TabularRelationalError(
            "relational_numeric_invalid",
            detail={"check": role, "value_index": position},
        )
    if value in (None, ""):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        raise TabularRelationalError(
            "relational_numeric_invalid", detail={"check": role, "value_index": position},
        )
    try:
        text = str(value).strip()
        if not text or len(text) > 256:
            return None
        try:
            number = Decimal(text)
        except InvalidOperation:
            number = read_formatted_number(text)
            if number is None:
                raise
        if not number.is_finite() or abs(number) > Decimal("1e18"):
            raise InvalidOperation
        if scale is not None:
            quantum = Decimal(1).scaleb(-scale)
            with localcontext() as precise:
                precise.prec = 64
                quantized = number.quantize(quantum, rounding=ROUND_HALF_UP)
            if number != quantized:
                raise TabularRelationalError(
                    "relational_numeric_scale_invalid",
                    detail={"check": role, "value_index": position},
                )
        return number
    except (DecimalException, ValueError):
        raise TabularRelationalError(
            "relational_numeric_invalid", detail={"check": role, "value_index": position},
        ) from None


def _typed_key(value, role, position):
    if value in (None, ""):
        raise TabularRelationalError(
            "relational_key_invalid", detail={"check": role, "value_index": position},
        )
    if type(value) not in (str, int, float):
        raise TabularRelationalError(
            "relational_key_invalid", detail={"check": role, "value_index": position},
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise TabularRelationalError(
            "relational_key_invalid", detail={"check": role, "value_index": position},
        )
    return (type(value).__name__, value)


def _require_column_keys(rows, column, role):
    """Every row has a usable key in ``column``, or one finding for the whole column.

    States how many rows have none and how many of those are empty (from 0.261.540; before,
    the first such row was named and its author corrected one row at a time).
    """
    empty, kinds, first = 0, defaultdict(int), None
    for position, row in enumerate(rows):
        value = row.values[column]
        try:
            _typed_key(value, role, position)
        except TabularRelationalError:
            if is_no_value(value):
                empty += 1
            else:
                kinds[tabular_value_kind(value)] += 1
            if first is None:
                first = position
    if first is not None:
        raise TabularRelationalError("relational_key_invalid", detail={
            "check": role, "value_index": first,
            "unreadable_value_count": empty + sum(kinds.values()), "value_count": len(rows),
        }, feedback={
            "column": column, "rows": len(rows),
            "rows_without_a_usable_key": empty + sum(kinds.values()), "empty_cells": empty,
            "kinds_of_the_other_cells": dict(sorted(kinds.items())),
            "a_key_is": "text or a finite number; every row of this input needs one",
        })


def _join(step, left, right, budget):
    left_keys = [item["left"] for item in step["on"]]
    right_keys = [item["right"] for item in step["on"]]
    _require_columns(left.columns, left_keys, "join_left_key", budget, step)
    _require_columns(right.columns, right_keys, "join_right_key", budget, step)
    _require(not (set(left.columns) & set(right.columns)), "relational_columns_ambiguous")
    _require(step["how"] == "anti" or len(left.columns) + len(right.columns) <= budget.limits.max_columns,
             "relational_column_limit")
    normalization = step.get("normalization", "exact")
    index = defaultdict(list)
    effective = step.get("effective")
    if effective:
        _require_columns(left.columns, [effective["value"]], "effective_value", budget, step)
        _require_columns(right.columns, [effective["start"]], "effective_start", budget, step)
        _require_columns(right.columns, [effective["end"]], "effective_end", budget, step)
    intervals = {}
    starts = points = None
    points_empty = 0
    if effective:
        starts, _ = _column_dates(
            right.rows, effective["start"], check="effective_start", role="effective_interval",
            empty_is_no_value=False,
        )
        # An empty effective date is no value: that row matches no interval, and is counted.
        points, points_empty = _column_dates(
            left.rows, effective["value"], check="effective_value", role="effective_point",
            empty_is_no_value=True,
        )
        if points_empty:
            budget.empty_values.append(
                {"field": effective["value"], "rows": points_empty, "of": len(left.rows)},
            )
    for position, row in enumerate(right.rows):
        budget.check()
        key = _key(row, right_keys, normalization)
        if key is not None:
            index[key].append((position, row))
        if effective:
            start = starts[position]
            end = _date(
                row.values[effective["end"]], optional=True,
                detail={"check": "effective_end", "role": "effective_interval", "value_index": position},
            )
            _require(
                end is None or start <= end, "relational_date_invalid",
                check="effective_interval", role="effective_interval", value_index=position,
            )
            intervals[position] = (start, end)
    right_unique = step["cardinality"] in ("one_to_one", "many_to_one")
    left_unique = step["cardinality"] in ("one_to_one", "one_to_many")
    def cardinality_finding(check, role, count, most):
        """A join whose matches contradict its declared cardinality, stated for the whole join.

        How many rows break it and the most matches one row has, in the author's own key
        names (from 0.261.546). Before, the finding gave a step number and nothing else,
        and an author told it twice had nothing to correct it with.
        """
        side = "right" if check == "left_reuse" else "left"
        return TabularRelationalError("relational_match_ambiguous", detail={
            "check": check, "role": role, "missing_count": count,
            "value_count": len(right.rows) if side == "right" else len(left.rows),
        }, feedback={
            "join_declares": {"cardinality": step["cardinality"]},
            "left_rows": len(left.rows), "right_rows": len(right.rows),
            "left_key_columns": list(left_keys), "right_key_columns": list(right_keys),
            (
                "right_rows_matched_by_more_than_one_left_row" if check == "left_reuse"
                else "right_keys_held_by_more_than_one_right_row" if check == "right_cardinality"
                else "left_rows_matching_more_than_one_right_row"
            ): count,
            "most_matches_for_one_row": most,
        })

    if not effective and right_unique:
        repeated = [len(rows) for rows in index.values() if len(rows) > 1]
        if repeated:
            raise cardinality_finding(
                "right_cardinality", "join_right_cardinality", len(repeated), max(repeated),
            )
    if effective and right_unique:
        # Counted for the whole join and by the way two intervals collide (from 0.261.549).
        # Before, the finding gave a step number only; an author told it twice had nothing
        # to correct it with, and the step ended (run 12, FEMA-02).
        keys_overlapping = touching = overlapping = open_ended = 0
        for group in index.values():
            ordered = sorted((intervals[position] for position, _row in group), key=lambda item: item[0])
            collides = False
            for previous, current in zip(ordered, ordered[1:]):
                if previous[1] is None:
                    open_ended, collides = open_ended + 1, True
                elif previous[1] == current[0]:
                    if effective["end_inclusive"]:
                        touching, collides = touching + 1, True
                elif previous[1] > current[0]:
                    overlapping, collides = overlapping + 1, True
            keys_overlapping += collides
        if keys_overlapping:
            raise TabularRelationalError("relational_match_ambiguous", detail={
                "check": "effective_interval_overlap", "role": "join_right_interval",
                "missing_count": keys_overlapping, "value_count": len(index),
            }, feedback={
                "join_declares": {
                    "cardinality": step["cardinality"], "end_inclusive": effective["end_inclusive"],
                },
                "right_key_columns": list(right_keys),
                "interval_columns": {"start": effective["start"], "end": effective["end"]},
                "right_keys": len(index), "right_keys_whose_intervals_collide": keys_overlapping,
                "pairs_of_intervals_where": {
                    "one_ends_on_the_date_the_next_starts": touching,
                    "one_ends_after_the_next_starts": overlapping,
                    "one_has_no_end_and_another_follows": open_ended,
                },
            })
    used = defaultdict(int)
    rows = []
    matched = unmatched = 0
    unmatched_why = {"empty_key": 0, "key_in_no_right_row": 0, "no_interval_holds_the_effective_date": 0}
    left_reused, several_right = False, []
    # ``unmatched: error`` is the author's statement that every row has a match. When the data
    # says otherwise the finding states which side and how many rows, in the author's own key
    # names, so the statement or the keys can be corrected.
    must_match = step.get("unmatched", "allow") == "error"

    def key_kinds(table, columns):
        """How many cells of each key column are text, a number or empty."""
        kinds = {}
        for column in columns:
            counts = defaultdict(int)
            for row in table.rows:
                value = row.values[column]
                counts[
                    "empty" if is_no_value(value) else "number" if type(value) in (int, float)
                    else "text" if type(value) is str else type(value).__name__
                ] += 1
            kinds[column] = dict(counts)
        return kinds

    def match_missing(check, role, missing, total):
        # Why the left rows had no match, and what each side's key cells are (from
        # 0.261.549): a key no right row holds, an empty key and a date outside every
        # interval call for different corrections, and the count alone said none of them.
        return TabularRelationalError("relational_match_missing", detail={
            "check": check, "role": role, "missing_count": missing, "value_count": total,
        }, feedback={
            "join_declares": {"unmatched": "error", "normalization": normalization},
            "left_rows": len(left.rows), "right_rows": len(right.rows),
            "rows_without_a_match": {"side": "left" if check == "left_unmatched" else "right", "count": missing},
            "left_key_columns": list(left_keys), "right_key_columns": list(right_keys),
            **({"left_rows_without_a_match_because": {
                name: count for name, count in unmatched_why.items() if count
            }} if check == "left_unmatched" else {}),
            "kinds_of_the_left_key_cells": key_kinds(left, left_keys),
            "kinds_of_the_right_key_cells": key_kinds(right, right_keys),
            **({"left_rows_with_an_empty_effective_date": points_empty} if points_empty else {}),
        })

    for left_position, row in enumerate(left.rows):
        budget.check()
        key = _key(row, left_keys, normalization)
        matches = list(index.get(key, ())) if key is not None else []
        why = "empty_key" if key is None else "key_in_no_right_row" if not matches else None
        if effective:
            point = points[left_position]
            filtered = []
            for position, candidate in matches if point is not None else ():
                budget.check()
                start, end = intervals[position]
                if point >= start and (end is None or (point <= end if effective["end_inclusive"] else point < end)):
                    filtered.append((position, candidate))
            if matches and not filtered and point is not None:
                why = "no_interval_holds_the_effective_date"
            matches = filtered
        if not matches and why:
            unmatched_why[why] += 1
        if right_unique and len(matches) > 1:
            # Counted to the end, so the finding says how many rows the declaration is wrong for.
            several_right.append(len(matches))
            continue
        if not matches:
            unmatched += 1
            if must_match:
                # Counted to the end, so the finding says how many rows the declaration is wrong for.
                continue
            if step["how"] in ("left", "full", "anti"):
                values = dict(row.values)
                if step["how"] != "anti":
                    values.update(dict.fromkeys(right.columns))
                budget.append(rows, RelationalRow(values, row.lineage))
        else:
            matched += 1
            for position, candidate in matches:
                budget.check()
                used[position] += 1
                if left_unique and used[position] > 1:
                    # Counted to the end; no row is built for a join that will be refused.
                    left_reused = True
                if step["how"] != "anti" and not left_reused and not several_right:
                    budget.append(rows, RelationalRow(
                        {**row.values, **candidate.values}, tuple(sorted(set(row.lineage + candidate.lineage))),
                    ))
                _require(len(rows) <= budget.limits.max_total_rows, "relational_row_limit")
    if several_right:
        raise cardinality_finding(
            "right_match_cardinality", "join_right_cardinality", len(several_right), max(several_right),
        )
    if left_reused:
        reused = [count for count in used.values() if count > 1]
        raise cardinality_finding("left_reuse", "join_left_cardinality", len(reused), max(reused))
    if must_match and unmatched:
        raise match_missing("left_unmatched", "join_left_rows", unmatched, len(left.rows))
    unmatched_right = len(right.rows) - len(used)
    if step["how"] == "full":
        if must_match and unmatched_right:
            raise match_missing("right_unmatched", "join_right_rows", unmatched_right, len(right.rows))
        for position, row in enumerate(right.rows):
            if position not in used:
                budget.append(rows, RelationalRow({**dict.fromkeys(left.columns), **row.values}, row.lineage))
    columns = left.columns if step["how"] == "anti" else left.columns + right.columns

    def key_text_lengths(table, columns):
        """The shortest and longest text of each key column: two ways of writing one value show here."""
        lengths = {}
        for column in columns:
            sizes = [len(row.values[column]) for row in table.rows if type(row.values[column]) is str]
            if sizes:
                lengths[column] = {"shortest": min(sizes), "longest": max(sizes)}
        return lengths

    details = {
        "matched_left_rows": matched, "unmatched_left_rows": unmatched, "unmatched_right_rows": unmatched_right,
        **({"left_rows_with_an_empty_effective_date": points_empty} if points_empty else {}),
    }
    if not matched and left.rows and right.rows and step["how"] != "anti":
        # A join that pairs no row at all is allowed, and it is said to the author who reviews
        # the result (from 0.261.554): both sides had rows, so the keys did not agree. In run 14
        # a join of a time written two ways matched nothing and every shelter was reported
        # without an occupancy record. Kinds and lengths only, never a cell.
        details["matched_no_rows"] = {
            "left_rows": len(left.rows), "right_rows": len(right.rows), "normalization": normalization,
            "left_key_columns": list(left_keys), "right_key_columns": list(right_keys),
            "left_rows_without_a_match_because": {name: count for name, count in unmatched_why.items() if count},
            "kinds_of_the_left_key_cells": key_kinds(left, left_keys),
            "kinds_of_the_right_key_cells": key_kinds(right, right_keys),
            "length_of_the_left_key_text": key_text_lengths(left, left_keys),
            "length_of_the_right_key_text": key_text_lengths(right, right_keys),
        }
    return budget.table(columns, rows), details


def _aggregate(step, table, budget):
    names = [item["column"] for item in step["by"]]
    _require_columns(table.columns, names, "aggregate_by", budget, step)
    _require_columns(table.columns, [
        item["column"] for item in step["measures"] if "column" in item
    ], "aggregate_measure", budget, step)
    # A sum, min or max states how it reads its column: its value_type, or numbers when it has
    # none (from 1.0.11). One that contradicts the column's own reading is a finding before any
    # group is formed.
    contradiction = _reading_contradiction(table, [
        (measure["column"], measure.get("value_type", "number"),
         {"measure": measure["name"], "operation": measure["operation"]}, {"measure_index": index})
        for index, measure in enumerate(step["measures"])
        if measure["operation"] in ("sum", "min", "max") and "column" in measure
    ], "aggregate_measure", budget)
    if contradiction is not None:
        raise contradiction
    groups = defaultdict(list)
    for row in table.rows:
        budget.check()
        key = tuple(row.values[name] for name in names)
        _require(all(value is None or type(value) in (str, int, float, bool) for value in key),
                 "relational_key_invalid")
        groups[key].append(row)
    if not names and not table.rows:
        groups[()] = []
    columns = tuple(f'{step["id"]}.{item["name"]}' for item in step["by"] + step["measures"])
    result = []
    left_out = {}

    def measure_values(group, column):
        for row in group:
            budget.check()
            yield row.values[column]

    for key, group in groups.items():
        values = {f'{step["id"]}.{item["name"]}': value for item, value in zip(step["by"], key)}
        for measure_index, measure in enumerate(step["measures"]):
            operation = measure["operation"]
            notes = {}
            if operation == "count":
                value = len(group)
            elif operation == "distinct_count":
                value = len(set(measure_values(group, measure["column"])))
            else:
                value = aggregate_precise_tabular_values(
                    measure_values(group, measure["column"]), operation,
                    value_type=measure.get("value_type", "number"),
                    diagnostic_detail={"measure_index": measure_index}, notes=notes,
                )
                if notes.get("empty"):
                    left_out[measure["name"]] = left_out.get(measure["name"], 0) + notes["empty"]
            values[f'{step["id"]}.{measure["name"]}'] = value
        lineage = tuple(sorted({source for row in group for source in row.lineage}))
        budget.append(result, RelationalRow(values, lineage))
    budget.empty_values = [
        {"measure": name, "rows": rows, "of": len(table.rows)} for name, rows in left_out.items()
    ]
    return budget.table(columns, result)


def _allocation_value(amount, weight, denominator, scale):
    quantum = Decimal(1).scaleb(-scale)
    with localcontext() as precise:
        precise.prec = 64
        return (amount * weight / denominator).quantize(quantum, rounding=ROUND_HALF_UP)


def _precise_add(left, right):
    with localcontext() as precise:
        precise.prec = 64
        return left + right


def _precise_subtract(left, right):
    with localcontext() as precise:
        precise.prec = 64
        return left - right


def _allocate(step, left, right, budget):
    left_keys = [item["left"] for item in step["on"]]
    right_keys = [item["right"] for item in step["on"]]
    requested_left = [*left_keys, step["event_key"], step["amount"]]
    requested_right = [*right_keys, step["detail_key"], step["weight"], *step["detail_order"]]
    _require_columns(left.columns, requested_left, "allocate_left", budget, step)
    _require_columns(right.columns, requested_right, "allocate_right", budget, step)
    _require(not (set(left.columns) & set(right.columns)), "relational_columns_ambiguous")
    _require(
        len(left.columns) + len(right.columns) + 2 <= budget.limits.max_columns,
        "relational_column_limit",
    )
    _require_column_keys(left.rows, step["event_key"], "event_key")
    _require_column_keys(right.rows, step["detail_key"], "detail_key")
    identities = set()
    for position, row in enumerate(left.rows):
        budget.check()
        identity = _typed_key(row.values[step["event_key"]], "event_key", position)
        _require(identity not in identities, "relational_identity_ambiguous",
                 check="allocate_event_key", role="allocation_event", value_index=position)
        identities.add(identity)
    details = defaultdict(list)
    detail_identities = set()
    for position, row in enumerate(right.rows):
        budget.check()
        identity = _typed_key(row.values[step["detail_key"]], "detail_key", position)
        _require(identity not in detail_identities, "relational_identity_ambiguous",
                 check="allocate_detail_key", role="allocation_detail", value_index=position)
        detail_identities.add(identity)
        key = _key(row, right_keys, "exact")
        if key is not None:
            details[key].append((position, row))
    output_columns = left.columns + right.columns + (
        f'{step["id"]}.allocated_amount', f'{step["id"]}.allocation_status',
    )
    result = []
    scale = step["scale"]
    for left_position, event in enumerate(left.rows):
        budget.check()
        matches = details.get(_key(event, left_keys, "exact"), ())
        lineage = event.lineage
        if not matches:
            values = {
                **event.values,
                **dict.fromkeys(right.columns),
                f'{step["id"]}.allocated_amount': None,
                f'{step["id"]}.allocation_status': "unknown_no_detail",
            }
            budget.append(result, RelationalRow(values, lineage))
            continue
        denominator = Decimal(0)
        weights = {}
        unknown = False
        for position, detail in matches:
            budget.check()
            weight = _decimal(detail.values[step["weight"]], role="allocation_weight", position=position)
            if weight is None:
                unknown = True
                continue
            weights[position] = abs(weight)
            denominator = _precise_add(denominator, abs(weight))
        amount = _decimal(
            event.values[step["amount"]], role="allocation_amount",
            position=left_position, scale=scale,
        )
        if amount is None or unknown or denominator <= 0:
            lineage = tuple(sorted(set(event.lineage + tuple(
                source for _position, detail in matches for source in detail.lineage
            ))))
            values = {
                **event.values,
                **dict.fromkeys(right.columns),
                f'{step["id"]}.allocated_amount': None,
                f'{step["id"]}.allocation_status': (
                    "unknown_missing_amount" if amount is None
                    else "unknown_weight" if unknown else "unknown_nonpositive_denominator"
                ),
            }
            budget.append(result, RelationalRow(values, lineage))
            continue

        ordered = sorted(
            matches,
            key=lambda item: tuple(
                (type(item[1].values[column]).__name__, str(item[1].values[column] or ""))
                for column in step["detail_order"]
            ),
        )
        allocated = Decimal(0)
        all_lineage = tuple(sorted(set(event.lineage + tuple(
            source for _position, detail in ordered for source in detail.lineage
        ))))
        for order_index, (position, detail) in enumerate(ordered):
            budget.check()
            if order_index == len(ordered) - 1:
                share = _precise_subtract(amount, allocated)
            else:
                share = _allocation_value(amount, weights[position], denominator, scale)
                allocated = _precise_add(allocated, share)
            quantum = Decimal(1).scaleb(-scale)
            with localcontext() as precise:
                precise.prec = 64
                share = share.quantize(quantum, rounding=ROUND_HALF_UP)
            values = {
                **event.values, **detail.values,
                f'{step["id"]}.allocated_amount': format(share, "f"),
                f'{step["id"]}.allocation_status': "complete",
            }
            budget.append(result, RelationalRow(values, all_lineage))
    return budget.table(output_columns, result)


def _split(step, table, budget):
    """One row for each value of a cell that holds several, cut at the step's delimiter.

    A table can keep a list in one cell: aliases, tags, codes. No join, filter or aggregate
    could read one value of it, so a question about the values could not be computed (run 14:
    vendor aliases separated by "|"; the program's author said so on every call). Each part
    is trimmed and an empty part is left out. A row whose cell is empty, or holds only
    separators, is kept once with no value, so no row of the input is dropped. A cell that is
    not text is one value. Every output row keeps its input row's columns and lineage.
    """
    _require_columns(table.columns, [step["column"]], "split_input", budget, step)
    output = f'{step["id"]}.{step["name"]}'
    rows, without_a_value, most_parts = [], 0, 0
    for row in table.rows:
        budget.check()
        value = row.values[step["column"]]
        if is_no_value(value):
            parts = []
        elif type(value) is str:
            parts = [part.strip() for part in value.split(step["delimiter"])]
            parts = [part for part in parts if part]
        else:
            parts = [value]
        if not parts:
            without_a_value += 1
        most_parts = max(most_parts, len(parts))
        for part in parts or [None]:
            budget.append(rows, RelationalRow({**row.values, output: part}, row.lineage))
            _require(len(rows) <= budget.limits.max_total_rows, "relational_row_limit")
    return budget.table(table.columns + (output,), rows), {
        "rows_in": len(table.rows), "rows_out": len(rows),
        "rows_with_no_value_to_split": without_a_value, "most_values_in_one_cell": most_parts,
    }


def _column_name_after_prefix(column):
    """A column's name without its dataset alias or step id, which hold no dot."""
    return column.split(".", 1)[1] if "." in column else column


def _column_cells_reading(rows, column, budget=None):
    """How the cells of one column read: counts by kind and the reading they decide.

    The same function the preparation and the table load apply (``tabular_column_reading``),
    over the cells as a step receives them.
    """
    kinds = dict.fromkeys(TABULAR_VALUE_KINDS, 0)
    point_only = 0
    for row in rows:
        if budget is not None:
            budget.check()
        value = row.values[column]
        kind = tabular_value_kind(value)
        kinds[kind] += 1
        if kind == "numeric_text":
            point_only += int(tabular_text_reads_only_with_a_point(value))
    return kinds, tabular_column_reading(kinds, point_only)


# A stack's inputs may not read one column as two of these. Text, empty and mixed columns stack
# with any: a code written as digits in one table and with letters in another is one column.
_STACK_CONFLICTING_READINGS = frozenset({"number", "date", "boolean"})
_KIND_FAMILY = {
    "number": "number", "numeric_text": "number", "comma_decimal_text": "number",
    "date_text": "date", "boolean": "boolean",
}


def _stack_reading(rows, column, budget):
    """How one stack input reads one column, by ``tabular_column_reading``.

    The scan stops at the first cell that makes the column text or mixed: such a column stacks
    with any, so the rest of its cells cannot change the step. A column of numbers, dates or
    booleans is read to its last cell.
    """
    kinds = dict.fromkeys(TABULAR_VALUE_KINDS, 0)
    point_only, families = 0, set()
    for row in rows:
        budget.check()
        value = row.values[column]
        kind = tabular_value_kind(value)
        if kind in ("text", "other"):
            return "text_or_mixed"
        kinds[kind] += 1
        if kind in _KIND_FAMILY:
            families.add(_KIND_FAMILY[kind])
            if len(families) > 1:
                return "text_or_mixed"
        if kind == "numeric_text":
            point_only += int(tabular_text_reads_only_with_a_point(value))
    return tabular_column_reading(kinds, point_only)["reads_as"]


def _stack_output_columns(step, first_columns):
    return tuple(
        f'{step["id"]}.{_column_name_after_prefix(column)}' for column in first_columns
    ) + (f'{step["id"]}.{step["name"]}',)


def _stack_shape_error(step, inputs, readings=None):
    """The finding for stack inputs whose columns differ, or None when they hold the same ones.

    ``inputs`` is ``[(input, columns)]`` in the step's order. ``readings`` maps an input to how
    it reads each of its columns, by name, once its rows are known. The finding names every
    input that differs and, for each, the columns it lacks, holds twice or reads differently.
    """
    named = [(name, [_column_name_after_prefix(column) for column in columns]) for name, columns in inputs]
    every = list(dict.fromkeys(column for _name, names in named for column in names))
    shared = [column for column in every if all(column in names for _name, names in named)]
    read_differently = {}
    for column in shared if readings else ():
        definite = {
            name: readings[name].get(column) for name, _names in named
            if readings[name].get(column) in _STACK_CONFLICTING_READINGS
        }
        if len(set(definite.values())) > 1:
            read_differently[column] = definite
    differing, categories = [], []
    for name, names in named:
        entry = {"input": name}
        lacks = [column for column in every if column not in names]
        repeated = sorted({column for column in names if names.count(column) > 1})
        if lacks:
            entry["lacks"] = lacks[:MODEL_FEEDBACK_MAX_NAMES]
            categories.append("lacks_columns")
        if repeated:
            entry["names_held_more_than_once"] = repeated[:MODEL_FEEDBACK_MAX_NAMES]
            categories.append("names_repeat")
        if step["name"] in names:
            entry["holds_a_column_named_like_the_source_column"] = step["name"]
            categories.append("source_name_taken")
        reads = {column: held[name] for column, held in read_differently.items() if name in held}
        if reads:
            entry["reads_differently"] = [
                {"column": column, "reads_as": reading} for column, reading in reads.items()
            ][:MODEL_FEEDBACK_MAX_NAMES]
            categories.append("reads_differently")
        if len(entry) > 1:
            differing.append(entry)
    if not differing:
        return None
    return TabularRelationalError("relational_columns_differ", detail={
        "check": "stack_columns", "role": "stack_input",
        "category": next(
            category for category in ("lacks_columns", "names_repeat", "source_name_taken", "reads_differently")
            if category in categories
        ),
        "missing_count": len(differing), "value_count": len(named),
    }, feedback={
        "step": step["id"],
        "inputs_that_differ": differing[:MODEL_FEEDBACK_MAX_NAMES],
        "inputs_that_do_not_differ": [
            name for name, _names in named if name not in {entry["input"] for entry in differing}
        ][:MODEL_FEEDBACK_MAX_NAMES],
        "columns_every_input_has": shared[:MODEL_FEEDBACK_MAX_NAMES],
        "rule_broken": (
            "A stack's inputs hold the same column names after their prefix, each once and none "
            "named like its source column, and no two read one column as different ones of "
            "number, date and boolean."
        ),
    })


def _stack(step, tables, budget):
    """The rows of tables that hold the same columns, one after another, each with its input.

    Columns are matched by their name after the prefix, so two quarters of one export stack
    whatever each dataset was called. Every row keeps its lineage, and the source column says
    which input it came from by the program's own name for it, never a document's.
    """
    inputs = [(name, tables[name]) for name in step["inputs"]]
    error = _stack_shape_error(step, [(name, table.columns) for name, table in inputs])
    if error is None:
        readings = {
            name: {
                _column_name_after_prefix(column): _stack_reading(table.rows, column, budget)
                for column in table.columns
            }
            for name, table in inputs
        }
        error = _stack_shape_error(step, [(name, table.columns) for name, table in inputs], readings)
    if error is not None:
        raise error
    first = [_column_name_after_prefix(column) for column in inputs[0][1].columns]
    columns = _stack_output_columns(step, inputs[0][1].columns)
    _require(len(columns) <= budget.limits.max_columns, "relational_column_limit")
    rows = []
    for name, table in inputs:
        held = {_column_name_after_prefix(column): column for column in table.columns}
        for row in table.rows:
            budget.append(rows, RelationalRow({
                **{f'{step["id"]}.{column}': row.values[held[column]] for column in first},
                f'{step["id"]}.{step["name"]}': name,
            }, row.lineage))
            _require(len(rows) <= budget.limits.max_total_rows, "relational_row_limit")
    return budget.table(columns, rows), {
        "rows_from_each_input": {name: len(table.rows) for name, table in inputs},
    }


# The kind of reading each declared value_type is: a declaration of the column's own kind is
# never a contradiction, whatever its cells hold.
_DECLARED_READING_KIND = {"number": "number", "integer": "number", "date": "date", "datetime": "date"}
_ESTABLISHED_READINGS = frozenset({"number", "date", "boolean", "text"})
_TYPED_COMPARISONS = frozenset({"eq", "ne", "lt", "lte", "gt", "gte"})
_READING_CONTRADICTED_RULE = (
    "A reading the program declares for a column that reads as something else must read every "
    "filled cell of it, or not be declared; a column that reads correctly either way is the "
    "program's to declare."
)


def _direct_column(operand):
    """The column an operand reads as it is, or None for anything computed."""
    if isinstance(operand, dict) and set(operand) == {"source"}:
        return operand["source"]
    if isinstance(operand, dict) and operand.get("op") == "copy" and isinstance(operand.get("source"), str):
        return operand["source"]
    return None


def _expression_declarations(node):
    """``(column, declared reading, operation)`` for each comparison that states how a column reads.

    Only a stated ``value_type`` is a declaration. Arithmetic and date operations imply their
    reading; a cell they cannot read is their own finding, with its kind.
    """
    if isinstance(node, list):
        for item in node:
            yield from _expression_declarations(item)
        return
    if not isinstance(node, dict):
        return
    operation = node.get("op")
    if operation in _TYPED_COMPARISONS and node.get("value_type") in _DECLARED_READING_KIND:
        for side in ("left", "right"):
            column = _direct_column(node.get(side))
            if isinstance(column, str):
                yield column, node["value_type"], operation
    for item in node.values():
        yield from _expression_declarations(item)


def _transform_declarations(normalized, part):
    """Every declared reading of a deterministic transform, with where it is declared."""
    fields = part in ("transform", "output")
    for index, field in enumerate(normalized.get("fields") or ()):
        for column, reading, operation in _expression_declarations(field.get("expression")):
            where = {"field": field["name"]} if fields else {"part": part}
            yield column, reading, {**where, "operation": operation}, ({"field_index": index} if fields else {})


def _reading_contradiction(table, declarations, role, budget):
    """The finding for declared readings that contradict how their columns read, or None.

    ``declarations`` holds ``(column, declared reading, declared by, detail)``. A declaration
    contradicts its column when the column reads as something definite and of another kind,
    and the declared reading does not read every filled cell. A column that is mixed or empty
    has no reading to contradict; a cell it cannot read is the evaluation's finding.
    """
    readings, reads, found = {}, {}, []
    for column, declared, declared_by, detail in declarations:
        if column not in table.columns:
            continue
        if column not in readings:
            readings[column] = _column_cells_reading(table.rows, column, budget)
        kinds, reading = readings[column]
        established = reading["reads_as"]
        if established not in _ESTABLISHED_READINGS or established == _DECLARED_READING_KIND[declared]:
            continue
        if (column, declared) not in reads:
            count = 0
            for row in table.rows:
                budget.check()
                value = row.values[column]
                count += int(not is_no_value(value) and tabular_value_reads_as(value, declared))
            reads[(column, declared)] = count
        filled = sum(kinds.values()) - kinds["blank"]
        if reads[(column, declared)] == filled:
            continue
        entry = {
            "column": column, "declared_reading": declared, "declared_by": declared_by,
            "established_reading": {
                "reads_as": established, "cells": {kind: count for kind, count in kinds.items() if count},
            },
            "filled_cells": filled, "cells_the_declared_reading_reads": reads[(column, declared)],
        }
        if declared in ("date", "datetime"):
            formats = date_formats_reading_every_cell(row.values[column] for row in table.rows)
            prefix = column.split(".", 1)[0]
            if formats:
                entry["date_formats_that_read_every_cell"] = formats
                if prefix in budget.datasets:
                    entry["declare_a_format_in"] = {
                        "dataset": prefix, "column": _column_name_after_prefix(column),
                    }
        found.append((entry, detail))
    if not found:
        return None
    first, detail = found[0]
    return TabularRelationalError("relational_reading_contradicted", detail={
        "check": "declared_reading", "role": role, "category": first["established_reading"]["reads_as"],
        "expected_type": first["declared_reading"], "missing_count": len(found),
        "value_count": first["filled_cells"],
        "unreadable_value_count": first["filled_cells"] - first["cells_the_declared_reading_reads"],
        **detail,
    }, feedback={
        "declarations_that_contradict_the_column_reading": [
            entry for entry, _detail in found
        ][:MODEL_FEEDBACK_MAX_NAMES],
        "rule_broken": _READING_CONTRADICTED_RULE,
    })


def _cumulative_sum(step, table, budget):
    requested = [*step["partition_by"], step["order_by"], step["value"]]
    _require_columns(table.columns, requested, "cumulative_input", budget, step)
    predicate = _precise_spec(_predicate_spec(step["include_when"]), table.columns)
    contradiction = _reading_contradiction(
        table, list(_transform_declarations(predicate, "include_when")), "cumulative_include", budget,
    )
    if contradiction is not None:
        raise contradiction
    output_columns = table.columns + (
        f'{step["id"]}.cumulative_value', f'{step["id"]}.cumulative_status',
    )
    result_by_position = {}
    groups = defaultdict(list)
    not_dates, not_date_kinds, first_not_date = 0, defaultdict(int), None
    for position, row in enumerate(table.rows):
        budget.check()
        keep = evaluate_tabular_transformation_row(predicate, row.values)["keep"]
        if type(keep) is not bool:
            raise TabularRelationalError(
                "relational_boolean_invalid",
                detail={"check": "cumulative_include", "value_index": position},
            )
        if not keep:
            calculated = RelationalRow({
                **row.values,
                f'{step["id"]}.cumulative_value': None,
                f'{step["id"]}.cumulative_status': "excluded",
            }, row.lineage)
            budget.check()
            budget.account(calculated.values)
            budget.account(calculated.lineage)
            result_by_position[position] = calculated
            continue
        partition = []
        for column in step["partition_by"]:
            value = row.values[column]
            if value in (None, ""):
                partition = None
                break
            partition.append(_typed_key(value, "cumulative_partition", position))
        if partition is None:
            calculated = RelationalRow({
                **row.values,
                f'{step["id"]}.cumulative_value': None,
                f'{step["id"]}.cumulative_status': "unknown_partition",
            }, row.lineage)
            budget.check()
            budget.account(calculated.values)
            budget.account(calculated.lineage)
            result_by_position[position] = calculated
            continue
        if row.values[step["order_by"]] in (None, ""):
            calculated = RelationalRow({
                **row.values,
                f'{step["id"]}.cumulative_value': None,
                f'{step["id"]}.cumulative_status': "unknown_order",
            }, row.lineage)
            budget.check()
            budget.account(calculated.values)
            budget.account(calculated.lineage)
            result_by_position[position] = calculated
            continue
        try:
            date_value = _date(row.values[step["order_by"]])
        except TabularRelationalError:
            # Counted to the end, so one finding states the whole column.
            not_dates += 1
            not_date_kinds[tabular_value_kind(row.values[step["order_by"]])] += 1
            first_not_date = position if first_not_date is None else first_not_date
            continue
        groups[tuple(partition)].append((date_value, position, row))
    if not_dates:
        raise TabularRelationalError("relational_date_invalid", detail={
            "check": "cumulative_order", "value_index": first_not_date,
            "unreadable_value_count": not_dates, "value_count": len(table.rows),
        }, feedback={
            "column": step["order_by"], "rows": len(table.rows),
            "rows_not_read_as_a_date": not_dates,
            "empty_cells_are": "no value: the row gets cumulative_status unknown_order",
            "kinds_of_the_other_cells": dict(sorted(not_date_kinds.items())),
            "a_date_is": "a date cell, or ISO 8601 text that begins YYYY-MM-DD",
        })
    for group in groups.values():
        group.sort(key=lambda item: (item[0], item[1]))
        running = Decimal(0)
        unknown = False
        prefix_lineage = []
        for _date_value, positions in _date_peer_groups(group):
            contribution = Decimal(0)
            peers = []
            for position, row in positions:
                budget.check()
                amount = _decimal(row.values[step["value"]], role="cumulative_value", position=position)
                if amount is None:
                    unknown = True
                else:
                    contribution = _precise_add(contribution, amount)
                peers.append((position, row))
            running = _precise_add(running, contribution)
            prefix_lineage.extend(
                source for _position, row in positions for source in row.lineage
            )
            for position, row in peers:
                calculated = RelationalRow({
                    **row.values,
                    f'{step["id"]}.cumulative_value': None if unknown else format(running, "f"),
                    f'{step["id"]}.cumulative_status': "unknown_amount" if unknown else "complete",
                }, tuple(sorted(set(prefix_lineage + list(row.lineage)))))
                budget.check()
                budget.account(calculated.values)
                budget.account(calculated.lineage)
                result_by_position[position] = calculated
    result = []
    for position, row in enumerate(table.rows):
        budget.check()
        calculated = result_by_position[position]
        budget.append(result, RelationalRow(calculated.values, tuple(dict.fromkeys(calculated.lineage))))
    return budget.table(output_columns, result)


def _date_peer_groups(group):
    current_date = None
    positions = []
    for date_value, position, row in group:
        if current_date is not None and date_value != current_date:
            yield current_date, positions
            positions = []
        current_date = date_value
        positions.append((position, row))
    if current_date is not None:
        yield current_date, positions


def _lineage(ranges):
    grouped = defaultdict(list)
    for alias, document_id, sheet, row in ranges:
        grouped[(alias, document_id, sheet)].append(row)
    result = []
    for (alias, document_id, sheet), values in sorted(grouped.items()):
        spans = []
        for value in sorted(set(values)):
            if spans and value == spans[-1][1] + 1:
                spans[-1][1] = value
            else:
                spans.append([value, value])
        result.append({"dataset": alias, "document_id": document_id, "sheet": sheet, "row_ranges": spans})
    return result


# The values the engine writes to the status column of each operation that adds one. The
# column rules state them, and they are pinned to the runtime by a functional test.
RELATIONAL_STATUS_VALUES = {
    "allocate": ("allocation_status", (
        "complete", "unknown_no_detail", "unknown_missing_amount", "unknown_weight",
        "unknown_nonpositive_denominator",
    )),
    "cumulative_sum": ("cumulative_status", (
        "complete", "excluded", "unknown_partition", "unknown_order", "unknown_amount",
    )),
}


def _literal_text(value):
    """The text a comparison operand states outright, or None when it is not a text literal."""
    if isinstance(value, dict) and set(value) == {"value"}:
        value = value["value"]
    return value if isinstance(value, str) else None


def status_values_never_held(expression, status_columns):
    """Comparisons of an engine status column with text that column never holds.

    Yields ``(column, text)`` for each. The engine writes a closed set of values to
    ``allocation_status`` and ``cumulative_status``, so such a comparison is the same for every
    row whatever the data (from 0.261.549). In one test run a program tested
    ``allocation_status`` against ``ALLOCATED``: no row matched, every allocation was classed
    as unallocated, and the answer reported no overpayment (run 12, TRE-04).
    """
    if isinstance(expression, list):
        for item in expression:
            yield from status_values_never_held(item, status_columns)
        return
    if not isinstance(expression, dict):
        return
    operation = expression.get("op")
    if operation in ("eq", "ne"):
        for column_side, text_side in (("left", "right"), ("right", "left")):
            column = expression.get(column_side)
            column = column.get("source") if isinstance(column, dict) and set(column) == {"source"} else None
            text = _literal_text(expression.get(text_side))
            if column in status_columns and text is not None and text not in status_columns[column]:
                yield column, text
    elif operation == "in":
        column = expression.get("value")
        column = column.get("source") if isinstance(column, dict) and set(column) == {"source"} else None
        if column in status_columns:
            for item in expression.get("values") or ():
                text = _literal_text(item)
                if text is not None and text not in status_columns[column]:
                    yield column, text
    for item in expression.values():
        yield from status_values_never_held(item, status_columns)


def check_relational_columns(spec, headers, *, findings=None):
    """Reject a column reference no run can satisfy, from complete headers already known.

    With ``findings`` (a list), every missing reference is appended and the check goes on. A
    step the normalizer already faulted is skipped, with every table derived from it.

    ``spec`` is a normalized relational spec. ``headers`` maps a dataset alias to its complete
    ordered native header; a dataset without one, and every table derived from it, is left to the
    runtime check. References are judged by the same propagation the runtime applies, so a plan the
    runtime would accept is never rejected here.
    """
    tables = {
        alias: tuple(f"{alias}.{name}" for name in names)
        for alias, names in headers.items() if isinstance(names, (list, tuple))
    }
    prefixes = (
        frozenset(item["alias"] for item in spec["datasets"]) | frozenset(step["id"] for step in spec["steps"])
    )

    def fail(error):
        if findings is None:
            raise error
        findings.append(error)

    def require(columns, requested, role, where):
        error = _missing_columns_error(columns, requested, role, prefixes, where)
        if error is not None:
            fail(error)

    status_columns = {
        f'{step["id"]}.{RELATIONAL_STATUS_VALUES[step["op"]][0]}': RELATIONAL_STATUS_VALUES[step["op"]][1]
        for step in spec["steps"] if step["op"] in RELATIONAL_STATUS_VALUES
    }

    def require_references(columns, expression, role, where):
        for column, text in status_values_never_held(expression, status_columns) if status_columns else ():
            fail(TabularRelationalError("relational_expression_invalid", detail={
                "check": "status_value_never_held", "role": role, **where,
            }, feedback={
                "column": column, "values_this_column_holds": list(status_columns[column]),
                "value_the_program_compares_it_with": text[:60],
            }))
        # The runtime applies no source-column check to a table without columns.
        if columns:
            require(columns, get_tabular_transformation_source_references(expression), role, where)

    def check_step(position, step):
        operation = step["op"]
        where = {"step_index": position, "step_op": operation}
        if operation == "join":
            left, right = tables.get(step["left"]), tables.get(step["right"])
            effective = step.get("effective")
            if left is not None:
                require(left, [item["left"] for item in step["on"]], "join_left_key", where)
                if effective:
                    require(left, [effective["value"]], "effective_value", where)
            if right is not None:
                require(right, [item["right"] for item in step["on"]], "join_right_key", where)
                if effective:
                    require(right, [effective["start"]], "effective_start", where)
                    require(right, [effective["end"]], "effective_end", where)
            if left is not None and right is not None:
                if step["how"] != "anti" and set(left) & set(right):
                    fail(TabularRelationalError("relational_columns_ambiguous", detail={
                        "check": "join_columns_ambiguous", "step_index": position, "step_op": operation,
                    }))
                tables[step["id"]] = left if step["how"] == "anti" else left + right
            return
        if operation == "allocate":
            left, right = tables.get(step["left"]), tables.get(step["right"])
            if left is not None:
                require(left, [
                    *[item["left"] for item in step["on"]], step["event_key"], step["amount"],
                ], "allocate_left", where)
            if right is not None:
                require(right, [
                    *[item["right"] for item in step["on"]], step["detail_key"],
                    step["weight"], *step["detail_order"],
                ], "allocate_right", where)
            if left is not None and right is not None:
                if set(left) & set(right):
                    fail(TabularRelationalError("relational_columns_ambiguous", detail={
                        "check": "allocate_columns_ambiguous", **where,
                    }))
                tables[step["id"]] = left + right + (
                    f'{step["id"]}.allocated_amount', f'{step["id"]}.allocation_status',
                )
            return
        if operation == "stack":
            # Inputs whose columns are all known are compared by name here; how each reads a
            # column is known only from its rows, so that part waits for the run.
            known = [(name, tables.get(name)) for name in step["inputs"]]
            if all(columns is not None for _name, columns in known):
                error = _stack_shape_error(step, known)
                if error is not None:
                    error.detail = safe_native_detail({**error.detail, **where})
                    fail(error)
                    return
                tables[step["id"]] = _stack_output_columns(step, known[0][1])
            return
        table = tables.get(step["input"])
        if table is None:
            return
        if operation == "aggregate":
            require(table, [item["column"] for item in step["by"]], "aggregate_by", where)
            require(
                table, [item["column"] for item in step["measures"] if "column" in item],
                "aggregate_measure", where,
            )
            tables[step["id"]] = tuple(f'{step["id"]}.{item["name"]}' for item in step["by"] + step["measures"])
            return
        if operation == "split":
            require(table, [step["column"]], "split_input", where)
            tables[step["id"]] = table + (f'{step["id"]}.{step["name"]}',)
            return
        if operation == "cumulative_sum":
            require(table, [
                *step["partition_by"], step["order_by"], step["value"],
            ], "cumulative_input", where)
            require_references(
                table, _predicate_spec(step["include_when"]), "cumulative_include", where,
            )
            tables[step["id"]] = table + (
                f'{step["id"]}.cumulative_value', f'{step["id"]}.cumulative_status',
            )
            return
        expression = step["transform"] if operation in ("derive", "project") else _predicate_spec(step["predicate"])
        require_references(
            table, expression, "filter_predicate" if operation == "filter" else f"{operation}_expression", where,
        )
        if operation == "filter":
            tables[step["id"]] = table
        else:
            added = tuple(f'{step["id"]}.{field["name"]}' for field in _precise_spec(expression)["fields"])
            tables[step["id"]] = table + added if operation == "derive" else added

    for position, step in enumerate(spec["steps"]):
        if findings is None:
            check_step(position, step)
            continue
        try:
            check_step(position, step)
        except (TabularRelationalError, TabularTransformationSpecError):
            # An expression the normalizer already faulted. Its table is left unknown.
            pass
    if findings is not None:
        try:
            require_references(
                tables.get(spec["result"]), spec["output"], "output_expression", {"step_op": "output"},
            )
        except (TabularRelationalError, TabularTransformationSpecError):
            pass
        return
    require_references(tables.get(spec["result"]), spec["output"], "output_expression", {"step_op": "output"})


# A limit or a stop is about the run, not about one step: nothing after it is evaluated.
_PASS_STOPPING_CODES = frozenset({"relational_cancelled", "relational_schema_changed"})


def _stops_the_pass(error):
    code = getattr(error, "code", None)
    return code in _PASS_STOPPING_CODES or (isinstance(code, str) and code.endswith("_limit"))


def _count_refused_rows(error, spec, rows, position, budget):
    """Say how many rows the spec refuses, not only that one did (from 0.261.524).

    One refused row in a thousand and every row refused call for different corrections,
    and the author was told neither. The rows after the first refused one are evaluated
    only to be counted; the first error is the one raised.
    """
    refused = 1
    for row in rows[position + 1:]:
        budget.check()
        try:
            evaluate_tabular_transformation_row(spec, row.values, empty_is_no_value=True)
        except TabularTransformationEvaluationError:
            refused += 1
    detail = dict(error.detail) if isinstance(getattr(error, "detail", None), dict) else {}
    detail.setdefault("unreadable_value_count", refused)
    detail.setdefault("value_count", len(rows))
    error.detail = detail
    return error


def _evaluate_step(step, tables, budget, limits):
    """One step's table and its coverage details, from the tables before it."""
    budget.empty_values = []
    result, details = _evaluate_step_table(step, tables, budget, limits)
    if budget.empty_values:
        # Where an empty cell stood in for a value, stated with the step (from 0.261.524).
        details = {**details, "empty_values": budget.empty_values}
    return result, details


def _evaluate_step_table(step, tables, budget, limits):
    if step["op"] == "join":
        result, details = _join(step, tables[step["left"]], tables[step["right"]], budget)
    elif step["op"] == "allocate":
        result = _allocate(step, tables[step["left"]], tables[step["right"]], budget)
        details = {}
    elif step["op"] == "cumulative_sum":
        result = _cumulative_sum(step, tables[step["input"]], budget)
        details = {}
    elif step["op"] == "split":
        result, details = _split(step, tables[step["input"]], budget)
    elif step["op"] == "stack":
        result, details = _stack(step, tables, budget)
    else:
        table = tables[step["input"]]
        details = {}
        if step["op"] == "aggregate":
            result = _aggregate(step, table, budget)
        else:
            expression = (
                step["transform"] if step["op"] in ("derive", "project")
                else _predicate_spec(step["predicate"])
            )
            normalized = _precise_spec(expression, table.columns)
            contradiction = _reading_contradiction(
                table,
                list(_transform_declarations(normalized, "predicate" if step["op"] == "filter" else "transform")),
                "filter_predicate" if step["op"] == "filter" else f'{step["op"]}_expression', budget,
            )
            if contradiction is not None:
                raise contradiction
            columns = [] if step["op"] == "project" else list(table.columns)
            if step["op"] in ("derive", "project"):
                columns.extend(f'{step["id"]}.{field["name"]}' for field in normalized["fields"])
            _require(len(columns) <= limits.max_columns, "relational_column_limit")
            rows = []
            notes = {}
            for position, row in enumerate(table.rows):
                budget.check()
                try:
                    calculated = evaluate_tabular_transformation_row(
                        normalized, row.values, notes, empty_is_no_value=True,
                    )
                except TabularTransformationEvaluationError as error:
                    raise _count_refused_rows(error, normalized, table.rows, position, budget)
                if step["op"] in ("derive", "project"):
                    budget.append(rows, RelationalRow({
                        **({} if step["op"] == "project" else row.values),
                        **{f'{step["id"]}.{name}': value for name, value in calculated.items()},
                    }, row.lineage))
                elif calculated["keep"]:
                    budget.append(rows, row)
            budget.empty_values = [
                {"field": name, "rows": count, "of": len(table.rows)} for name, count in notes.items()
            ]
            if step["op"] == "filter" and table.rows and not rows:
                details = {"observation": _filter_observation(step, normalized, table)}
            result = budget.table(columns, rows)
    return result, details


# What a filter that keeps none of the rows it is given says about them (from 1.0.46), in the
# step's coverage and from there in the step result. The code is closed. Outside the data
# range: what the filter asks of a row lies past what its columns hold, so no row could meet
# it. Matched no rows: anything else.
FILTER_OUTSIDE_DATA_RANGE = "filter_outside_data_range"
FILTER_MATCHED_NO_ROWS = "filter_matched_no_rows"
FILTER_OBSERVATION_CODES = (FILTER_OUTSIDE_DATA_RANGE, FILTER_MATCHED_NO_ROWS)
# The reading a range is stated in: a comparison's own ordered value_type, or for a comparison
# without one, how its column reads (a date column as instants, so times are kept).
_RANGE_READING = {"number": "number", "integer": "number", "date": "date", "datetime": "datetime"}
_COLUMN_RANGE_READING = {"number": "number", "date": "datetime"}
_RANGE_NAMES = {"number": ("lowest", "highest"), "date": ("earliest", "latest"), "datetime": ("earliest", "latest")}
# What a comparison asks of its column when the column is written on its right.
_COLUMN_ON_THE_RIGHT = {"eq": "eq", "ne": "ne", "lt": "gt", "lte": "gte", "gt": "lt", "gte": "lte"}
_NOT_WRITTEN = object()


def _written_value(operand):
    """The value an operand writes in the program, or ``_NOT_WRITTEN`` for one read or computed."""
    if isinstance(operand, dict):
        operand = operand["value"] if set(operand) == {"value"} else _NOT_WRITTEN
    if operand is None or isinstance(operand, (dict, list)):
        return _NOT_WRITTEN
    return operand


def _filter_conditions(node, columns):
    """What a filter predicate asks of a row, as a tree of ``all`` and ``any``.

    A leaf is a comparison of one column with values the program writes: ``eq``, ``ne``,
    ``lt``, ``lte``, ``gt`` or ``gte`` with the column on one side and a value on the other, or
    ``in`` with the column and its values. Anything else (``not``, ``case``, two columns, a
    computed value) is a leaf no range answers.

    Each node is a pair: ``("all" | "any", [nodes])``, ``("compare", leaf)`` or
    ``("other", None)``.
    """
    if not isinstance(node, dict):
        return ("other", None)
    operation = node.get("op")
    if operation in ("all", "any"):
        return (operation, [_filter_conditions(item, columns) for item in node.get("values") or ()])
    if operation in _TYPED_COMPARISONS:
        for side, other, asks in (
            ("left", "right", operation), ("right", "left", _COLUMN_ON_THE_RIGHT[operation]),
        ):
            column, value = _direct_column(node.get(side)), _written_value(node.get(other))
            if column in columns and value is not _NOT_WRITTEN:
                return ("compare", {
                    "column": column, "operation": asks, "values": [value],
                    "value_type": node.get("value_type") or "",
                })
    elif operation == "in":
        column = _direct_column(node.get("value"))
        values = [_written_value(item) for item in node.get("values") or ()]
        if column in columns and values and all(value is not _NOT_WRITTEN for value in values):
            return ("compare", {"column": column, "operation": "in", "values": values, "value_type": ""})
    return ("other", None)


def _condition_leaves(condition):
    if condition[0] == "compare":
        yield condition[1]
    elif condition[0] in ("all", "any"):
        for item in condition[1]:
            yield from _condition_leaves(item)


def _excluded(condition):
    """Whether no row could meet what a filter asks, from its columns' ranges alone."""
    if condition[0] == "compare":
        return condition[1].get("outside_data_range") is True
    if condition[0] == "all":
        return any(_excluded(item) for item in condition[1])
    if condition[0] == "any":
        return bool(condition[1]) and all(_excluded(item) for item in condition[1])
    return False


def _read_in(value, reading):
    """``value`` in an ordered reading, or None where that reading does not read it."""
    try:
        return read_tabular_comparison_value(value, reading)
    except (TabularTransformationEvaluationError, TypeError, ValueError, ArithmeticError):
        return None


def _outside_range(leaf, reading, lowest, highest):
    """Whether no value from ``lowest`` to ``highest`` meets one comparison, or None when unknown.

    A comparison with an ordered value_type is ordered in that reading. One without (text
    equality, ``in``) compares written values, and only equality is answered: a cell equal to
    a written value reads as the same date or number, so a value past the range is in no row.
    """
    operation, typed = leaf["operation"], leaf["value_type"] in _RANGE_READING
    if not typed and operation not in ("eq", "in"):
        return None
    if typed and operation not in ("eq", "lt", "lte", "gt", "gte"):
        return None
    read = [_read_in(value, reading) for value in leaf["values"]]
    if any(value is None for value in read):
        return None
    try:
        if operation in ("eq", "in"):
            return all(value < lowest or value > highest for value in read)
        value = read[0]
        return {
            "lt": lowest >= value, "lte": lowest > value, "gt": highest <= value, "gte": highest < value,
        }[operation]
    except TypeError:
        # An instant with a time zone offset and one without cannot be ordered.
        return None


def _filter_observation(step, normalized, table):
    """The typed observation of a filter that kept none of the rows it was given (from 1.0.46).

    For each column the filter compares with values the program writes: the values it asks
    for and, for a column that reads as dates, times or numbers, the lowest and highest value
    its cells hold, in the reading the comparison used. Run 16 (FAA-02): a filter on a day the
    data does not hold kept 0 of 300 rows, and nothing told the answer which days it holds.
    Before, ``kept_no_rows`` (from 0.261.546) gave the range of typed comparisons only, with
    no code, and nothing past the calculation's own coverage read it.
    """
    condition = _filter_conditions(normalized["fields"][0]["expression"], set(table.columns))
    return filter_conditions_observation(condition, table.rows, step["id"])


def filter_conditions_observation(condition, rows, step_id):
    """The typed observation of a condition that kept none of ``rows`` (from 1.0.58).

    ``condition`` is the tree ``_filter_conditions`` builds (a relational filter) or
    ``functions_tabular_csv_query.tabular_csv_query_conditions`` builds (a native query's row
    expression); ``rows`` are ``RelationalRow`` values. One reading for both, so a date a
    query writes is compared with what its column holds exactly as a calculation's filter is.
    """
    groups, reads_as = {}, {}
    for leaf in _condition_leaves(condition):
        reading = _RANGE_READING.get(leaf["value_type"])
        if reading is None:
            if leaf["column"] not in reads_as:
                reads_as[leaf["column"]] = _column_cells_reading(rows, leaf["column"])[1]["reads_as"]
            reading = _COLUMN_RANGE_READING.get(reads_as[leaf["column"]], reads_as[leaf["column"]])
        groups.setdefault((leaf["column"], reading), []).append(leaf)
    ranged = {
        key: {"lowest": None, "highest": None, "read": 0, "empty": 0, "not_read": 0, "unordered": False}
        for key in groups if key[1] in _RANGE_NAMES
    }
    for row in rows:
        for (column, reading), held in ranged.items():
            value = row.values[column]
            if is_no_value(value):
                held["empty"] += 1
                continue
            found = _read_in(value, reading)
            if found is None:
                held["not_read"] += 1
                continue
            held["read"] += 1
            try:
                held["lowest"] = found if held["lowest"] is None else min(held["lowest"], found)
                held["highest"] = found if held["highest"] is None else max(held["highest"], found)
            except TypeError:
                # An instant with a time zone offset and one without cannot be ordered.
                held["unordered"] = True
    for (column, reading), asked in groups.items():
        held = ranged.get((column, reading))
        if held is not None and held["read"] and not held["unordered"]:
            for leaf in asked:
                outside = _outside_range(leaf, reading, held["lowest"], held["highest"])
                if outside is not None:
                    leaf["outside_data_range"] = outside
    described = []
    for (column, reading), asked in list(groups.items())[:MODEL_FEEDBACK_MAX_NAMES]:
        asks = []
        for leaf in asked:
            entry = {"operation": leaf["operation"]}
            if leaf["operation"] == "in":
                entry["values"] = leaf["values"][:MODEL_FEEDBACK_MAX_NAMES]
                if len(leaf["values"]) > MODEL_FEEDBACK_MAX_NAMES:
                    entry["value_count"] = len(leaf["values"])
            else:
                entry["value"] = leaf["values"][0]
            if leaf["value_type"]:
                entry["value_type"] = leaf["value_type"]
            if "outside_data_range" in leaf:
                entry["outside_data_range"] = leaf["outside_data_range"]
            asks.append(entry)
        item = {"column": column, "read_as": reading, "filter_asks": asks}
        held = ranged.get((column, reading))
        if held is not None:
            if held["read"] and not held["unordered"]:
                low, high = _RANGE_NAMES[reading]
                item["data_range"] = {
                    low: tabular_comparison_value_text(held["lowest"]),
                    high: tabular_comparison_value_text(held["highest"]),
                }
            elif held["unordered"]:
                item["instants_mix_time_zone_offsets"] = True
            item.update(cells_read=held["read"], empty_cells=held["empty"], cells_not_read=held["not_read"])
        described.append(item)
    return {
        "code": FILTER_OUTSIDE_DATA_RANGE if _excluded(condition) else FILTER_MATCHED_NO_ROWS,
        "step": step_id, "rows_given": len(rows), "rows_kept": 0,
        "columns_compared": described,
    }


def relational_program_findings(value, document_ids=None, headers=None, *, allow_unread=False):
    """Every finding one pass over a program makes before any file is read, in program order.

    Empty for a program the two checks accept. A program that cannot be read at all gives the
    one finding that says so.
    """
    findings = []
    try:
        spec = normalize_relational_spec(value, document_ids, allow_unread=allow_unread, findings=findings)
        if headers is not None:
            check_relational_columns(spec, headers, findings=findings)
    except TabularRelationalError as error:
        findings.append(error)
    return findings


def _size_limit_feedback(error, spec, tables, sources, diagnostics, budget, limits, max_seconds):
    """What a program that reached a size or time limit is told: the rows its steps produced.

    Counts and the program's own step names only (from 0.261.546). Before, a limit ended the
    step without a word to the author, who could not see which step multiplied the rows.
    """
    position = budget.position
    running = spec["steps"][position] if type(position) is int and position < len(spec["steps"]) else None
    feedback = {
        "limit_reached": error.code,
        "limits": {
            "rows_in_one_table": limits.max_total_rows, "bytes_held": limits.max_source_bytes,
            **({"seconds": max_seconds} if max_seconds is not None else {}),
        },
        "rows_read_from_each_dataset": {item["dataset"]: item["row_count"] for item in sources},
        "rows_after_each_finished_step": [
            {"step": item["step_id"], "op": item["operation"], "rows": item["row_count"]}
            for item in diagnostics[-MAX_RELATIONAL_STEPS:]
        ],
    }
    if running is not None and len(diagnostics) <= position:
        names = relational_step_inputs(running)
        feedback["step_running_when_reached"] = {
            "step": running["id"], "op": running["op"],
            "rows_in_each_input": {name: len(tables[name].rows) for name in names if name in tables},
        }
    return feedback


def _date_format_unread(alias, names, declared_formats, unread_dates, raw_rows, kinds, point_only):
    """The finding for declared date columns with cells their format does not read.

    For each column: its format, how many cells it did not read and what kinds they are, how
    the column reads, and the formats of the preparation's closed list that read every cell.
    No cell value.
    """
    described = []
    for name in names:
        counts = unread_dates[name]
        described.append({
            "column": name, "format": declared_formats[name], "rows": len(raw_rows),
            "filled_cells": len(raw_rows) - counts["empty"], "cells_not_read": counts["unread"],
            "empty_cells": counts["empty"],
            "kinds_of_the_cells_not_read": dict(sorted(counts["kinds"].items())),
            "reads_as": tabular_column_reading(kinds[name], point_only[name])["reads_as"],
            "formats_that_read_every_cell": date_formats_reading_every_cell(
                values[name] for _number, values in raw_rows
            ),
        })
    first = unread_dates[names[0]]
    return TabularRelationalError("relational_date_format_unread", detail={
        "check": "date_format", "role": "date_format_column", "category": "declared_date_format",
        "missing_count": len(names), "value_index": first["first"],
        "unreadable_value_count": first["unread"], "value_count": len(raw_rows),
    }, feedback={
        "dataset": alias,
        "columns_whose_cells_the_declared_format_does_not_read": described[:MODEL_FEEDBACK_MAX_NAMES],
        "a_date_format_is": DATE_FORMAT_GRAMMAR,
        "rule_broken": "Every filled cell of a column with a declared date format is written in that format.",
    })


def _comma_decimal_contradiction(alias, names, kinds, point_only):
    """The finding for a decimal comma declared over columns some cell writes with a point only."""
    described = []
    for name in names:
        counted = kinds[name]
        reading = tabular_column_reading(counted, point_only[name])
        described.append({
            "column": name, "declared_reading": "decimal comma (comma_decimal_columns)",
            "established_reading": {
                "reads_as": reading["reads_as"],
                **({"decimal_mark": "."} if not counted["comma_decimal_text"] else {}),
                "cells": {kind: count for kind, count in counted.items() if count},
            },
            "filled_cells": sum(counted.values()) - counted["blank"],
            "cells_only_a_decimal_point_reads": point_only[name],
            "cells_only_a_decimal_comma_reads": counted["comma_decimal_text"],
        })
    first = described[0]
    return TabularRelationalError("relational_reading_contradicted", detail={
        "check": "declared_reading", "role": "comma_decimal_column",
        "category": first["established_reading"]["reads_as"], "expected_type": "decimal_comma",
        "missing_count": len(described), "value_count": first["filled_cells"],
        "unreadable_value_count": first["cells_only_a_decimal_point_reads"],
    }, feedback={
        "dataset": alias,
        "declarations_that_contradict_the_column_reading": described[:MODEL_FEEDBACK_MAX_NAMES],
        "rule_broken": _READING_CONTRADICTED_RULE,
    })


def calculate_relational_sources(
    spec, datasets, *, limits, cancel_requested=None, allow_unread=False, findings=None,
    max_seconds=None,
):
    """Compute from complete authorized tables without models or persistent effects.

    With ``findings`` (a list), a step the data refuses is appended to it and every step that
    does not read that step is still evaluated, so one pass states every such step. The first
    finding is then raised as it is without the list.

    Each dataset is (columns, (row_number, values) rows, sheet), or a caller-owned
    context-manager factory returning that tuple. Factories are opened one at a
    time; the caller owns authorization and byte/workbook limits.
    """
    spec = normalize_relational_spec(spec, allow_unread=allow_unread)
    read = result_datasets(spec)
    if set(datasets) != {item["alias"] for item in spec["datasets"]}:
        # The preparation fixed each dataset's name. A program that names one differently is
        # told the names, like any other finding (from 0.261.540; before, the step ended).
        raise TabularRelationalError(
            "relational_selection_invalid", detail={
                "check": "dataset_names_mismatch",
                "missing_count": len(set(datasets) - {item["alias"] for item in spec["datasets"]}),
                "value_count": len(datasets),
            }, feedback={
                "dataset_names_prepared": sorted(datasets)[:MODEL_FEEDBACK_MAX_NAMES],
                "dataset_names_in_the_program": [
                    item["alias"] for item in spec["datasets"]
                ][:MODEL_FEEDBACK_MAX_NAMES],
            },
        )
    _require(len(datasets) <= limits.max_sources, "relational_source_limit")
    budget = _Budget(limits, cancel_requested)
    budget.prefixes = (
        frozenset(item["alias"] for item in spec["datasets"]) | frozenset(step["id"] for step in spec["steps"])
    )
    budget.datasets = frozenset(item["alias"] for item in spec["datasets"])
    tables = {}
    sources = []
    total_rows = 0
    for selected in spec["datasets"]:
        alias = selected["alias"]
        loader = datasets[alias]
        with loader() if callable(loader) else nullcontext(loader) as data:
            columns, raw_rows, sheet = data
            _require(len(columns) == len(set(columns)), "relational_columns_ambiguous")
            _require(not selected.get("columns") or list(columns) == selected["columns"], "relational_schema_changed")
            qualified = tuple(f"{alias}.{name}" for name in columns)
            _require(all(len(name) <= 128 for name in qualified), "relational_column_limit")
            comma_decimal = frozenset(selected.get("comma_decimal_columns") or ())
            undeclared = _missing_columns_error(
                qualified, [f"{alias}.{name}" for name in sorted(comma_decimal - set(columns))],
                "comma_decimal_column", budget.prefixes, {},
            )
            if undeclared is not None:
                raise undeclared
            declared_formats = {item["column"]: item["format"] for item in selected.get("date_formats") or ()}
            undeclared = _missing_columns_error(
                qualified, [f"{alias}.{name}" for name in sorted(set(declared_formats) - set(columns))],
                "date_format_column", budget.prefixes, {},
            )
            if undeclared is not None:
                raise undeclared
            date_formats = {name: compile_date_format(text) for name, text in declared_formats.items()}
            rows = []
            raw_rows = list(raw_rows)
            # The decimal mark the whole column determines (from 0.261.524), the same for
            # every program over this table. Only text cells can decide it.
            kinds = {name: dict.fromkeys(TABULAR_VALUE_KINDS, 0) for name in columns}
            point_only = dict.fromkeys(columns, 0)
            # Each declared date column, read under its format before any step (from 1.0.11).
            unread_dates = {
                name: {"empty": 0, "unread": 0, "first": None, "kinds": defaultdict(int)} for name in date_formats
            }
            for position, (number, values) in enumerate(raw_rows):
                budget.check()
                _require(isinstance(values, dict) and set(values) == set(columns), "relational_schema_changed")
                for name in columns:
                    cell = values[name]
                    kinds[name][tabular_value_kind(cell)] += 1
                    point_only[name] += int(isinstance(cell, str) and tabular_text_reads_only_with_a_point(cell))
                for name, compiled in date_formats.items():
                    cell, counts = values[name], unread_dates[name]
                    if is_no_value(cell):
                        counts["empty"] += 1
                    elif read_date_with_format(cell, compiled) is None:
                        counts["unread"] += 1
                        counts["kinds"][tabular_value_kind(cell)] += 1
                        counts["first"] = position if counts["first"] is None else counts["first"]
            not_read = [name for name in date_formats if unread_dates[name]["unread"]]
            if not_read:
                raise _date_format_unread(
                    alias, not_read, declared_formats, unread_dates, raw_rows, kinds, point_only,
                )
            # A decimal comma declared over a column that some cell writes with a point only
            # contradicts how the column reads (from 1.0.11). Before, the first such cell ended
            # the calculation with "Numeric value is invalid" and nothing else.
            contradicted = [name for name in sorted(comma_decimal) if point_only[name]]
            if contradicted:
                raise _comma_decimal_contradiction(alias, contradicted, kinds, point_only)
            from_table = frozenset(
                name for name in columns
                if tabular_column_reading(kinds[name], point_only[name]).get("decimal_mark") == ","
            ) - comma_decimal - frozenset(date_formats)
            comma_decimal = comma_decimal | from_table
            for number, values in raw_rows:
                budget.check()
                _require(isinstance(number, int) and not isinstance(number, bool) and number >= 1)
                _require(set(values) == set(columns), "relational_schema_changed")
                if comma_decimal or date_formats:
                    # The declared reading, applied once. Text that writes no number at all is
                    # left as it is. No column read with a comma holds a cell only a point
                    # reads: that is the finding above.
                    values = dict(values)
                    for name in comma_decimal:
                        _point, declared = tabular_number_readings(values[name])
                        if declared is not None:
                            values[name] = format(declared, "f")
                    # A date in a declared format is held as the ISO 8601 text it writes, so a
                    # join, a comparison, a date operation, a measure and a running total all
                    # read it alike.
                    for name, compiled in date_formats.items():
                        if not is_no_value(values[name]):
                            values[name] = iso_date_text(
                                read_date_with_format(values[name], compiled), compiled.has_time,
                            )
                budget.append(rows, RelationalRow(
                    {f"{alias}.{name}": values[name] for name in columns},
                    ((alias, selected["document_id"], sheet or "", number),),
                ))
                total_rows += 1
                _require(total_rows <= limits.max_total_rows, "relational_row_limit")
        tables[alias] = budget.table(qualified, rows)
        sources.append({
            "dataset": alias, "document_id": selected["document_id"], "sheet": sheet,
            # Whether the result derives from this table. A table that is declared and not
            # read is reported here and in ``sources_not_read``, never counted as read.
            "read_by_result": alias in read,
            "row_count": len(rows), "columns": list(columns),
            "selection": {name: selected[name] for name in ("header_row", "cell_range", "table_id") if name in selected},
            **({"comma_decimal_columns": sorted(comma_decimal)} if comma_decimal else {}),
            **({"comma_decimal_columns_read_from_the_table": sorted(from_table)} if from_table else {}),
            **({"date_formats": [
                {"column": name, "format": text} for name, text in declared_formats.items()
            ]} if declared_formats else {}),
            "schema_sha256": hashlib.sha256(json.dumps(list(columns)).encode()).hexdigest(),
        })
    diagnostics = []
    refused = set()
    # The program's time starts with its first step, after the tables are read.
    budget.deadline = None if max_seconds is None else budget.monotonic() + max_seconds
    try:
        return _evaluate_program(spec, tables, sources, total_rows, diagnostics, refused, budget, limits, findings)
    except TabularRelationalError as error:
        if error.code in PROGRAM_SIZE_LIMIT_CODES and error.feedback is None:
            error.feedback = _size_limit_feedback(
                error, spec, tables, sources, diagnostics, budget, limits, max_seconds,
            )
        raise


def _evaluate_program(spec, tables, sources, total_rows, diagnostics, refused, budget, limits, findings):
    """Every step and the output of a program whose tables are loaded."""
    for position, step in enumerate(spec["steps"]):
        budget.check()
        budget.position = position
        if findings is not None:
            if refused.intersection(relational_step_inputs(step)):
                refused.add(step["id"])
                continue
            try:
                with _locating("step_evaluation", step["op"], position):
                    result, details = _evaluate_step(step, tables, budget, limits)
            except (TabularRelationalError, TabularTransformationEvaluationError) as error:
                if _stops_the_pass(error):
                    raise
                findings.append(error)
                refused.add(step["id"])
                continue
            tables[step["id"]] = result
            diagnostics.append({"step_id": step["id"], "operation": step["op"], "row_count": len(result.rows), **details})
            continue
        with _locating("step_evaluation", step["op"], position):
            result, details = _evaluate_step(step, tables, budget, limits)
        tables[step["id"]] = result
        diagnostics.append({"step_id": step["id"], "operation": step["op"], "row_count": len(result.rows), **details})
    if findings:
        raise findings[0]
    final = tables[spec["result"]]
    records, lineage = [], []
    output_notes = {}
    with _locating("output_evaluation", "output"):
        projection = _precise_spec(spec["output"], final.columns)
        contradiction = _reading_contradiction(
            final, list(_transform_declarations(projection, "output")), "output_expression", budget,
        )
        if contradiction is not None:
            raise contradiction
        for index, row in enumerate(final.rows, 1):
            budget.check()
            try:
                record = evaluate_tabular_transformation_row(
                    projection, row.values, output_notes, empty_is_no_value=True,
                )
            except TabularTransformationEvaluationError as error:
                raise _count_refused_rows(error, projection, final.rows, index - 1, budget)
            source_rows = {"result_row": index, "sources": _lineage(row.lineage)}
            budget.account(record)
            budget.account(source_rows)
            records.append(record)
            lineage.append(source_rows)
    return {
        "records": records, "lineage": lineage,
        "columns": [
            # A field that does not say whether it may be empty is not refused an empty value
            # when it is evaluated, so the column says what the records hold.
            {"name": field["name"], "value_type": "string" if field["type"] == "date" else field["type"],
             "nullable": field["nullable"] if "nullable" in field else any(
                 record[field["name"]] is None for record in records
             )}
            for field in projection["fields"]
        ],
        "coverage": {"version": spec["version"], "sources": sources, "steps": diagnostics,
                     "operation_spec": deepcopy(spec),
                     "operation_sha256": hashlib.sha256(
                         json.dumps(spec, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                     ).hexdigest(),
                     "sources_not_read": [
                         {"dataset": item["dataset"], "document_id": item["document_id"]}
                         for item in sources if not item["read_by_result"]
                     ],
                     **({"output_empty_values": [
                         {"field": name, "rows": count, "of": len(final.rows)}
                         for name, count in output_notes.items()
                     ]} if output_notes else {}),
                     "input_rows": total_rows, "output_rows": len(records), "complete": True},
    }
