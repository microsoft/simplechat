# functions_tabular_transformations.py
"""Bounded transformation specifications for tabular generated outputs."""

from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
from decimal import (
    Context,
    Decimal,
    DecimalException,
    DivisionByZero,
    Inexact,
    InvalidOperation,
    Overflow,
    ROUND_HALF_EVEN,
    ROUND_HALF_UP,
    Underflow,
    localcontext,
)
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
import math
import re
import unicodedata


TABULAR_TRANSFORMATION_SPEC_VERSION = "tabular-transform-v1"
TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION = "tabular-transform-v2"
TABULAR_TRANSFORMATION_SPEC_VERSIONS = frozenset({
    TABULAR_TRANSFORMATION_SPEC_VERSION,
    TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION,
})
TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC = "deterministic"
TABULAR_TRANSFORMATION_FIELD_MODE_SEMANTIC = "semantic"
TABULAR_TRANSFORMATION_FIELD_MODE_HYBRID = "hybrid"
TABULAR_TRANSFORMATION_FIELD_MODES = frozenset({
    TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC,
    TABULAR_TRANSFORMATION_FIELD_MODE_SEMANTIC,
    TABULAR_TRANSFORMATION_FIELD_MODE_HYBRID,
})

TABULAR_TRANSFORMATION_MAX_FIELDS = 200
# The columns a transformation may read: its input's, which the caller bounds (a calculation's
# table holds up to 500 from 1.0.55). Not the fields it writes: a derive step over a join of
# more than 200 columns was refused before it was read. A worksheet's width bounds it here.
TABULAR_TRANSFORMATION_MAX_SOURCE_FIELDS = 16384
TABULAR_TRANSFORMATION_MAX_FIELD_NAME_LENGTH = 128
TABULAR_TRANSFORMATION_MAX_EXPRESSION_DEPTH = 24
TABULAR_TRANSFORMATION_MAX_EXPRESSION_STEPS = 2000
TABULAR_TRANSFORMATION_MAX_BRANCHES = 100
TABULAR_TRANSFORMATION_MAX_LIST_ITEMS = 200
TABULAR_TRANSFORMATION_MAX_STRING_LENGTH = 4096
TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS = Decimal("1e18")
TABULAR_TRANSFORMATION_DECIMAL_PRECISION = 64
TABULAR_TRANSFORMATION_MAX_DECIMAL_EXPONENT = 128
TABULAR_TRANSFORMATION_MAX_NUMERIC_TEXT_LENGTH = 256
TABULAR_TRANSFORMATION_MAX_ROUND_SCALE = 12
TABULAR_TRANSFORMATION_MAX_ROUND_RATIO_BITS = 4096
TABULAR_TRANSFORMATION_MAX_JSON_INTEGER = (1 << 53) - 1
TABULAR_TRANSFORMATION_ROUNDING_MODES = {
    "half_up": ROUND_HALF_UP,
    "half_even": ROUND_HALF_EVEN,
}
TABULAR_TRANSFORMATION_INTERNAL_FIELD_PREFIX = "__simplechat"
TABULAR_TRANSFORMATION_INTERNAL_FIELD_NAMES = frozenset({
    "source_row_number",
    "source_row_identity",
})

TABULAR_TRANSFORMATION_COMPARISON_OPS = frozenset({"eq", "ne", "lt", "lte", "gt", "gte"})
TABULAR_TRANSFORMATION_BOOLEAN_OPS = frozenset({"all", "any", "not"})
TABULAR_TRANSFORMATION_ARITHMETIC_OPS = frozenset({"add", "subtract", "multiply", "divide"})
# Operations of the precise grammar only. ``date_diff`` and ``date_add`` are the whole of date
# arithmetic: a difference is a number and a shifted date is a date, so a date never has to
# stand in for a number.
TABULAR_TRANSFORMATION_DATE_OPS = frozenset({"date_diff", "date_add"})
# ``months`` and ``weekdays`` from 1.0.55: a due date a month on, and a deadline in working days
# (Monday to Friday; a holiday is the program's to leave out with a table of them).
TABULAR_TRANSFORMATION_DATE_UNITS = frozenset({"days", "seconds", "months", "weekdays"})
# A date's period and a part of it (from 1.0.55): ``date_trunc`` is the first day of the
# period that holds the date, ``date_part`` one number of it. Totals by month or quarter, and
# a weekday, could not be computed: date_diff and date_add cannot bucket a date.
TABULAR_TRANSFORMATION_DATE_PERIOD_OPS = frozenset({"date_trunc", "date_part"})
TABULAR_TRANSFORMATION_DATE_TRUNC_UNITS = ("day", "week", "month", "quarter", "year")
TABULAR_TRANSFORMATION_DATE_PARTS = ("year", "quarter", "month", "day", "iso_week", "weekday")
# Text and number functions of the precise grammar (from 1.0.55). A key built from two columns,
# a label, a code read from part of a cell, an absolute amount and the smaller of two quantities
# could not be computed, or only through a case expression for each.
TABULAR_TRANSFORMATION_ONE_VALUE_OPS = frozenset({"abs", "lower", "upper", "trim", "length"})
TABULAR_TRANSFORMATION_VALUES_OPS = frozenset({"concat", "least", "greatest"})
TABULAR_TRANSFORMATION_TEXT_TEST_OPS = frozenset({"contains", "starts_with", "ends_with"})
TABULAR_TRANSFORMATION_FUNCTION_OPS = frozenset({
    *TABULAR_TRANSFORMATION_ONE_VALUE_OPS, *TABULAR_TRANSFORMATION_VALUES_OPS,
    *TABULAR_TRANSFORMATION_TEXT_TEST_OPS, "substring",
})
TABULAR_TRANSFORMATION_PRECISE_OPS = frozenset({
    "round", *TABULAR_TRANSFORMATION_DATE_OPS, *TABULAR_TRANSFORMATION_DATE_PERIOD_OPS,
    *TABULAR_TRANSFORMATION_FUNCTION_OPS,
})
# What an aggregate measure reads its column as. ``sum`` reads numbers only.
TABULAR_AGGREGATE_VALUE_TYPES = ("number", "date", "datetime")
TABULAR_TRANSFORMATION_ALLOWED_OPS = frozenset({
    "case",
    "coalesce",
    "copy",
    "in",
    "is_null",
    *TABULAR_TRANSFORMATION_COMPARISON_OPS,
    *TABULAR_TRANSFORMATION_BOOLEAN_OPS,
    *TABULAR_TRANSFORMATION_ARITHMETIC_OPS,
})

_PRECISE_DECIMAL_CONTEXT = Context(
    prec=TABULAR_TRANSFORMATION_DECIMAL_PRECISION,
    rounding=ROUND_HALF_EVEN,
    Emin=-TABULAR_TRANSFORMATION_MAX_DECIMAL_EXPONENT,
    Emax=18,
    traps=[InvalidOperation, DivisionByZero, Overflow, Underflow, Inexact],
)
_DECIMAL_TEXT_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")


_GROUP_SPACES = " \u00a0\u202f"
# Digits as each convention writes them: groups of exactly three, then the decimal mark.
_GROUPED_DIGITS_PATTERNS = {
    ".": re.compile(r"(?:[0-9]{1,3}(?:[, \u00a0\u202f][0-9]{3})+|[0-9]+)(?:\.[0-9]*)?|\.[0-9]+"),
    ",": re.compile(r"(?:[0-9]{1,3}(?:[. \u00a0\u202f][0-9]{3})+|[0-9]+)(?:,[0-9]*)?|,[0-9]+"),
}
# ISO 4217 alphabetic codes in circulation. A closed published list, read as a currency symbol is.
ISO_CURRENCY_CODES = frozenset("""
AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD BIF BMD BND BOB BRL BSD BTN BWP BYN
BZD CAD CDF CHF CLP CNY COP CRC CUP CVE CZK DJF DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS
GIP GMD GNF GTQ GYD HKD HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR KMF KPW KRW
KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA MKD MMK MNT MOP MRU MUR MVR MWK MXN MYR MZN NAD
NGN NIO NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB RWF SAR SBD SCR SDG SEK SGD
SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD UYU UZS VES
VND VUV WST XAF XCD XOF XPF YER ZAR ZMW ZWG
""".split())
TABULAR_VALUE_KINDS = (
    "number", "numeric_text", "comma_decimal_text", "blank", "boolean", "date_text", "text", "other",
)


def _leading_currency(body):
    if unicodedata.category(body[0]) == "Sc":
        return 1
    if body[:3] in ISO_CURRENCY_CODES and not body[3:4].isalpha():
        return 3
    return 0


def _trailing_currency(body):
    if unicodedata.category(body[-1]) == "Sc":
        return 1
    if body[-3:] in ISO_CURRENCY_CODES and not body[-4:-3].isalpha():
        return 3
    return 0


def read_formatted_number(text, decimal_mark="."):
    """The number a piece of text writes with presentation marks, or None when it writes none.

    A formatted number is still a number. Accepted, each at most once: one currency symbol or
    ISO 4217 code before or after the digits, a mark between complete groups of three digits, a
    negative written as a leading minus, a trailing minus or surrounding parentheses, and a
    trailing percent sign, which divides by one hundred as a percent-formatted cell does.

    ``decimal_mark`` is the convention the text is read under. With a point, groups are parted
    by a comma or a space ("1,250.00"). With a comma, by a point or a space ("1.250,00"). One
    cell cannot say which convention it follows, "1,250" being 1250 under one and 1.25 under the
    other, so the caller states it: a point unless a calculation declares the column otherwise.
    Text that writes no number under the stated convention is not read: "about 5", "N/A".
    """
    if not isinstance(text, str) or decimal_mark not in _GROUPED_DIGITS_PATTERNS:
        return None
    body = text.strip()
    if not body or len(body) > TABULAR_TRANSFORMATION_MAX_NUMERIC_TEXT_LENGTH:
        return None
    negative = currency = percent = False
    if body[0] == "(" and body[-1] == ")":
        negative, body = True, body[1:-1].strip()
    if body.endswith("%"):
        percent, body = True, body[:-1].rstrip()
    if body.endswith("-"):
        if negative:
            return None
        negative, body = True, body[:-1].rstrip()
    signed = False
    while body:
        if body[0] in "+-" and not signed:
            if body[0] == "-":
                if negative:
                    return None
                negative = True
            signed, body = True, body[1:].lstrip()
        elif not currency and _leading_currency(body):
            currency, body = True, body[_leading_currency(body):].lstrip()
        else:
            break
    if body and _trailing_currency(body):
        if currency:
            return None
        currency, body = True, body[:-_trailing_currency(body)].rstrip()
    if (currency and percent) or not _GROUPED_DIGITS_PATTERNS[decimal_mark].fullmatch(body):
        return None
    for mark in _GROUP_SPACES + ("," if decimal_mark == "." else "."):
        body = body.replace(mark, "")
    try:
        number = Decimal(body.replace(",", "."))
    except InvalidOperation:
        return None
    if percent:
        number = number.scaleb(-2)
    return -number if negative else number


def tabular_number_readings(value):
    """The number a text cell writes with a decimal point, and with a decimal comma."""
    if not isinstance(value, str):
        return None, None
    text = value.strip()
    if not text or len(text) > TABULAR_TRANSFORMATION_MAX_NUMERIC_TEXT_LENGTH:
        return None, None
    point = read_formatted_number(text)
    if point is None and _DECIMAL_TEXT_PATTERN.fullmatch(text):
        try:
            point = Decimal(text)
        except InvalidOperation:
            point = None
    return point, read_formatted_number(text, ",")


def tabular_value_kind(value):
    """What one cell holds, by the same reading the calculation applies to it."""
    if value is None:
        return "blank"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "number" if not isinstance(value, float) or math.isfinite(value) else "other"
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return "blank"
        point, comma = tabular_number_readings(text)
        if point is not None:
            return "numeric_text"
        if comma is not None:
            return "comma_decimal_text"
        try:
            date.fromisoformat(text[:10])
        except ValueError:
            return "text"
        return "date_text"
    return "date_text" if isinstance(value, (date, datetime)) else "other"


def tabular_cell_date(value):
    """The date a cell writes, or None: the reading ``tabular_value_kind`` calls date_text."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def tabular_value_reads_as(value, value_type):
    """Whether one filled cell reads as ``value_type`` by the reader every expression applies.

    ``number`` and ``integer`` read a number or text that writes one, ``date`` a calendar day
    and ``datetime`` an instant, exactly as a comparison with that value_type, a measure and a
    date operation read them.
    """
    try:
        if value_type in ("number", "integer"):
            _parse_decimal_value(value, precise=True)
        elif value_type == "date":
            _parse_date_value(value)
        elif value_type == "datetime":
            _parse_moment_value(value)
        else:
            return True
    except (TabularTransformationEvaluationError, TypeError, ValueError):
        return False
    return True


def tabular_text_reads_only_with_a_point(value):
    """Whether a text cell writes a number that a decimal comma cannot read (1.5)."""
    point, comma = tabular_number_readings(value)
    return point is not None and comma is None


def tabular_column_reading(kinds, point_only=0):
    """How one column is read, decided once from every cell it holds (from 0.261.524).

    ``kinds`` counts the column's cells by ``TABULAR_VALUE_KINDS``; ``point_only`` counts the
    text cells only a decimal point can read. The reading is a function of the table
    alone, so every program over the table gets the same one. Before, each program
    declared its own decimal mark for each column, and two programs over one table could
    read one cell as two numbers.

    ``reads_as`` is ``number``, ``date``, ``boolean`` or ``text`` when every filled cell is
    that, ``empty`` when none is filled, and ``mixed`` otherwise. ``decimal_mark`` is ","
    when some cell can only be read with a decimal comma and none only with a point. A
    column that holds both is ``mixed``: no one convention reads it.
    """
    count = {kind: int(kinds.get(kind) or 0) for kind in TABULAR_VALUE_KINDS}
    filled = sum(count.values()) - count["blank"]
    numeric = count["number"] + count["numeric_text"] + count["comma_decimal_text"]
    reading = {}
    if not filled:
        reading["reads_as"] = "empty"
    elif numeric == filled:
        if count["comma_decimal_text"] and point_only:
            reading["reads_as"] = "mixed"
        else:
            reading["reads_as"] = "number"
            if count["comma_decimal_text"]:
                reading["decimal_mark"] = ","
    elif count["date_text"] == filled:
        reading["reads_as"] = "date"
    elif count["boolean"] == filled:
        reading["reads_as"] = "boolean"
    elif not numeric and count["text"]:
        reading["reads_as"] = "text"
    else:
        reading["reads_as"] = "mixed"
    if count["blank"]:
        reading["empty_cells"] = count["blank"]
    return reading


def is_no_value(value):
    """An empty cell: nothing, or text that is only spaces."""
    return value is None or (isinstance(value, str) and not value.strip())


class _NoValue(Exception):
    """An operand of a date operation is an empty cell."""


class TabularTransformationSpecError(ValueError):
    """Raised when a tabular transformation spec is unsupported or unsafe.

    ``where`` says which part of the spec broke the rule (from 0.261.553): the output field,
    its position, and for a reference that names nothing, the names it used and the names
    there are. It holds names the spec's author wrote or was given, so it goes back only to
    that author and is never logged. The message stays a fixed phrase.
    """

    where = None

    @property
    def code(self):
        return tabular_transformation_error_code(self)


def _field_label(raw_field):
    name = raw_field.get("name") if isinstance(raw_field, dict) else None
    return name[:128] if isinstance(name, str) else None


class TabularTransformationEvaluationError(ValueError):
    """Raised when a valid transformation spec cannot evaluate one row."""

    @property
    def code(self):
        return tabular_transformation_error_code(self)


def _native_value_category(value):
    if value is None:
        return "null"
    if value == "":
        return "empty_text"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, Decimal)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "unsupported"


def _attach_evaluation_detail(error, **detail):
    existing = getattr(error, "detail", {}) if isinstance(getattr(error, "detail", None), dict) else {}
    error.detail = {**detail, **existing}
    return error


def _attach_evaluation_feedback(error, **feedback):
    """What the author of the spec is told about a row it could not evaluate (from 0.261.524).

    ``detail`` holds closed tokens and counts for the log. ``feedback`` holds the author's
    own names: the field it declared and the columns that field reads. It goes back to
    that author only and is never logged. Before this an evaluation finding said only
    which step, so its author could not tell which field to change; the same finding
    came back and the calculation ended there.
    """
    existing = getattr(error, "feedback", None)
    error.feedback = {
        **{name: value for name, value in feedback.items() if value not in (None, [], "")},
        **(existing if isinstance(existing, dict) else {}),
    }
    return error


def _operand_reference(expression):
    """The column or field an operand names directly, or None when it is a nested expression."""
    if isinstance(expression, dict) and len(expression) == 1:
        for kind in ("source", "field"):
            if isinstance(expression.get(kind), str):
                return {"column" if kind == "source" else "field": expression[kind]}
    return None


def tabular_transformation_error_code(error):
    """A stable, content-free identifier for a transformation failure, or None for other errors.

    Every message these two classes raise is a fixed phrase; the only interpolated words are
    code-owned labels. A source value, header or model-supplied name is never part of one, so the
    lowercase snake_case form is safe to log and to describe to a planner.
    """
    if not isinstance(error, (TabularTransformationSpecError, TabularTransformationEvaluationError)):
        return None
    code = re.sub(r"[^a-z0-9]+", "_", str(error).lower()).strip("_")[:80].strip("_")
    return code if code and code[0].isalpha() else "transformation_error"


class _SpecValidationBudget:
    def __init__(self):
        self.step_count = 0

    def consume_step(self, depth):
        self.step_count += 1
        if depth > TABULAR_TRANSFORMATION_MAX_EXPRESSION_DEPTH:
            raise TabularTransformationSpecError("Tabular transformation expression is too deep")
        if self.step_count > TABULAR_TRANSFORMATION_MAX_EXPRESSION_STEPS:
            raise TabularTransformationSpecError("Tabular transformation spec exceeds the step limit")


def _is_internal_field_name(field_name):
    normalized_field = str(field_name or "").strip()
    return (
        normalized_field in TABULAR_TRANSFORMATION_INTERNAL_FIELD_NAMES
        or normalized_field.startswith(TABULAR_TRANSFORMATION_INTERNAL_FIELD_PREFIX)
    )


def _normalize_field_name(field_name, label="field"):
    normalized_field = str(field_name or "").strip()
    if not normalized_field:
        raise TabularTransformationSpecError(f"Tabular transformation {label} name is empty")
    if len(normalized_field) > TABULAR_TRANSFORMATION_MAX_FIELD_NAME_LENGTH:
        raise TabularTransformationSpecError(f"Tabular transformation {label} name is too long")
    if _is_internal_field_name(normalized_field):
        raise TabularTransformationSpecError(f"Tabular transformation {label} uses a reserved field name")
    return normalized_field


def _normalize_field_list(field_names=None, label="field", limit=TABULAR_TRANSFORMATION_MAX_FIELDS):
    normalized_fields = []
    seen_fields = set()
    for field_name in list(field_names or []):
        normalized_field = _normalize_field_name(field_name, label=label)
        if normalized_field in seen_fields:
            raise TabularTransformationSpecError(f"Tabular transformation {label} list contains duplicates")
        seen_fields.add(normalized_field)
        normalized_fields.append(normalized_field)
    if len(normalized_fields) > limit:
        raise TabularTransformationSpecError(f"Tabular transformation {label} list is too large")
    return normalized_fields


def _normalize_mode(mode, expression=None):
    normalized_mode = str(mode or "").strip().lower()
    if not normalized_mode:
        normalized_mode = (
            TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC
            if expression is not None
            else TABULAR_TRANSFORMATION_FIELD_MODE_SEMANTIC
        )
    if normalized_mode not in TABULAR_TRANSFORMATION_FIELD_MODES:
        raise TabularTransformationSpecError("Tabular transformation field mode is unsupported")
    return normalized_mode


def _validate_literal_value(value, depth=0, budget=None):
    if budget is not None:
        budget.consume_step(depth)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        if budget is not None:
            try:
                _parse_decimal_value(value, precise=True)
            except TabularTransformationEvaluationError as exc:
                raise TabularTransformationSpecError("Tabular transformation literal number exceeds numeric limits") from exc
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TabularTransformationSpecError("Tabular transformation literal number is not finite")
        if budget is not None:
            try:
                _parse_decimal_value(value, precise=True)
            except TabularTransformationEvaluationError as exc:
                raise TabularTransformationSpecError("Tabular transformation literal number exceeds numeric limits") from exc
        return value
    if isinstance(value, str):
        if len(value) > TABULAR_TRANSFORMATION_MAX_STRING_LENGTH:
            raise TabularTransformationSpecError("Tabular transformation literal string is too long")
        return value
    if isinstance(value, list):
        if len(value) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation literal list is too large")
        return [_validate_literal_value(item, depth=depth + 1, budget=budget) for item in value]
    if isinstance(value, dict):
        if len(value) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation literal object is too large")
        normalized_object = {}
        for key, item in value.items():
            normalized_key = str(key or "").strip()
            if not normalized_key or len(normalized_key) > TABULAR_TRANSFORMATION_MAX_FIELD_NAME_LENGTH:
                raise TabularTransformationSpecError("Tabular transformation literal object key is invalid")
            normalized_object[normalized_key] = _validate_literal_value(item, depth=depth + 1, budget=budget)
        return normalized_object
    raise TabularTransformationSpecError("Tabular transformation literal type is unsupported")


def _normalize_reference_name(expression, key_name):
    return _normalize_field_name(expression.get(key_name), label=key_name)


def _normalize_value_type(value_type):
    normalized_type = str(value_type or "").strip().lower()
    if normalized_type not in {"", "string", "number", "integer", "date", "datetime", "boolean"}:
        raise TabularTransformationSpecError("Tabular transformation value type is unsupported")
    return normalized_type


def _normalize_field_type(value_type):
    normalized_type = str(value_type or "").strip().lower()
    if normalized_type not in {"", "string", "number", "integer", "date", "boolean", "object", "array"}:
        raise TabularTransformationSpecError("Tabular transformation field type is unsupported")
    return normalized_type


def _normalize_expression(expression, depth=0, version=TABULAR_TRANSFORMATION_SPEC_VERSION, budget=None):
    if depth > TABULAR_TRANSFORMATION_MAX_EXPRESSION_DEPTH:
        raise TabularTransformationSpecError("Tabular transformation expression is too deep")
    if budget is not None:
        budget.consume_step(depth)
    if not isinstance(expression, dict):
        return _validate_literal_value(expression, depth=depth, budget=budget)

    def normalize_child(value):
        return _normalize_expression(value, depth=depth + 1, version=version, budget=budget)

    if "source" in expression and set(expression) == {"source"}:
        return {"source": _normalize_reference_name(expression, "source")}
    if "field" in expression and set(expression) == {"field"}:
        return {"field": _normalize_reference_name(expression, "field")}
    if "value" in expression and set(expression) == {"value"}:
        return {"value": _validate_literal_value(expression.get("value"), depth=depth + 1, budget=budget)}

    op_name = str(expression.get("op") or "").strip().lower()
    precise = version == TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION
    if op_name not in TABULAR_TRANSFORMATION_ALLOWED_OPS and not (
        precise and op_name in TABULAR_TRANSFORMATION_PRECISE_OPS
    ):
        raise TabularTransformationSpecError("Tabular transformation expression operation is unsupported")

    if op_name in TABULAR_TRANSFORMATION_ONE_VALUE_OPS:
        if set(expression) != {"op", "value"}:
            raise TabularTransformationSpecError("Tabular transformation function expression has invalid properties")
        return {"op": op_name, "value": normalize_child(expression.get("value"))}

    if op_name in TABULAR_TRANSFORMATION_VALUES_OPS:
        if set(expression) != {"op", "values"}:
            raise TabularTransformationSpecError("Tabular transformation function expression has invalid properties")
        values = expression.get("values")
        if not isinstance(values, list) or not values or len(values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation function expression values are invalid")
        return {"op": op_name, "values": [normalize_child(value) for value in values]}

    if op_name in TABULAR_TRANSFORMATION_TEXT_TEST_OPS:
        allowed_keys = {"op", "value", "text", "case_sensitive"}
        if set(expression) - allowed_keys or not {"value", "text"}.issubset(expression):
            raise TabularTransformationSpecError("Tabular transformation text test has invalid properties")
        return {
            "op": op_name, "value": normalize_child(expression.get("value")),
            "text": normalize_child(expression.get("text")),
            "case_sensitive": bool(expression.get("case_sensitive", True)),
        }

    if op_name == "substring":
        if not {"op", "value", "start"}.issubset(expression) or set(expression) - {"op", "value", "start", "length"}:
            raise TabularTransformationSpecError("Tabular transformation substring expression has invalid properties")
        start, length = expression.get("start"), expression.get("length")
        if isinstance(start, bool) or not isinstance(start, int) or not 1 <= start <= TABULAR_TRANSFORMATION_MAX_STRING_LENGTH:
            raise TabularTransformationSpecError("Tabular transformation substring start is invalid")
        if "length" in expression and (
            isinstance(length, bool) or not isinstance(length, int)
            or not 0 <= length <= TABULAR_TRANSFORMATION_MAX_STRING_LENGTH
        ):
            raise TabularTransformationSpecError("Tabular transformation substring length is invalid")
        return {
            "op": op_name, "value": normalize_child(expression.get("value")), "start": start,
            **({"length": length} if "length" in expression else {}),
        }

    if op_name in TABULAR_TRANSFORMATION_DATE_PERIOD_OPS:
        name, allowed = (
            ("unit", TABULAR_TRANSFORMATION_DATE_TRUNC_UNITS) if op_name == "date_trunc"
            else ("part", TABULAR_TRANSFORMATION_DATE_PARTS)
        )
        if set(expression) != {"op", "value", name}:
            raise TabularTransformationSpecError("Tabular transformation date period expression has invalid properties")
        chosen = expression.get(name)
        if not isinstance(chosen, str) or chosen.strip().lower() not in allowed:
            if name == "unit":
                raise TabularTransformationSpecError("Tabular transformation date period unit is unsupported")
            raise TabularTransformationSpecError("Tabular transformation date part is unsupported")
        return {"op": op_name, "value": normalize_child(expression.get("value")), name: chosen.strip().lower()}

    if op_name in TABULAR_TRANSFORMATION_DATE_OPS:
        operands = ("start", "end") if op_name == "date_diff" else ("value", "amount")
        if set(expression) != {"op", "unit", *operands}:
            raise TabularTransformationSpecError("Tabular transformation date expression has invalid properties")
        unit = expression.get("unit")
        if not isinstance(unit, str) or unit.strip().lower() not in TABULAR_TRANSFORMATION_DATE_UNITS:
            raise TabularTransformationSpecError("Tabular transformation date unit is unsupported")
        return {
            "op": op_name,
            **{name: normalize_child(expression.get(name)) for name in operands},
            "unit": unit.strip().lower(),
        }

    if op_name == "round":
        if set(expression) != {"op", "value", "scale", "mode"}:
            raise TabularTransformationSpecError("Tabular transformation round expression has invalid properties")
        scale = expression.get("scale")
        if isinstance(scale, bool) or not isinstance(scale, int) or not 0 <= scale <= TABULAR_TRANSFORMATION_MAX_ROUND_SCALE:
            raise TabularTransformationSpecError("Tabular transformation round scale is unsupported")
        rounding_mode = str(expression.get("mode") or "").strip().lower()
        if rounding_mode not in TABULAR_TRANSFORMATION_ROUNDING_MODES:
            raise TabularTransformationSpecError("Tabular transformation rounding mode is unsupported")
        return {
            "op": op_name,
            "value": normalize_child(expression.get("value")),
            "scale": scale,
            "mode": rounding_mode,
        }

    if op_name == "copy":
        if set(expression) != {"op", "source"}:
            raise TabularTransformationSpecError("Tabular transformation copy expression has invalid properties")
        return {"op": op_name, "source": _normalize_reference_name(expression, "source")}

    if op_name == "case":
        if set(expression) != {"op", "branches", "else"}:
            raise TabularTransformationSpecError("Tabular transformation case expression has invalid properties")
        branches = expression.get("branches")
        if not isinstance(branches, list) or not branches:
            raise TabularTransformationSpecError("Tabular transformation case expression requires branches")
        if len(branches) > TABULAR_TRANSFORMATION_MAX_BRANCHES:
            raise TabularTransformationSpecError("Tabular transformation case expression has too many branches")
        normalized_branches = []
        for branch in branches:
            if not isinstance(branch, dict) or set(branch) != {"when", "then"}:
                raise TabularTransformationSpecError("Tabular transformation case branch is invalid")
            normalized_branches.append({
                "when": normalize_child(branch.get("when")),
                "then": normalize_child(branch.get("then")),
            })
        return {
            "op": op_name,
            "branches": normalized_branches,
            "else": normalize_child(expression.get("else")),
        }

    if op_name == "coalesce":
        if set(expression) != {"op", "values"}:
            raise TabularTransformationSpecError("Tabular transformation coalesce expression has invalid properties")
        values = expression.get("values")
        if not isinstance(values, list) or not values:
            raise TabularTransformationSpecError("Tabular transformation coalesce expression requires values")
        if len(values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation coalesce expression has too many values")
        return {
            "op": op_name,
            "values": [normalize_child(value) for value in values],
        }

    if op_name in {"all", "any"}:
        if set(expression) != {"op", "values"}:
            raise TabularTransformationSpecError("Tabular transformation boolean expression has invalid properties")
        values = expression.get("values")
        if not isinstance(values, list) or not values:
            raise TabularTransformationSpecError("Tabular transformation boolean expression requires values")
        if len(values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation boolean expression has too many values")
        return {
            "op": op_name,
            "values": [normalize_child(value) for value in values],
        }

    if op_name == "not":
        if set(expression) != {"op", "value"}:
            raise TabularTransformationSpecError("Tabular transformation not expression has invalid properties")
        return {"op": op_name, "value": normalize_child(expression.get("value"))}

    if op_name == "is_null":
        if set(expression) != {"op", "value"}:
            raise TabularTransformationSpecError("Tabular transformation null expression has invalid properties")
        return {"op": op_name, "value": normalize_child(expression.get("value"))}

    if op_name == "in":
        allowed_keys = {"op", "value", "values", "case_sensitive"}
        if set(expression) - allowed_keys or not {"value", "values"}.issubset(expression):
            raise TabularTransformationSpecError("Tabular transformation membership expression has invalid properties")
        values = expression.get("values")
        if not isinstance(values, list) or len(values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation membership expression values are invalid")
        return {
            "op": op_name,
            "value": normalize_child(expression.get("value")),
            "values": [normalize_child(value) for value in values],
            "case_sensitive": bool(expression.get("case_sensitive", True)),
        }

    if op_name in TABULAR_TRANSFORMATION_COMPARISON_OPS:
        allowed_keys = {"op", "left", "right", "value_type", "case_sensitive"}
        if set(expression) - allowed_keys or not {"left", "right"}.issubset(expression):
            raise TabularTransformationSpecError("Tabular transformation comparison expression has invalid properties")
        return {
            "op": op_name,
            "left": normalize_child(expression.get("left")),
            "right": normalize_child(expression.get("right")),
            "value_type": _normalize_value_type(expression.get("value_type")),
            "case_sensitive": bool(expression.get("case_sensitive", True)),
        }

    if op_name in TABULAR_TRANSFORMATION_ARITHMETIC_OPS:
        allowed_keys = {"op", "values", "left", "right"}
        if set(expression) - allowed_keys:
            raise TabularTransformationSpecError("Tabular transformation arithmetic expression has invalid properties")
        if "values" in expression:
            if precise and set(expression) != {"op", "values"}:
                raise TabularTransformationSpecError("Tabular transformation arithmetic operands are ambiguous")
            values = expression.get("values")
            if not isinstance(values, list) or not values:
                raise TabularTransformationSpecError("Tabular transformation arithmetic values are invalid")
            if len(values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
                raise TabularTransformationSpecError("Tabular transformation arithmetic expression has too many values")
            return {
                "op": op_name,
                "values": [normalize_child(value) for value in values],
            }
        if not {"left", "right"}.issubset(expression):
            raise TabularTransformationSpecError("Tabular transformation arithmetic expression requires operands")
        return {
            "op": op_name,
            "left": normalize_child(expression.get("left")),
            "right": normalize_child(expression.get("right")),
        }

    raise TabularTransformationSpecError("Tabular transformation expression operation is unsupported")


def _collect_expression_references(expression, source_refs, field_refs):
    if not isinstance(expression, dict):
        return
    if set(expression) == {"source"}:
        source_refs.add(expression["source"])
        return
    if set(expression) == {"field"}:
        field_refs.add(expression["field"])
        return
    if set(expression) == {"value"}:
        return

    op_name = expression.get("op")
    if op_name == "copy":
        source_refs.add(expression["source"])
    elif op_name == "case":
        for branch in expression.get("branches") or []:
            _collect_expression_references(branch.get("when"), source_refs, field_refs)
            _collect_expression_references(branch.get("then"), source_refs, field_refs)
        _collect_expression_references(expression.get("else"), source_refs, field_refs)
    elif op_name in {"coalesce", "all", "any", *TABULAR_TRANSFORMATION_VALUES_OPS}:
        for value in expression.get("values") or []:
            _collect_expression_references(value, source_refs, field_refs)
    elif op_name in {*TABULAR_TRANSFORMATION_ONE_VALUE_OPS, *TABULAR_TRANSFORMATION_TEXT_TEST_OPS, "substring"}:
        _collect_expression_references(expression.get("value"), source_refs, field_refs)
        _collect_expression_references(expression.get("text"), source_refs, field_refs)
    elif op_name in {"not", "is_null", "round", *TABULAR_TRANSFORMATION_DATE_PERIOD_OPS}:
        _collect_expression_references(expression.get("value"), source_refs, field_refs)
    elif op_name == "in":
        _collect_expression_references(expression.get("value"), source_refs, field_refs)
        for value in expression.get("values") or []:
            _collect_expression_references(value, source_refs, field_refs)
    elif op_name in TABULAR_TRANSFORMATION_COMPARISON_OPS:
        _collect_expression_references(expression.get("left"), source_refs, field_refs)
        _collect_expression_references(expression.get("right"), source_refs, field_refs)
    elif op_name in TABULAR_TRANSFORMATION_DATE_OPS:
        for name in ("start", "end") if op_name == "date_diff" else ("value", "amount"):
            _collect_expression_references(expression.get(name), source_refs, field_refs)
    elif op_name in TABULAR_TRANSFORMATION_ARITHMETIC_OPS:
        if "values" in expression:
            for value in expression.get("values") or []:
                _collect_expression_references(value, source_refs, field_refs)
        else:
            _collect_expression_references(expression.get("left"), source_refs, field_refs)
            _collect_expression_references(expression.get("right"), source_refs, field_refs)


def _normalize_field_descriptor(field_descriptor, version=TABULAR_TRANSFORMATION_SPEC_VERSION, budget=None):
    if not isinstance(field_descriptor, dict):
        raise TabularTransformationSpecError("Tabular transformation field descriptor is invalid")
    allowed_keys = {"name", "mode", "expression", "type", "nullable", "allowed_values"}
    if set(field_descriptor) - allowed_keys:
        raise TabularTransformationSpecError("Tabular transformation field descriptor has unsupported properties")

    field_name = _normalize_field_name(field_descriptor.get("name"))
    expression_present = "expression" in field_descriptor
    mode = _normalize_mode(field_descriptor.get("mode"), expression=field_descriptor.get("expression"))
    expression = None
    if mode == TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC:
        if not expression_present:
            raise TabularTransformationSpecError("Deterministic tabular transformation field requires an expression")
        expression = _normalize_expression(field_descriptor.get("expression"), version=version, budget=budget)
    elif expression_present and field_descriptor.get("expression") not in ({}, None):
        expression = _normalize_expression(field_descriptor.get("expression"), version=version, budget=budget)

    normalized_descriptor = {
        "name": field_name,
        "mode": mode,
    }
    if expression is not None or (
        version == TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION
        and mode == TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC
    ):
        normalized_descriptor["expression"] = expression
    field_type = _normalize_field_type(field_descriptor.get("type"))
    if field_type:
        normalized_descriptor["type"] = field_type
    if "nullable" in field_descriptor:
        normalized_descriptor["nullable"] = bool(field_descriptor.get("nullable"))
    if "allowed_values" in field_descriptor:
        allowed_values = field_descriptor.get("allowed_values")
        if not isinstance(allowed_values, list) or len(allowed_values) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationSpecError("Tabular transformation allowed values are invalid")
        normalized_descriptor["allowed_values"] = [_validate_literal_value(value, budget=budget) for value in allowed_values]
        if budget is not None and field_type in {"number", "integer"}:
            for value in allowed_values:
                if value is not None:
                    try:
                        _parse_decimal_value(value, precise=True)
                    except TabularTransformationEvaluationError as exc:
                        raise TabularTransformationSpecError("Tabular transformation allowed numeric value is invalid") from exc
    return normalized_descriptor


def _build_deterministic_field_order(field_descriptors):
    fields_by_name = {field["name"]: field for field in field_descriptors}
    graph = {}
    for field in field_descriptors:
        if field["mode"] != TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC:
            continue
        source_refs = set()
        field_refs = set()
        _collect_expression_references(field.get("expression"), source_refs, field_refs)
        deterministic_dependencies = set()
        for field_ref in field_refs:
            referenced_field = fields_by_name.get(field_ref)
            if referenced_field is None:
                continue
            if referenced_field["mode"] != TABULAR_TRANSFORMATION_FIELD_MODE_DETERMINISTIC:
                raise TabularTransformationSpecError(
                    "Deterministic tabular transformation field cannot depend on semantic output"
                )
            deterministic_dependencies.add(field_ref)
        graph[field["name"]] = deterministic_dependencies
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError as exc:
        raise TabularTransformationSpecError("Tabular transformation field dependencies contain a cycle") from exc


def normalize_tabular_transformation_spec(
    transformation_spec,
    public_output_schema=None,
    source_schema=None,
):
    """Return a bounded normalized transformation spec or an empty spec."""
    if not transformation_spec:
        return {}
    if not isinstance(transformation_spec, dict):
        raise TabularTransformationSpecError("Tabular transformation spec must be an object")
    allowed_keys = {"version", "fields", "deterministic_field_order", "field_mode_counts"}
    if set(transformation_spec) - allowed_keys:
        raise TabularTransformationSpecError("Tabular transformation spec has unsupported properties")
    version = str(transformation_spec.get("version") or "").strip()
    if version not in TABULAR_TRANSFORMATION_SPEC_VERSIONS:
        raise TabularTransformationSpecError("Tabular transformation spec version is unsupported")

    normalized_public_schema = _normalize_field_list(public_output_schema, label="public output field")
    normalized_source_schema = _normalize_field_list(
        source_schema, label="source field", limit=TABULAR_TRANSFORMATION_MAX_SOURCE_FIELDS,
    )
    source_schema_set = set(normalized_source_schema)

    raw_fields = transformation_spec.get("fields")
    if not isinstance(raw_fields, list) or not raw_fields:
        raise TabularTransformationSpecError("Tabular transformation spec requires fields")
    if len(raw_fields) > TABULAR_TRANSFORMATION_MAX_FIELDS:
        raise TabularTransformationSpecError("Tabular transformation spec has too many fields")

    normalized_fields = []
    seen_fields = set()
    budget = _SpecValidationBudget() if version == TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION else None
    for position, raw_field in enumerate(raw_fields):
        try:
            normalized_field = _normalize_field_descriptor(raw_field, version=version, budget=budget)
        except TabularTransformationSpecError as error:
            if error.where is None:
                error.where = {"field_position": position, "field": _field_label(raw_field)}
            raise
        field_name = normalized_field["name"]
        if field_name in seen_fields:
            error = TabularTransformationSpecError("Tabular transformation spec contains duplicate output fields")
            error.where = {"field_position": position, "field": field_name[:128]}
            raise error
        seen_fields.add(field_name)
        normalized_fields.append(normalized_field)

    if normalized_public_schema:
        public_schema_set = set(normalized_public_schema)
        if seen_fields != public_schema_set:
            raise TabularTransformationSpecError("Tabular transformation spec fields must match the public schema")

    for normalized_field in normalized_fields:
        source_refs = set()
        field_refs = set()
        _collect_expression_references(normalized_field.get("expression"), source_refs, field_refs)
        if source_schema_set and source_refs - source_schema_set:
            error = TabularTransformationSpecError("Tabular transformation spec references an unknown source field")
            error.where = {
                "field": normalized_field["name"][:128],
                "source_names_it_uses_that_do_not_exist": sorted(source_refs - source_schema_set)[:20],
                "source_names_there_are": sorted(source_schema_set)[:60],
            }
            raise error
        unknown_field_refs = field_refs - seen_fields
        if unknown_field_refs:
            error = TabularTransformationSpecError("Tabular transformation spec references an unknown output field")
            error.where = {
                "field": normalized_field["name"][:128],
                "output_fields_it_uses_that_this_spec_does_not_define": sorted(unknown_field_refs)[:20],
                "output_fields_this_spec_defines": sorted(seen_fields)[:60],
            }
            raise error

    deterministic_order = _build_deterministic_field_order(normalized_fields)
    mode_counts = {
        mode: sum(1 for field in normalized_fields if field["mode"] == mode)
        for mode in sorted(TABULAR_TRANSFORMATION_FIELD_MODES)
    }
    return {
        "version": version,
        "fields": normalized_fields,
        "deterministic_field_order": deterministic_order,
        "field_mode_counts": mode_counts,
    }


def get_tabular_transformation_deterministic_fields(transformation_spec):
    """Return deterministic output field names in evaluation order."""
    normalized_spec = normalize_tabular_transformation_spec(transformation_spec)
    return list(normalized_spec.get("deterministic_field_order") or [])


def get_tabular_transformation_source_references(transformation_spec):
    """Every source column a deterministic spec reads, sorted, without needing the table."""
    normalized_spec = normalize_tabular_transformation_spec(transformation_spec)
    references = set()
    for field in normalized_spec.get("fields") or ():
        _collect_expression_references(field.get("expression"), references, set())
    return sorted(references)


def get_tabular_transformation_model_fields(transformation_spec, public_output_schema=None):
    """Return public fields that must still be generated or verified by the model."""
    normalized_spec = normalize_tabular_transformation_spec(
        transformation_spec,
        public_output_schema=public_output_schema,
    )
    if not normalized_spec:
        return list(public_output_schema or [])
    deterministic_fields = set(normalized_spec.get("deterministic_field_order") or [])
    ordered_public_schema = list(public_output_schema or [field["name"] for field in normalized_spec["fields"]])
    return [field_name for field_name in ordered_public_schema if field_name not in deterministic_fields]


def is_tabular_transformation_deterministic_only(transformation_spec, public_output_schema=None):
    """Return True when every public field is server-computable."""
    normalized_spec = normalize_tabular_transformation_spec(
        transformation_spec,
        public_output_schema=public_output_schema,
    )
    if not normalized_spec:
        return False
    return not get_tabular_transformation_model_fields(normalized_spec, public_output_schema=public_output_schema)


def _parse_date_value(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    normalized_value = str(value or "").strip()
    if not normalized_value:
        raise TabularTransformationEvaluationError("Date value is empty")
    try:
        return date.fromisoformat(normalized_value[:10])
    except ValueError as exc:
        raise TabularTransformationEvaluationError("Date value is not ISO formatted") from exc


def _parse_moment_value(value):
    """The instant a cell writes: an ISO 8601 date, read as its midnight, or a date and time.

    A time zone offset is kept. An instant with an offset and one without cannot be ordered or
    subtracted, and are never read as if they shared a zone.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time())
    normalized_value = str(value or "").strip()
    if not normalized_value:
        raise TabularTransformationEvaluationError("Date value is empty")
    try:
        if len(normalized_value) == 10:
            return datetime.combine(date.fromisoformat(normalized_value), time())
        return datetime.fromisoformat(normalized_value)
    except ValueError as exc:
        raise TabularTransformationEvaluationError("Date value is not ISO formatted") from exc


def _moment_text(value):
    """ISO 8601 text for an instant, written as the table reader writes a date cell."""
    if value.tzinfo is None and value.time() == time():
        return value.date().isoformat()
    return value.isoformat(timespec="seconds" if value.microsecond == 0 else "microseconds")


def _date_operand(expression, name, context, reader, value_index):
    value = _evaluate_expression(expression.get(name), context)
    if context.empty_is_no_value and is_no_value(value):
        raise _NoValue()
    try:
        return reader(value)
    except TabularTransformationEvaluationError as exc:
        raise _attach_evaluation_detail(
            exc,
            category="date_operand",
            role="date_operand",
            expected_type="date",
            field_index=context.field_index,
            expression_index=context.step_count,
            value_index=value_index,
            left_category=_native_value_category(value),
            value_kind=tabular_value_kind(value),
        ) from exc


def _evaluate_date_expression(expression, context):
    """A difference between two dates as a number, or a date moved by a whole amount.

    ``days`` counts calendar days and leaves the time of day out, as a ``date`` comparison
    does. ``seconds`` reads the whole instant. Both results are exact.
    """
    unit = expression["unit"]
    try:
        if expression["op"] == "date_diff":
            reader = _parse_moment_value if unit == "seconds" else _parse_date_value
            start = _date_operand(expression, "start", context, reader, 0)
            end = _date_operand(expression, "end", context, reader, 1)
            if unit == "months":
                return Decimal(_months_between(start, end))
            if unit == "weekdays":
                return Decimal(_weekdays_through(end) - _weekdays_through(start))
            elapsed = end - start
            if unit == "days":
                return Decimal(elapsed.days)
            whole = Decimal(elapsed.days * 86400 + elapsed.seconds)
            return whole if not elapsed.microseconds else whole + Decimal(elapsed.microseconds).scaleb(-6)
        moment = _date_operand(expression, "value", context, _parse_moment_value, 0)
        amount_value = _evaluate_expression(expression.get("amount"), context)
        if context.empty_is_no_value and is_no_value(amount_value):
            raise _NoValue()
        try:
            amount = _parse_decimal_value(amount_value, precise=True)
        except TabularTransformationEvaluationError as exc:
            raise _attach_evaluation_detail(
                exc,
                category="numeric_operand",
                role="date_amount",
                expected_type="integer",
                field_index=context.field_index,
                expression_index=context.step_count,
                value_index=1,
                left_category=_native_value_category(amount_value),
                value_kind=tabular_value_kind(amount_value),
            ) from exc
        if amount != amount.to_integral_value():
            raise TabularTransformationEvaluationError("Date amount is not a whole number")
        if unit == "months":
            return _moment_text(_add_months(moment, int(amount)))
        if unit == "weekdays":
            return _moment_text(_add_weekdays(moment, int(amount)) if int(amount) else moment)
        shift = timedelta(days=int(amount)) if unit == "days" else timedelta(seconds=int(amount))
        return _moment_text(moment + shift)
    except _NoValue:
        # A date operation on an empty cell gives no value, as arithmetic does.
        context.no_value = True
        return None
    except TypeError as exc:
        raise TabularTransformationEvaluationError("Date values mix a time zone offset with none") from exc
    except TabularTransformationEvaluationError:
        # An operand's own finding, with where it was read. It is a ValueError, which below
        # is a date moved past the calendar's years.
        raise
    except (OverflowError, ValueError) as exc:
        raise TabularTransformationEvaluationError("Date result is out of range") from exc


def _function_text(value):
    """The text a value writes, as a text function reads it."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, Decimal)):
        return format(_parse_decimal_value(value, precise=True), "f")
    if isinstance(value, datetime):
        return _moment_text(value)
    if isinstance(value, date):
        return value.isoformat()
    raise TabularTransformationEvaluationError("Text function operand is not a text, number, date or boolean")


def _evaluate_function_expression(expression, context):
    """A text or number function (from 1.0.55).

    Any operand that is no value gives no value, as arithmetic does; a text test with no
    value is false, as a typed comparison is. ``least`` and ``greatest`` read every operand
    as a number and are no value if any operand is: the smaller of two quantities where one
    is unknown is unknown. ``substring`` counts characters from 1.
    """
    op_name = expression["op"]
    if op_name in TABULAR_TRANSFORMATION_VALUES_OPS:
        values = [_evaluate_expression(item, context) for item in expression["values"]]
        if any(is_no_value(value) for value in values):
            context.no_value = True
            return None
        if op_name == "concat":
            joined = "".join(_function_text(value) for value in values)
            if len(joined) > TABULAR_TRANSFORMATION_MAX_STRING_LENGTH:
                raise TabularTransformationEvaluationError("Concatenated text is longer than a value may be")
            return joined
        numbers = []
        for index, value in enumerate(values):
            try:
                numbers.append(_parse_decimal_value(value, precise=True))
            except TabularTransformationEvaluationError as exc:
                raise _attach_evaluation_detail(
                    exc, category="numeric_operand", role="arithmetic_operand", expected_type="number",
                    field_index=context.field_index, expression_index=context.step_count, value_index=index,
                    left_category=_native_value_category(value), value_kind=tabular_value_kind(value),
                ) from exc
        return min(numbers) if op_name == "least" else max(numbers)
    value = _evaluate_expression(expression["value"], context)
    if op_name in TABULAR_TRANSFORMATION_TEXT_TEST_OPS:
        text = _evaluate_expression(expression["text"], context)
        if is_no_value(value) or is_no_value(text):
            return False
        value, text = _function_text(value), _function_text(text)
        if not expression.get("case_sensitive", True):
            value, text = value.casefold(), text.casefold()
        return (
            text in value if op_name == "contains"
            else value.startswith(text) if op_name == "starts_with" else value.endswith(text)
        )
    if is_no_value(value):
        context.no_value = True
        return None
    if op_name == "abs":
        try:
            return _parse_decimal_value(value, precise=True).copy_abs()
        except TabularTransformationEvaluationError as exc:
            raise _attach_evaluation_detail(
                exc, category="numeric_operand", role="arithmetic_operand", expected_type="number",
                field_index=context.field_index, expression_index=context.step_count, value_index=0,
                left_category=_native_value_category(value), value_kind=tabular_value_kind(value),
            ) from exc
    text = _function_text(value)
    if op_name == "lower":
        return text.lower()
    if op_name == "upper":
        return text.upper()
    if op_name == "trim":
        return text.strip()
    if op_name == "length":
        return Decimal(len(text))
    start = expression["start"] - 1
    return text[start:start + expression["length"]] if "length" in expression else text[start:]


_WEEKDAY_EPOCH = date(1, 1, 1)  # a Monday


def _weekdays_through(day):
    """How many Monday-to-Friday days there are from the epoch through ``day``."""
    weeks, rest = divmod((day - _WEEKDAY_EPOCH).days + 1, 7)
    return weeks * 5 + min(rest, 5)


def _months_between(start, end):
    """Whole months from ``start`` to ``end``: a month is complete when the end's day reaches the start's."""
    months = (end.year - start.year) * 12 + (end.month - start.month)
    if months > 0 and end.day < start.day:
        months -= 1
    elif months < 0 and end.day > start.day:
        months += 1
    return months


def _add_months(moment, amount):
    """``moment`` moved by whole months, its day kept or, past the month's end, its last day."""
    index = moment.year * 12 + (moment.month - 1) + amount
    year, month = divmod(index, 12)
    month += 1
    following = date(year + (month == 12), month % 12 + 1, 1)
    last_day = (following - timedelta(days=1)).day
    return moment.replace(year=year, month=month, day=min(moment.day, last_day))


def _add_weekdays(moment, amount):
    """``moment`` moved to the ``amount``-th Monday-to-Friday day after it (before it when negative)."""
    step = 1 if amount > 0 else -1
    if moment.weekday() >= 5:
        # The n-th weekday after a Saturday or Sunday is the n-th after the Friday before it,
        # and the n-th before one is the n-th before the Monday after it.
        moment = moment - timedelta(days=moment.weekday() - 4) if step > 0 else moment + timedelta(days=7 - moment.weekday())
    weeks, rest = divmod(abs(amount), 5)
    moment = moment + timedelta(days=7 * weeks * step)
    while rest:
        moment = moment + timedelta(days=step)
        if moment.weekday() < 5:
            rest -= 1
    return moment


def _evaluate_date_period_expression(expression, context):
    """The first day of the period that holds a date (``date_trunc``), or one part of it.

    Calendar days only, the time of day left out, as a ``date`` comparison reads them. A week
    starts on Monday and its number is the ISO 8601 week; weekday is 1 (Monday) to 7 (Sunday).
    ``date_trunc`` gives ISO 8601 text (YYYY-MM-DD) and ``date_part`` a whole number.
    """
    try:
        day = _date_operand(expression, "value", context, _parse_date_value, 0)
    except _NoValue:
        context.no_value = True
        return None
    if expression["op"] == "date_trunc":
        unit = expression["unit"]
        if unit == "week":
            day = day - timedelta(days=day.weekday())
        elif unit == "month":
            day = day.replace(day=1)
        elif unit == "quarter":
            day = day.replace(month=3 * ((day.month - 1) // 3) + 1, day=1)
        elif unit == "year":
            day = day.replace(month=1, day=1)
        return day.isoformat()
    part = expression["part"]
    return Decimal({
        "year": day.year, "quarter": (day.month - 1) // 3 + 1, "month": day.month, "day": day.day,
        "iso_week": day.isocalendar()[1], "weekday": day.isoweekday(),
    }[part])


def _validate_precise_decimal(value):
    if not value.is_finite():
        raise TabularTransformationEvaluationError("Numeric value is not finite")
    if value.copy_abs() > TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS:
        raise TabularTransformationEvaluationError("Numeric value exceeds the bounded range")
    parts = value.as_tuple()
    if (
        len(parts.digits) > TABULAR_TRANSFORMATION_DECIMAL_PRECISION
        or abs(parts.exponent) > TABULAR_TRANSFORMATION_MAX_DECIMAL_EXPONENT
    ):
        raise TabularTransformationEvaluationError("Numeric value exceeds the bounded decimal precision or exponent")
    return value


def _parse_decimal_value(value, precise=False):
    if isinstance(value, bool) or value in (None, ""):
        raise TabularTransformationEvaluationError("Numeric value is empty or boolean")
    if precise:
        if not isinstance(value, (str, int, float, Decimal)):
            raise TabularTransformationEvaluationError("Numeric value has an unsupported type")
        if isinstance(value, int) and abs(value) > TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS:
            raise TabularTransformationEvaluationError("Numeric value exceeds the bounded range")
        if isinstance(value, str):
            if len(value) > TABULAR_TRANSFORMATION_MAX_NUMERIC_TEXT_LENGTH:
                raise TabularTransformationEvaluationError("Numeric value exceeds the bounded text length")
            if not _DECIMAL_TEXT_PATTERN.fullmatch(value.strip()):
                value = read_formatted_number(value)
                if value is None:
                    raise TabularTransformationEvaluationError("Numeric value is invalid")
    try:
        parsed_value = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        parsed_value = read_formatted_number(value)
        if parsed_value is None:
            raise TabularTransformationEvaluationError("Numeric value is invalid") from exc
    if not parsed_value.is_finite():
        raise TabularTransformationEvaluationError("Numeric value is not finite")
    if parsed_value.copy_abs() > TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS:
        raise TabularTransformationEvaluationError("Numeric value exceeds the bounded range")
    if precise:
        return _validate_precise_decimal(parsed_value)
    return parsed_value


def _coerce_comparison_value(value, value_type, precise=False):
    if value_type == "date":
        return _parse_date_value(value)
    if value_type == "datetime":
        return _parse_moment_value(value)
    if value_type in {"number", "integer"}:
        return _parse_decimal_value(value, precise=precise)
    if value_type == "boolean":
        if isinstance(value, bool):
            return value
        normalized_value = str(value or "").strip().lower()
        if normalized_value in {"true", "1", "yes", "y"}:
            return True
        if normalized_value in {"false", "0", "no", "n"}:
            return False
        raise TabularTransformationEvaluationError("Boolean value is invalid")
    return value


TABULAR_ORDERED_COMPARISON_TYPES = ("number", "integer", "date", "datetime")


def read_tabular_comparison_value(value, value_type):
    """A value as a calculation's comparison with an ordered ``value_type`` reads it (from 1.0.46).

    A Decimal for number and integer, a calendar day for date, an instant for datetime: the
    reading the comparison itself applies, so a range stated in it orders values as the
    comparison did. Raises ``TabularTransformationEvaluationError`` for a value it does not read.
    """
    if value_type not in TABULAR_ORDERED_COMPARISON_TYPES:
        raise TabularTransformationEvaluationError("Comparison value type is not ordered")
    return _coerce_comparison_value(value, value_type, precise=True)


def tabular_comparison_value_text(value):
    """The text a value read by ``read_tabular_comparison_value`` writes.

    An instant as the table reader writes a date cell (a midnight without an offset is the
    date alone), a day as ISO 8601 and a number as its exact decimal text.
    """
    if isinstance(value, datetime):
        return _moment_text(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _decimal_to_json_value(value, precise=False):
    if value == value.to_integral_value():
        if precise and value.copy_abs() > TABULAR_TRANSFORMATION_MAX_JSON_INTEGER:
            raise TabularTransformationEvaluationError(
                "Numeric result exceeds the interoperable JSON integer range; use a string field"
            )
        return int(value)
    projected_value = float(value)
    if precise and (not math.isfinite(projected_value) or Decimal(str(projected_value)) != value):
        raise TabularTransformationEvaluationError(
            "Numeric result cannot be represented in JSON without precision loss; declare rounding or a string field"
        )
    return projected_value


def _compare_values(
    left_value, right_value, op_name, value_type="", case_sensitive=True, precise=False,
    diagnostic_detail=None,
):
    detail = {
        "category": "comparison",
        "left_category": _native_value_category(left_value),
        "right_category": _native_value_category(right_value),
        "expected_type": value_type or "unspecified",
        **(diagnostic_detail or {}),
    }
    try:
        coerced_left = _coerce_comparison_value(left_value, value_type, precise=precise)
        coerced_right = _coerce_comparison_value(right_value, value_type, precise=precise)
    except TabularTransformationEvaluationError as exc:
        raise _attach_evaluation_detail(exc, **detail) from exc
    if precise and not value_type:
        numeric_types = (int, float, Decimal)
        if (
            isinstance(coerced_left, numeric_types)
            and isinstance(coerced_right, numeric_types)
            and not (isinstance(coerced_left, bool) and isinstance(coerced_right, bool))
        ):
            coerced_left = _parse_decimal_value(coerced_left, precise=True)
            coerced_right = _parse_decimal_value(coerced_right, precise=True)
    if value_type in {"", "string"} and isinstance(coerced_left, str) and isinstance(coerced_right, str):
        if not case_sensitive:
            coerced_left = coerced_left.casefold()
            coerced_right = coerced_right.casefold()
    try:
        if op_name == "eq":
            return coerced_left == coerced_right
        if op_name == "ne":
            return coerced_left != coerced_right
        if op_name == "lt":
            return coerced_left < coerced_right
        if op_name == "lte":
            return coerced_left <= coerced_right
        if op_name == "gt":
            return coerced_left > coerced_right
        if op_name == "gte":
            return coerced_left >= coerced_right
    except TypeError as exc:
        raise _attach_evaluation_detail(
            TabularTransformationEvaluationError("Comparison operands have incompatible types"), **detail,
        ) from exc
    raise TabularTransformationEvaluationError("Comparison operation is unsupported")


def _is_empty_value(value):
    return value is None or value == "" or value == [] or value == {}


class _EvaluationContext:
    def __init__(self, source_row, derived_values, version=TABULAR_TRANSFORMATION_SPEC_VERSION):
        self.source_row = source_row if isinstance(source_row, dict) else {}
        self.derived_values = derived_values
        self.precise = version == TABULAR_TRANSFORMATION_PRECISE_SPEC_VERSION
        self.step_count = 0
        self.field_index = None
        # Whether an empty cell is no value (the calculation engine's rule) or an error
        # (a saved transformation, which has no coverage to report it in).
        self.empty_is_no_value = False
        # Whether the field being evaluated met an empty cell where it needed a value.
        self.no_value = False

    def prepare_value(self, value):
        if self.precise and isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
            return _parse_decimal_value(value, precise=True)
        return value

    def consume_step(self):
        self.step_count += 1
        if self.step_count > TABULAR_TRANSFORMATION_MAX_EXPRESSION_STEPS:
            raise TabularTransformationEvaluationError("Transformation evaluation exceeded the step limit")


def _evaluate_numeric_operands(expression, context):
    operands = (
        expression["values"]
        if "values" in expression
        else [expression.get("left"), expression.get("right")]
    )
    result = []
    for value_index, value_expression in enumerate(operands):
        value = _evaluate_expression(value_expression, context)
        if context.empty_is_no_value and is_no_value(value):
            # An empty cell is no value, and arithmetic on no value gives no value (from
            # 0.261.524), in every program alike. It was an error each program had to
            # guard against in its own way: 83 of the 345 findings of one test run, and
            # a reason two programs over one table gave two figures.
            context.no_value = True
            return None
        try:
            result.append(_parse_decimal_value(value, precise=context.precise))
        except TabularTransformationEvaluationError as exc:
            raise _attach_evaluation_detail(
                exc,
                category="numeric_operand",
                role="arithmetic_operand",
                expected_type="number",
                field_index=context.field_index,
                expression_index=context.step_count,
                value_index=value_index,
                left_category=_native_value_category(value),
                value_kind=tabular_value_kind(value),
            ) from _attach_evaluation_feedback(
                exc, operand_position=value_index, operand=_operand_reference(value_expression),
            )
    return result


def _evaluate_precise_arithmetic(op_name, numeric_values):
    result = numeric_values[0]
    for value in numeric_values[1:]:
        if op_name == "add":
            result += value
        elif op_name == "subtract":
            result -= value
        elif op_name == "multiply":
            result *= value
        else:
            if value == 0:
                raise TabularTransformationEvaluationError("Division by zero is not allowed")
            result /= value
        _validate_precise_decimal(result)
    return result


def _evaluate_rounded_division(expression, context, scale, rounding_mode):
    """Round a direct quotient exactly, including non-terminating divisions."""
    context.consume_step()
    numeric_values = _evaluate_numeric_operands(expression, context)
    if numeric_values is None:
        return None
    quotient = Fraction(numeric_values[0])
    negative = numeric_values[0].is_signed()
    for value in numeric_values[1:]:
        if value == 0:
            raise TabularTransformationEvaluationError("Division by zero is not allowed")
        quotient /= Fraction(value)
        negative ^= value.is_signed()
        if max(quotient.numerator.bit_length(), quotient.denominator.bit_length()) > TABULAR_TRANSFORMATION_MAX_ROUND_RATIO_BITS:
            raise TabularTransformationEvaluationError("Rounded division exceeds the bounded precision work limit")
        if abs(quotient) > int(TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS):
            raise TabularTransformationEvaluationError("Numeric result exceeds the bounded range")

    units, remainder = divmod(abs(quotient.numerator) * (10 ** scale), quotient.denominator)
    tie = remainder * 2 == quotient.denominator
    if remainder * 2 > quotient.denominator or (tie and (rounding_mode == "half_up" or units % 2)):
        units += 1
    result = Decimal(units).scaleb(-scale)
    if negative:
        result = result.copy_negate()
    return _validate_precise_decimal(result)


def _evaluate_round_expression(expression, context):
    value_expression = expression["value"]
    scale = expression["scale"]
    rounding_mode = expression["mode"]
    if isinstance(value_expression, dict) and value_expression.get("op") == "divide":
        return _evaluate_rounded_division(value_expression, context, scale, rounding_mode)
    raw_value = _evaluate_expression(value_expression, context)
    if context.empty_is_no_value and is_no_value(raw_value):
        context.no_value = True
        return None
    value = _parse_decimal_value(raw_value, precise=True)
    with localcontext(_PRECISE_DECIMAL_CONTEXT) as rounding_context:
        rounding_context.traps[Inexact] = False
        result = value.quantize(Decimal((0, (1,), -scale)), rounding=TABULAR_TRANSFORMATION_ROUNDING_MODES[rounding_mode])
    return _validate_precise_decimal(result)


def _evaluate_expression(expression, context):
    context.consume_step()
    if not isinstance(expression, dict):
        return context.prepare_value(expression)
    if set(expression) == {"source"}:
        return context.prepare_value(context.source_row.get(expression["source"]))
    if set(expression) == {"field"}:
        field_name = expression["field"]
        if field_name not in context.derived_values:
            raise TabularTransformationEvaluationError("Referenced derived field has not been evaluated")
        return context.prepare_value(context.derived_values.get(field_name))
    if set(expression) == {"value"}:
        return context.prepare_value(expression.get("value"))

    op_name = expression.get("op")
    if op_name == "copy":
        return context.prepare_value(context.source_row.get(expression["source"]))
    if op_name == "round" and context.precise:
        return _evaluate_round_expression(expression, context)
    if op_name in TABULAR_TRANSFORMATION_DATE_OPS and context.precise:
        return _evaluate_date_expression(expression, context)
    if op_name in TABULAR_TRANSFORMATION_DATE_PERIOD_OPS and context.precise:
        return _evaluate_date_period_expression(expression, context)
    if op_name in TABULAR_TRANSFORMATION_FUNCTION_OPS and context.precise:
        return _evaluate_function_expression(expression, context)
    if op_name == "case":
        for branch in expression.get("branches") or []:
            if bool(_evaluate_expression(branch.get("when"), context)):
                return _evaluate_expression(branch.get("then"), context)
        return _evaluate_expression(expression.get("else"), context)
    if op_name == "coalesce":
        for value_expression in expression.get("values") or []:
            value = _evaluate_expression(value_expression, context)
            if not _is_empty_value(value):
                return value
        return None
    if op_name == "all":
        return all(bool(_evaluate_expression(value_expression, context)) for value_expression in expression.get("values") or [])
    if op_name == "any":
        return any(bool(_evaluate_expression(value_expression, context)) for value_expression in expression.get("values") or [])
    if op_name == "not":
        return not bool(_evaluate_expression(expression.get("value"), context))
    if op_name == "is_null":
        return _is_empty_value(_evaluate_expression(expression.get("value"), context))
    if op_name == "in":
        member_value = _evaluate_expression(expression.get("value"), context)
        expected_values = [_evaluate_expression(value, context) for value in expression.get("values") or []]
        if not expression.get("case_sensitive", True) and isinstance(member_value, str):
            member_value = member_value.casefold()
            expected_values = [value.casefold() if isinstance(value, str) else value for value in expected_values]
        if context.precise:
            return any(_compare_values(member_value, value, "eq", precise=True) for value in expected_values)
        return member_value in expected_values
    if op_name in TABULAR_TRANSFORMATION_COMPARISON_OPS:
        left = _evaluate_expression(expression.get("left"), context)
        right = _evaluate_expression(expression.get("right"), context)
        if context.empty_is_no_value and expression.get("value_type") in (
            "number", "integer", "date", "datetime",
        ) and (is_no_value(left) or is_no_value(right)):
            # No value is not less than, more than or equal to a number or a date.
            context.no_value = True
            return False
        return _compare_values(
            left,
            right,
            op_name,
            value_type=expression.get("value_type") or "",
            case_sensitive=expression.get("case_sensitive", True),
            precise=context.precise,
            diagnostic_detail={
                "field_index": context.field_index,
                "expression_index": context.step_count,
            },
        )
    if op_name in TABULAR_TRANSFORMATION_ARITHMETIC_OPS:
        numeric_values = _evaluate_numeric_operands(expression, context)
        if numeric_values is None:
            return None
        if context.precise:
            return _evaluate_precise_arithmetic(op_name, numeric_values)
        if op_name == "add":
            result = sum(numeric_values, Decimal("0"))
        elif op_name == "subtract":
            result = numeric_values[0]
            for value in numeric_values[1:]:
                result -= value
        elif op_name == "multiply":
            result = Decimal("1")
            for value in numeric_values:
                result *= value
        else:
            result = numeric_values[0]
            for value in numeric_values[1:]:
                if value == 0:
                    raise TabularTransformationEvaluationError("Division by zero is not allowed")
                result /= value
        if abs(result) > TABULAR_TRANSFORMATION_MAX_NUMERIC_ABS:
            raise TabularTransformationEvaluationError("Numeric result exceeds the bounded range")
        return _decimal_to_json_value(result)
    raise TabularTransformationEvaluationError("Transformation operation is unsupported")


def _validate_evaluated_field_value(field_descriptor, field_value, precise=False):
    if field_value == "" and str(field_descriptor.get("type") or "").strip().lower() in (
        "integer", "number", "date",
    ):
        # An empty cell is no value (from 0.261.524). In a number or date field it is null,
        # which a field that may be empty holds and one declared non-nullable refuses below.
        # It was refused as "a number is empty" whether or not the field could be empty,
        # the most frequent finding of a calculation's author in every test run.
        field_value = None
    if field_value is None:
        if field_descriptor.get("nullable") is False:
            raise TabularTransformationEvaluationError("Non-nullable deterministic field evaluated to null")
        return None
    field_type = str(field_descriptor.get("type") or "").strip().lower()
    if field_type == "string" and not isinstance(field_value, str):
        field_value = str(field_value)
    elif field_type == "integer":
        parsed_value = _parse_decimal_value(field_value, precise=precise)
        if parsed_value != parsed_value.to_integral_value():
            raise TabularTransformationEvaluationError("Deterministic integer field evaluated to a fractional value")
        field_value = parsed_value if precise else int(parsed_value)
    elif field_type == "number":
        parsed_value = _parse_decimal_value(field_value, precise=precise)
        field_value = parsed_value if precise else _decimal_to_json_value(parsed_value)
    elif field_type == "boolean" and not isinstance(field_value, bool):
        field_value = _coerce_comparison_value(field_value, "boolean")
    elif field_type == "date":
        field_value = _parse_date_value(field_value).isoformat()
    elif field_type == "object" and not isinstance(field_value, dict):
        raise TabularTransformationEvaluationError("Deterministic object field evaluated to a non-object value")
    elif field_type == "array" and not isinstance(field_value, list):
        raise TabularTransformationEvaluationError("Deterministic array field evaluated to a non-array value")
    allowed_values = field_descriptor.get("allowed_values")
    if allowed_values is not None:
        if precise:
            matches_allowed_value = any(
                _compare_values(
                    field_value,
                    value,
                    "eq",
                    value_type=field_type if field_type in {"number", "integer"} else "",
                    precise=True,
                )
                for value in allowed_values
                if value is not None
            )
        else:
            matches_allowed_value = field_value in allowed_values
        if not matches_allowed_value:
            raise TabularTransformationEvaluationError("Deterministic field evaluated outside allowed values")
    return field_value


def _project_precise_public_value(value, context, depth=0):
    context.consume_step()
    if depth > TABULAR_TRANSFORMATION_MAX_EXPRESSION_DEPTH:
        raise TabularTransformationEvaluationError("Public transformation value is too deep")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return _decimal_to_json_value(_parse_decimal_value(value, precise=True), precise=True)
    if isinstance(value, str):
        if len(value) > TABULAR_TRANSFORMATION_MAX_STRING_LENGTH:
            raise TabularTransformationEvaluationError("Public transformation string is too long")
        return value
    if isinstance(value, (dict, list)):
        if len(value) > TABULAR_TRANSFORMATION_MAX_LIST_ITEMS:
            raise TabularTransformationEvaluationError("Public transformation collection is too large")
        if isinstance(value, list):
            return [_project_precise_public_value(item, context, depth=depth + 1) for item in value]
        projected_value = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key or len(key) > TABULAR_TRANSFORMATION_MAX_FIELD_NAME_LENGTH:
                raise TabularTransformationEvaluationError("Public transformation object key is invalid")
            projected_value[key] = _project_precise_public_value(item, context, depth=depth + 1)
        return projected_value
    raise TabularTransformationEvaluationError("Public transformation value is not JSON compatible")


def evaluate_tabular_transformation_row(
    transformation_spec, source_row, notes=None, *, empty_is_no_value=False,
):
    """Evaluate deterministic fields, projecting v2 decimals only after dependencies.

    V2 arithmetic must be exact within 64 coefficient digits and an exponent
    magnitude of 128. Non-terminating division requires a directly enclosing
    ``round`` node; other inexact arithmetic fails rather than guessing a rule.
    Numeric JSON output must round-trip through its float decimal text, and
    integers must be within the interoperable 53-bit range. An explicit string
    field preserves decimal text when numeric projection is not representable.
    Supply decimal strings when input precision matters: existing floats are
    interpreted through their decimal text, not recovered to their original value.

    With ``empty_is_no_value`` an empty cell is no value: arithmetic, round and date
    operations on it give no value and a typed comparison with it is false. ``notes`` (a
    dict) then counts, by field name, the rows in which that happened, so what was left
    out is reported and not silent. Without it an empty operand is an error, as before.
    """
    normalized_spec = normalize_tabular_transformation_spec(transformation_spec)
    if not normalized_spec:
        return {}
    normalized_fields = list(normalized_spec.get("fields") or [])
    fields_by_name = {field["name"]: field for field in normalized_fields}
    derived_values = {}
    context = _EvaluationContext(source_row, derived_values, version=normalized_spec["version"])
    context.empty_is_no_value = bool(empty_is_no_value) and context.precise
    try:
        with localcontext(_PRECISE_DECIMAL_CONTEXT) if context.precise else nullcontext():
            for field_name in normalized_spec.get("deterministic_field_order") or []:
                field_descriptor = fields_by_name[field_name]
                context.field_index = normalized_spec["fields"].index(field_descriptor)
                context.no_value = False
                try:
                    derived_values[field_name] = _validate_evaluated_field_value(
                        field_descriptor,
                        _evaluate_expression(field_descriptor.get("expression"), context),
                        precise=context.precise,
                    )
                    if notes is not None and context.no_value:
                        notes[field_name] = notes.get(field_name, 0) + 1
                except TabularTransformationEvaluationError as exc:
                    # Which field it was, by the name its author gave it, and what it reads.
                    references = set()
                    _collect_expression_references(field_descriptor.get("expression"), references, set())
                    _attach_evaluation_detail(exc, field_index=context.field_index)
                    raise _attach_evaluation_feedback(
                        exc, field=field_name, field_type=field_descriptor.get("type"),
                        field_declared_nullable=field_descriptor.get("nullable"),
                        columns_the_field_reads=sorted(references)[:50],
                    )
            return {
                field["name"]: (
                    _project_precise_public_value(derived_values[field["name"]], context)
                    if context.precise else derived_values[field["name"]]
                )
                for field in normalized_fields
                if field["name"] in derived_values
            }
    except Inexact as exc:
        raise TabularTransformationEvaluationError(
            "Numeric operation is not exact within bounded precision; round a division directly or revise the operands"
        ) from exc
    except DecimalException as exc:
        raise TabularTransformationEvaluationError("Numeric operation exceeds bounded decimal limits") from exc


def evaluate_tabular_transformation_rows(transformation_spec, source_rows):
    """Evaluate deterministic fields for source rows in source order."""
    normalized_spec = normalize_tabular_transformation_spec(transformation_spec)
    return [
        evaluate_tabular_transformation_row(normalized_spec, source_row)
        for source_row in list(source_rows or [])
    ]


def _aggregate_ordered_dates(values, operation, value_type, diagnostic_detail, notes=None):
    """The earliest or latest date of a column, as ISO 8601 text.

    ``date`` orders calendar days and leaves the time of day out. ``datetime`` orders whole
    instants. An empty cell is no value and is left out, as it is in a sum.
    """
    reader = _parse_date_value if value_type == "date" else _parse_moment_value
    result = result_cell = None
    remaining = enumerate(values)
    for value_index, raw in remaining:
        if is_no_value(raw):
            if notes is not None:
                notes["empty"] = notes.get("empty", 0) + 1
            continue
        try:
            value = reader(raw)
            if result is None or (value < result if operation == "min" else value > result):
                result, result_cell = value, raw
        except (TabularTransformationEvaluationError, TypeError) as exc:
            # Counted as a numeric measure counts them: one stray cell and a whole column that
            # holds no dates are different faults.
            unreadable, total = 1, value_index + 1
            for _later_index, later in remaining:
                total += 1
                if is_no_value(later):
                    continue
                try:
                    reader(later)
                except TabularTransformationEvaluationError:
                    unreadable += 1
            failure = exc if isinstance(exc, TabularTransformationEvaluationError) else (
                TabularTransformationEvaluationError("Date values mix a time zone offset with none")
            )
            raise _attach_evaluation_detail(
                failure,
                category="aggregate_value",
                role="aggregate_measure",
                expected_type=value_type,
                value_index=value_index,
                left_category=_native_value_category(raw),
                value_kind=tabular_value_kind(raw),
                unreadable_value_count=unreadable,
                value_count=total,
                **(diagnostic_detail or {}),
            ) from exc
    if result is None:
        return None
    if value_type == "date":
        return result.isoformat()
    # The cell itself, as the table writes it (from 0.261.554). The instant rewritten in one
    # form ("...Z" became "...+00:00") no longer equalled the cell it came from, so a join of
    # the latest time back to its rows matched nothing (run 14: every shelter was reported
    # without an occupancy record).
    return result_cell if type(result_cell) is str else _moment_text(result)


def aggregate_precise_tabular_values(
    values, operation, *, value_type="number", diagnostic_detail=None, notes=None,
):
    """Aggregate a column exactly: decimal text for numbers, ISO 8601 text for dates.

    ``value_type`` is what the measure's author declared the column to hold. Nothing is
    inferred from the cells: a date column read as numbers is a finding, not a guess.

    An empty cell is no value and is left out (from 0.261.524); ``notes["empty"]`` counts
    them. A sum, min or max over cells that are all empty is no value, not zero. A sum
    over no rows at all is zero, as before.
    """
    if operation not in {"sum", "min", "max"}:
        raise TabularTransformationEvaluationError("Numeric aggregation is unsupported")
    if value_type not in TABULAR_AGGREGATE_VALUE_TYPES:
        raise TabularTransformationEvaluationError("Aggregate value type is unsupported")
    if value_type != "number":
        if operation == "sum":
            raise TabularTransformationEvaluationError("Date aggregation supports only min and max")
        return _aggregate_ordered_dates(values, operation, value_type, diagnostic_detail, notes)
    result = Decimal(0) if operation == "sum" else None
    read = left_out = 0
    try:
        with localcontext(_PRECISE_DECIMAL_CONTEXT):
            remaining = enumerate(values)
            for value_index, raw in remaining:
                if is_no_value(raw):
                    left_out += 1
                    continue
                try:
                    value = _parse_decimal_value(raw, precise=True)
                    read += 1
                    if operation == "sum":
                        result = _validate_precise_decimal(result + value)
                    elif result is None or (value < result if operation == "min" else value > result):
                        result = value
                except TabularTransformationEvaluationError as exc:
                    # The rest of this measure's values are read once more, only to count how
                    # many cannot be read as a number: one stray cell and a whole column of text
                    # are different faults, and the first value alone does not say which.
                    unreadable, total = 1, value_index + 1
                    for _later_index, later in remaining:
                        total += 1
                        if is_no_value(later):
                            continue
                        try:
                            _parse_decimal_value(later, precise=True)
                        except TabularTransformationEvaluationError:
                            unreadable += 1
                    raise _attach_evaluation_detail(
                        exc,
                        category="aggregate_value",
                        role="aggregate_measure",
                        expected_type="number",
                        value_index=value_index,
                        left_category=_native_value_category(raw),
                        value_kind=tabular_value_kind(raw),
                        unreadable_value_count=unreadable,
                        value_count=total,
                        **(diagnostic_detail or {}),
                    ) from exc
            if left_out and notes is not None:
                notes["empty"] = notes.get("empty", 0) + left_out
            return None if result is None or (left_out and not read) else format(result, "f")
    except DecimalException as exc:
        raise TabularTransformationEvaluationError("Numeric aggregation exceeds bounded decimal limits") from exc
