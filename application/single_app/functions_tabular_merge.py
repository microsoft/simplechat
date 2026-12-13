# functions_tabular_merge.py
"""Deterministic merging and inspection of CSV and Excel files.

Version: 1.0.189
Implemented in: 0.261.239
Reconciliation policies, sheet modes, duplicate removal, sorting and inspection added in: 0.261.240
Single-file merges for workflow files found at run time (min_sources=1) added in: 0.261.241
Workbooks with unsafe or unreadable XML refused in: 0.261.245
Spooled rows written to the container's scratch directory in: 0.261.247
CodeQL cleanup for intentionally ignored reader cleanup failures added in: 0.261.248
Complete calculation readers, selectors and formula-cache refusal added in: 0.261.437
Complete bounded calculation-context preparation added in: 0.261.446

The engine is pure: it receives already-authorized byte loaders, never resolves
documents, settings, storage, routes, or models, and performs no model work.
Values are kept as text so leading zeros, codes, and identifiers survive exactly.
Rows are spooled to a bounded temporary file during the single parse, so callers
learn the exact row count before they persist or render the merged result.

Schema policies decide which columns the merged table has:

- ``by_name``: every file has the same columns, in any order (the first file's spelling is kept).
- ``exact_order``: every file has the same columns in the same order.
- ``union``: every column from every file; a file without a column leaves it blank (null).
- ``mapped``: exactly the requested ``columns``; other columns are left out and reported.

``column_aliases`` rename alternative headers to one target name before matching, under
every policy. Files whose columns do not fit fail the merge, or are left out and reported
when ``on_incompatible`` is ``exclude``.
"""

import bisect
import codecs
import csv
from array import array
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import io
import json
import math
import os
import posixpath
import re
import tempfile
from typing import Callable, List, Mapping, Optional, Sequence, Tuple
import unicodedata
import zipfile
from xml.etree import ElementTree

from functions_ooxml_package_guard import UnreadablePackageError, first_unsafe_xml_part
from functions_tabular_date_formats import DateFormatCandidates
from functions_tabular_transformations import (
    TABULAR_VALUE_KINDS, tabular_cell_date, tabular_column_reading, tabular_number_readings,
    tabular_value_kind,
)
from functions_temp_files import scratch_file_dir

TABULAR_MERGE_REPORT_VERSION = "tabular-merge-report-v1"
TABULAR_INSPECTION_VERSION = "tabular-inspection-v1"

SCHEMA_POLICY_BY_NAME = "by_name"
SCHEMA_POLICY_EXACT_ORDER = "exact_order"
SCHEMA_POLICY_UNION = "union"
SCHEMA_POLICY_MAPPED = "mapped"
TABULAR_MERGE_SCHEMA_POLICIES = (
    SCHEMA_POLICY_BY_NAME, SCHEMA_POLICY_EXACT_ORDER, SCHEMA_POLICY_UNION, SCHEMA_POLICY_MAPPED,
)

SHEETS_FIRST = "first"
SHEETS_ALL = "all"
TABULAR_MERGE_SHEET_MODES = (SHEETS_FIRST, SHEETS_ALL)

ON_INCOMPATIBLE_FAIL = "fail"
ON_INCOMPATIBLE_EXCLUDE = "exclude"
TABULAR_MERGE_INCOMPATIBLE_MODES = (ON_INCOMPATIBLE_FAIL, ON_INCOMPATIBLE_EXCLUDE)

DEDUPE_NONE = "none"
DEDUPE_EXACT_ROWS = "exact_rows"
DEDUPE_KEY_COLUMNS = "key_columns"
TABULAR_MERGE_DEDUPE_MODES = (DEDUPE_NONE, DEDUPE_EXACT_ROWS, DEDUPE_KEY_COLUMNS)
DEDUPE_KEEP_FIRST = "first"
DEDUPE_KEEP_LAST = "last"
TABULAR_MERGE_DEDUPE_KEEP = (DEDUPE_KEEP_FIRST, DEDUPE_KEEP_LAST)

SORT_TYPE_TEXT = "text"
SORT_TYPE_NUMBER = "number"
SORT_TYPE_DATE = "date"
TABULAR_MERGE_SORT_TYPES = (SORT_TYPE_TEXT, SORT_TYPE_NUMBER, SORT_TYPE_DATE)

TABULAR_MERGE_FORMAT_CSV = "csv"
TABULAR_MERGE_FORMAT_XLSX = "xlsx"
TABULAR_MERGE_FORMAT_XLS = "xls"
TABULAR_MERGE_EXTENSION_FORMATS = {
    ".csv": TABULAR_MERGE_FORMAT_CSV,
    ".xlsx": TABULAR_MERGE_FORMAT_XLSX,
    ".xlsm": TABULAR_MERGE_FORMAT_XLSX,
    ".xls": TABULAR_MERGE_FORMAT_XLS,
}
TABULAR_MERGE_SUPPORTED_EXTENSIONS = tuple(TABULAR_MERGE_EXTENSION_FORMATS)

DEFAULT_SOURCE_COLUMN_NAME = "Source File"
DEFAULT_SHEET_COLUMN_NAME = "Source Sheet"
MAX_SOURCE_COLUMN_NAME_CHARS = 128
MAX_SHEET_NAME_CHARS = 31
MAX_COLUMN_NAME_BYTES = 256
MAX_HEADER_ROW = 1000
MAX_MAPPED_COLUMNS = 255
MAX_ALIAS_TARGETS = 256
MAX_ALIASES_PER_TARGET = 32
MAX_DEDUPE_COLUMNS = 16
MAX_SORT_COLUMNS = 3
DEFAULT_INSPECT_SAMPLE_ROWS = 3
MAX_INSPECT_SAMPLE_ROWS = 10

SOURCE_STATUS_MERGED = "merged"
SOURCE_STATUS_COMPATIBLE = "compatible"
SOURCE_STATUS_SCHEMA_MISMATCH = "schema_mismatch"
SOURCE_STATUS_EXCLUDED = "excluded"
SOURCE_STATUS_SKIPPED = "skipped"
SOURCE_STATUS_NOT_PROCESSED = "not_processed"

_CSV_DELIMITERS = (",", ";", "\t", "|")
_CSV_SNIFF_BYTES = 64 * 1024
_SPOOL_MEMORY_BYTES = 8 * 1024 * 1024
_CANCEL_CHECK_INTERVAL = 1000
_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_MAX_EXACT_INTEGER_FLOAT = float(2 ** 53)
_INSPECT_CELL_CHARS = 80
_INSPECT_MAX_BYTES = 96 * 1024
_NUMBER_TEXT = re.compile(
    r"[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
)
_CURRENCY_PREFIXES = "$\u20ac\u00a3\u00a5"
_NOT_WORD = re.compile(r"[\W_]+")

_EXCEL_LIMITATIONS = (
    "Excel formulas are merged as their last calculated values; a workbook saved without "
    "calculated values merges those cells as blanks.",
    "Excel numbers, booleans and dates are written as plain text, with dates in ISO 8601 form.",
)
_EXCLUDED_LIMITATION = (
    "{count} of {total} file(s) or sheet(s) were left out because their columns don't fit the "
    "merge; the merge report lists each one and why."
)
_BLANK_COLUMNS_LIMITATION = (
    "Columns that some files don't have are left blank for those files' rows; the merge report "
    "lists the missing columns."
)
_IGNORED_COLUMNS_LIMITATION = (
    "Columns that aren't in the requested column list were left out; the merge report lists them."
)


class TabularMergeError(ValueError):
    """A safe, user-presentable merge failure with a stable code."""

    def __init__(self, code, message, *, report=None, details=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.report = report
        self.details = dict(details or {})


class TabularMergeCancelled(TabularMergeError):
    """The caller asked the merge to stop."""

    def __init__(self):
        super().__init__("cancelled", "The merge was cancelled.")


@dataclass(frozen=True)
class TabularMergeLimits:
    """Bounds for one merge; every value must be a positive integer."""

    max_sources: int = 10
    max_total_rows: int = 250_000
    max_source_bytes: int = 100 * 1024 * 1024
    max_columns: int = 256
    max_header_bytes: int = 256
    max_cell_chars: int = 32_767
    max_workbook_uncompressed_bytes: int = 512 * 1024 * 1024
    max_workbook_entries: int = 10_000
    max_sort_rows: int = 250_000
    max_sheets_per_source: int = 100

    def __post_init__(self):
        for name in (
            "max_sources", "max_total_rows", "max_source_bytes", "max_columns",
            "max_header_bytes", "max_cell_chars", "max_workbook_uncompressed_bytes",
            "max_workbook_entries", "max_sort_rows", "max_sheets_per_source",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if self.max_sources < 2:
            raise ValueError("max_sources must allow at least two sources.")


@dataclass(frozen=True)
class TabularMergeSort:
    """One sort key: a merged column, its direction and how its values compare."""

    column: str
    descending: bool = False
    value_type: str = SORT_TYPE_TEXT

    def __post_init__(self):
        name = _display_header(self.column) if isinstance(self.column, str) else ""
        if not name or len(name.encode("utf-8")) > MAX_COLUMN_NAME_BYTES:
            raise TabularMergeError("invalid_options", "Each sort key needs a column name.")
        object.__setattr__(self, "column", name)
        if type(self.descending) is not bool:
            raise TabularMergeError("invalid_options", "A sort direction must be true or false.")
        if self.value_type not in TABULAR_MERGE_SORT_TYPES:
            raise TabularMergeError(
                "invalid_options", f"A sort type must be one of: {', '.join(TABULAR_MERGE_SORT_TYPES)}.",
            )

    def to_dict(self):
        return {"column": self.column, "descending": self.descending, "value_type": self.value_type}


@dataclass(frozen=True)
class TabularMergeOptions:
    """How sources are matched, combined, de-duplicated, ordered and attributed."""

    schema_policy: str = SCHEMA_POLICY_BY_NAME
    sheet: Optional[str] = None
    include_source_column: bool = True
    source_column_name: str = DEFAULT_SOURCE_COLUMN_NAME
    sheets: str = SHEETS_FIRST
    header_row: Optional[int] = None
    columns: Tuple[str, ...] = ()
    column_aliases: Tuple[Tuple[str, Tuple[str, ...]], ...] = ()
    on_incompatible: str = ON_INCOMPATIBLE_FAIL
    dedupe: str = DEDUPE_NONE
    dedupe_columns: Tuple[str, ...] = ()
    dedupe_keep: str = DEDUPE_KEEP_FIRST
    sort_by: Tuple[TabularMergeSort, ...] = ()

    def __post_init__(self):
        if self.schema_policy not in TABULAR_MERGE_SCHEMA_POLICIES:
            raise TabularMergeError(
                "invalid_options",
                f"Schema policy must be one of: {', '.join(TABULAR_MERGE_SCHEMA_POLICIES)}.",
            )
        _validate_table_selection(self.sheet, self.sheets, self.header_row)
        if type(self.include_source_column) is not bool:
            raise TabularMergeError("invalid_options", "include_source_column must be true or false.")
        name = _display_header(self.source_column_name) if isinstance(self.source_column_name, str) else ""
        if not name or len(name) > MAX_SOURCE_COLUMN_NAME_CHARS or len(name.encode("utf-8")) > 240:
            raise TabularMergeError(
                "invalid_options",
                f"The source column name must be 1 to {MAX_SOURCE_COLUMN_NAME_CHARS} characters.",
            )

        columns = _column_names(self.columns, "The requested columns", maximum=MAX_MAPPED_COLUMNS)
        object.__setattr__(self, "columns", columns)
        if self.schema_policy == SCHEMA_POLICY_MAPPED and not columns:
            raise TabularMergeError("invalid_options", "The mapped policy needs the list of columns to keep.")
        if self.schema_policy != SCHEMA_POLICY_MAPPED and columns:
            raise TabularMergeError("invalid_options", "A list of columns is used only by the mapped policy.")

        aliases = _alias_pairs(self.column_aliases)
        object.__setattr__(self, "column_aliases", aliases)
        if self.schema_policy == SCHEMA_POLICY_MAPPED:
            targets = {normalize_header_name(column) for column in columns}
            if any(normalize_header_name(target) not in targets for target, _ in aliases):
                raise TabularMergeError(
                    "invalid_options", "Every alias must rename a header to one of the requested columns.",
                )

        if self.on_incompatible not in TABULAR_MERGE_INCOMPATIBLE_MODES:
            raise TabularMergeError(
                "invalid_options",
                f"on_incompatible must be one of: {', '.join(TABULAR_MERGE_INCOMPATIBLE_MODES)}.",
            )
        if self.dedupe not in TABULAR_MERGE_DEDUPE_MODES:
            raise TabularMergeError(
                "invalid_options", f"dedupe must be one of: {', '.join(TABULAR_MERGE_DEDUPE_MODES)}.",
            )
        if self.dedupe_keep not in TABULAR_MERGE_DEDUPE_KEEP:
            raise TabularMergeError(
                "invalid_options", f"dedupe_keep must be one of: {', '.join(TABULAR_MERGE_DEDUPE_KEEP)}.",
            )
        dedupe_columns = _column_names(
            self.dedupe_columns, "The duplicate key columns", maximum=MAX_DEDUPE_COLUMNS,
        )
        object.__setattr__(self, "dedupe_columns", dedupe_columns)
        if self.dedupe == DEDUPE_KEY_COLUMNS and not dedupe_columns:
            raise TabularMergeError("invalid_options", "Removing duplicates by key needs the key columns.")
        if self.dedupe != DEDUPE_KEY_COLUMNS and dedupe_columns:
            raise TabularMergeError("invalid_options", "Key columns are used only when removing duplicates by key.")

        sort_by = tuple(
            item if isinstance(item, TabularMergeSort) else _sort_from_mapping(item)
            for item in (self.sort_by or ())
        )
        if len(sort_by) > MAX_SORT_COLUMNS:
            raise TabularMergeError("invalid_options", f"Sort by at most {MAX_SORT_COLUMNS} columns.")
        if len({normalize_header_name(item.column) for item in sort_by}) != len(sort_by):
            raise TabularMergeError("invalid_options", "Each column can be sorted on only once.")
        object.__setattr__(self, "sort_by", sort_by)

    def policy_report(self):
        """The options as plain data for the merge report."""
        return {
            "schema_policy": self.schema_policy,
            "sheet": self.sheet,
            "sheets": self.sheets,
            "header_row": self.header_row,
            "include_source_column": self.include_source_column,
            "source_column_name": _display_header(self.source_column_name) if self.include_source_column else None,
            "columns": list(self.columns),
            "column_aliases": {target: list(aliases) for target, aliases in self.column_aliases},
            "on_incompatible": self.on_incompatible,
            "dedupe": self.dedupe,
            "dedupe_columns": list(self.dedupe_columns),
            "dedupe_keep": self.dedupe_keep if self.dedupe != DEDUPE_NONE else None,
            "sort_by": [item.to_dict() for item in self.sort_by],
        }


@dataclass(frozen=True)
class TabularInspectOptions:
    """Which sheets and header row to inspect, and how many sample rows to keep."""

    sheet: Optional[str] = None
    sheets: str = SHEETS_FIRST
    header_row: Optional[int] = None
    sample_rows: int = DEFAULT_INSPECT_SAMPLE_ROWS

    def __post_init__(self):
        _validate_table_selection(self.sheet, self.sheets, self.header_row)
        if type(self.sample_rows) is not int or not 0 <= self.sample_rows <= MAX_INSPECT_SAMPLE_ROWS:
            raise TabularMergeError(
                "invalid_options", f"Sample rows must be a whole number from 0 to {MAX_INSPECT_SAMPLE_ROWS}.",
            )


@dataclass(frozen=True)
class TabularMergeSource:
    """One authorized source. ``load_bytes`` returns the original file bytes."""

    source_id: str
    file_name: str
    load_bytes: Callable[[], bytes] = field(repr=False)
    extension: str = ""

    def resolved_extension(self):
        extension = (self.extension or os.path.splitext(self.file_name or "")[1]).strip().lower()
        if extension and not extension.startswith("."):
            extension = f".{extension}"
        return extension


def _validate_table_selection(sheet, sheets, header_row):
    if sheet is not None:
        if not isinstance(sheet, str) or not sheet.strip():
            raise TabularMergeError("invalid_options", "A sheet name must be nonempty text.")
        if len(sheet) > MAX_SHEET_NAME_CHARS:
            raise TabularMergeError(
                "invalid_options", f"A sheet name has at most {MAX_SHEET_NAME_CHARS} characters.",
            )
    if sheets not in TABULAR_MERGE_SHEET_MODES:
        raise TabularMergeError(
            "invalid_options", f"sheets must be one of: {', '.join(TABULAR_MERGE_SHEET_MODES)}.",
        )
    if sheet is not None and sheets == SHEETS_ALL:
        raise TabularMergeError("invalid_options", "Name one sheet, or read all sheets, but not both.")
    if header_row is not None and (type(header_row) is not int or not 1 <= header_row <= MAX_HEADER_ROW):
        raise TabularMergeError(
            "invalid_options", f"The header row must be a whole number from 1 to {MAX_HEADER_ROW}.",
        )


def _column_name(value, label):
    name = _display_header(value) if isinstance(value, str) else ""
    if not name or len(name.encode("utf-8")) > MAX_COLUMN_NAME_BYTES:
        raise TabularMergeError(
            "invalid_options", f"{label} must be nonempty names of at most {MAX_COLUMN_NAME_BYTES} bytes.",
        )
    return name


def _column_names(values, label, *, maximum):
    if values is None:
        return ()
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise TabularMergeError("invalid_options", f"{label} must be a list of column names.")
    names = tuple(_column_name(value, label) for value in values)
    if len(names) > maximum:
        raise TabularMergeError("invalid_options", f"{label} can name at most {maximum} columns.")
    if len({name.casefold() for name in names}) != len(names):
        raise TabularMergeError("invalid_options", f"{label} name a column more than once.")
    return names


def _alias_pairs(value):
    """Validated ``((target, (alias, ...)), ...)``; identity aliases are dropped."""
    if not value:
        return ()
    if isinstance(value, Mapping):
        items = list(value.items())
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        raise TabularMergeError("invalid_options", "Column aliases must map each column to its other names.")
    if len(items) > MAX_ALIAS_TARGETS:
        raise TabularMergeError("invalid_options", f"Column aliases can rename at most {MAX_ALIAS_TARGETS} columns.")
    pairs = []
    targets = {}
    for item in items:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise TabularMergeError("invalid_options", "Column aliases must map each column to its other names.")
        target, aliases = item
        target = _column_name(target, "Alias targets")
        if target.casefold() in targets:
            raise TabularMergeError("invalid_options", "Column aliases name a target column more than once.")
        if isinstance(aliases, (str, bytes)) or not isinstance(aliases, (list, tuple)) or not aliases:
            raise TabularMergeError("invalid_options", "Each aliased column needs a list of its other names.")
        if len(aliases) > MAX_ALIASES_PER_TARGET:
            raise TabularMergeError(
                "invalid_options", f"A column can have at most {MAX_ALIASES_PER_TARGET} other names.",
            )
        names = []
        for alias in aliases:
            name = _column_name(alias, "Column aliases")
            if name.casefold() != target.casefold() and name.casefold() not in {item.casefold() for item in names}:
                names.append(name)
        targets[target.casefold()] = names
        pairs.append((target, tuple(names)))
    seen = {}
    for target, names in pairs:
        for name in names:
            key = name.casefold()
            if key in targets:
                raise TabularMergeError(
                    "invalid_options", f'"{name}" is both a column name and another column\'s alias.',
                )
            if key in seen and seen[key] != target.casefold():
                raise TabularMergeError("invalid_options", f'"{name}" is an alias of more than one column.')
            seen[key] = target.casefold()
    return tuple((target, names) for target, names in pairs if names)


def _sort_from_mapping(value):
    if not isinstance(value, Mapping):
        raise TabularMergeError("invalid_options", "Each sort key must name a column.")
    unknown = set(value) - {"column", "descending", "value_type"}
    if unknown:
        raise TabularMergeError("invalid_options", "A sort key has an unsupported setting.")
    return TabularMergeSort(
        column=value.get("column"),
        descending=value.get("descending", False),
        value_type=value.get("value_type", SORT_TYPE_TEXT),
    )


def tabular_merge_format_for_file_name(file_name):
    """The merge reader format for a file name, or None when unsupported."""
    extension = os.path.splitext(str(file_name or ""))[1].strip().lower()
    return TABULAR_MERGE_EXTENSION_FORMATS.get(extension)


def tabular_merge_options_from_arguments(arguments, *, mapping=None, mapping_bound=False):
    """Engine options from plan arguments; a bound column mapping makes the policy ``mapped``.

    At planning time the mapping is not prepared yet, so ``mapping_bound`` checks that the
    other arguments can be combined with one. Invalid combinations raise ``invalid_options``.
    """
    arguments = arguments if isinstance(arguments, Mapping) else {}
    policy = arguments.get("schema_policy") or SCHEMA_POLICY_BY_NAME
    columns = arguments.get("columns") or ()
    aliases = arguments.get("column_aliases") or ()
    if mapping is not None or mapping_bound:
        if columns or aliases:
            raise TabularMergeError(
                "invalid_options", "Use either a bound column mapping or explicit columns and aliases, not both.",
            )
        if policy not in (SCHEMA_POLICY_BY_NAME, SCHEMA_POLICY_MAPPED):
            raise TabularMergeError("invalid_options", "A bound column mapping uses the mapped schema policy.")
        policy = SCHEMA_POLICY_MAPPED
        if mapping is None:
            # The prepared mapping supplies the real columns when the merge runs.
            columns = ("Mapped column",)
        else:
            columns = mapping["columns"]
            aliases = mapping["column_aliases"]
    return TabularMergeOptions(
        schema_policy=policy,
        sheet=arguments.get("sheet") or None,
        include_source_column=arguments.get("include_source_column", True) is not False,
        source_column_name=arguments.get("source_column_name") or DEFAULT_SOURCE_COLUMN_NAME,
        sheets=arguments.get("sheets") or SHEETS_FIRST,
        header_row=arguments.get("header_row"),
        columns=columns,
        column_aliases=aliases,
        on_incompatible=arguments.get("on_incompatible") or ON_INCOMPATIBLE_FAIL,
        dedupe=arguments.get("dedupe") or DEDUPE_NONE,
        dedupe_columns=arguments.get("dedupe_columns") or (),
        dedupe_keep=arguments.get("dedupe_keep") or DEDUPE_KEEP_FIRST,
        sort_by=arguments.get("sort_by") or (),
    )


def tabular_inspect_options_from_arguments(arguments):
    """Inspection options from plan arguments."""
    arguments = arguments if isinstance(arguments, Mapping) else {}
    sample_rows = arguments.get("sample_rows")
    return TabularInspectOptions(
        sheet=arguments.get("sheet") or None,
        sheets=arguments.get("sheets") or SHEETS_FIRST,
        header_row=arguments.get("header_row"),
        sample_rows=DEFAULT_INSPECT_SAMPLE_ROWS if sample_rows is None else sample_rows,
    )


# ---------------------------------------------------------------------------
# Prepared column mappings
# ---------------------------------------------------------------------------

TABULAR_COLUMN_MAPPING_PROFILE = "tabular_column_mapping_v1"
MAPPING_CONFIDENCE_LEVELS = ("high", "medium", "low")
MAX_MAPPING_ENTRIES = 1024
MAX_MAPPING_NOTES_CHARS = 2000


def tabular_column_mapping_schema():
    """The prepared-content profile a compose step fills to line up differently named columns."""
    name = {"type": "string", "minLength": 1, "maxLength": MAX_COLUMN_NAME_BYTES}
    return {
        "type": "object",
        "description": (
            "How to line up the columns of several CSV or Excel files before merging them. columns "
            "is the merged table's columns in order; use the clearest existing header for each. "
            "mappings lists every header whose name differs from the column it fills, and every "
            "header to leave out (target_column null). A header that already matches a column, "
            "ignoring case and spacing, needs no entry. Map a header only when it holds the same "
            "kind of value; when unsure, keep it as its own column or mark confidence low."
        ),
        "properties": {
            "columns": {
                "type": "array", "items": dict(name), "minItems": 1, "maxItems": MAX_MAPPED_COLUMNS,
                "uniqueItems": True,
            },
            "mappings": {
                "type": "array",
                "maxItems": MAX_MAPPING_ENTRIES,
                "items": {
                    "type": "object",
                    "properties": {
                        "source_column": dict(name, description="A header exactly as it appears in a file."),
                        "target_column": {
                            "type": ["string", "null"], "maxLength": MAX_COLUMN_NAME_BYTES,
                            "description": "The column in columns this header fills, or null to leave it out.",
                        },
                        "confidence": {"type": "string", "enum": list(MAPPING_CONFIDENCE_LEVELS)},
                    },
                    "required": ["source_column", "target_column", "confidence"],
                    "additionalProperties": False,
                },
            },
            "notes": {
                "type": "string", "maxLength": MAX_MAPPING_NOTES_CHARS,
                "description": "A short explanation of the mapping for the user.",
            },
        },
        "required": ["columns", "mappings"],
        "additionalProperties": False,
    }


def tabular_mapping_from_profile(value):
    """Validate a prepared ``tabular_column_mapping_v1`` value; return merge columns and aliases.

    Raises ``invalid_mapping`` when the value breaks the profile: unknown fields, repeated
    columns or headers, a target that isn't a listed column, or a header that is itself a
    different listed column.
    """
    def invalid(message):
        return TabularMergeError("invalid_mapping", message)

    if not isinstance(value, Mapping) or set(value) - {"columns", "mappings", "notes"}:
        raise invalid("A column mapping has only columns, mappings and notes.")
    raw_columns = value.get("columns")
    raw_mappings = value.get("mappings")
    notes = value.get("notes", "")
    if not isinstance(raw_columns, list) or not 1 <= len(raw_columns) <= MAX_MAPPED_COLUMNS:
        raise invalid(f"A column mapping lists 1 to {MAX_MAPPED_COLUMNS} columns.")
    if not isinstance(raw_mappings, list) or len(raw_mappings) > MAX_MAPPING_ENTRIES:
        raise invalid(f"A column mapping has at most {MAX_MAPPING_ENTRIES} mappings.")
    if not isinstance(notes, str) or len(notes) > MAX_MAPPING_NOTES_CHARS:
        raise invalid(f"Mapping notes have at most {MAX_MAPPING_NOTES_CHARS} characters.")
    try:
        columns = _column_names(raw_columns, "The mapped columns", maximum=MAX_MAPPED_COLUMNS)
    except TabularMergeError as exc:
        raise invalid(exc.message) from exc
    targets = {column.casefold(): column for column in columns}
    aliases = {}
    ignored = []
    low_confidence = []
    sources = set()
    for item in raw_mappings:
        if not isinstance(item, Mapping) or set(item) != {"source_column", "target_column", "confidence"}:
            raise invalid("Each mapping has exactly source_column, target_column and confidence.")
        if item["confidence"] not in MAPPING_CONFIDENCE_LEVELS:
            raise invalid(f"Mapping confidence is one of: {', '.join(MAPPING_CONFIDENCE_LEVELS)}.")
        try:
            source = _column_name(item["source_column"], "Mapped headers")
        except TabularMergeError as exc:
            raise invalid(exc.message) from exc
        key = source.casefold()
        if key in sources:
            raise invalid(f'"{source}" is mapped more than once.')
        sources.add(key)
        target = item["target_column"]
        if target is None:
            if key in targets:
                raise invalid(f'"{source}" is a listed column, so it can\'t be left out.')
            ignored.append(source)
            continue
        target_key = _display_header(target).casefold() if isinstance(target, str) else ""
        if target_key not in targets:
            raise invalid(f'"{source}" is mapped to a column that isn\'t listed.')
        if key == target_key:
            continue
        if key in targets:
            raise invalid(f'"{source}" is a listed column, so it can\'t also fill "{targets[target_key]}".')
        aliases.setdefault(targets[target_key], []).append(source)
        if item["confidence"] == "low":
            low_confidence.append({"source_column": source, "target_column": targets[target_key]})
    for target, names in aliases.items():
        if len(names) > MAX_ALIASES_PER_TARGET:
            raise invalid(f'At most {MAX_ALIASES_PER_TARGET} headers can fill "{target}".')
    return {
        "columns": columns,
        "column_aliases": aliases,
        "ignored": ignored,
        "low_confidence": low_confidence,
        "notes": notes.strip(),
    }


def iter_csv_rows(content, file_name="A selected file"):
    """Decode CSV bytes; return ``(encoding, delimiter, rows)`` where rows yields lists of text."""
    source = TabularMergeSource(file_name, file_name, lambda: content)
    text, encoding = _decode_csv(content, source)
    delimiter = _detect_delimiter(text)
    reader = csv.reader(
        io.StringIO(text, newline=""), delimiter=delimiter, quotechar='"', doublequote=True, strict=False,
    )

    def rows():
        try:
            for values in reader:
                yield values
        except csv.Error as exc:
            raise TabularMergeError(
                "unreadable_csv", f"{_safe_name(source)} couldn't be read as CSV near line {reader.line_num}.",
            ) from exc

    return encoding, delimiter, rows()


def normalize_header_name(value):
    """The comparison key for a header: NFC, collapsed whitespace, casefolded."""
    return _display_header(value).casefold()


def display_header_name(value):
    """The name a header is read under: NFC with whitespace collapsed, case kept."""
    return _display_header(value)


def squash_header_name(value):
    """A looser key that also ignores spaces, punctuation and underscores, for near matches."""
    return _NOT_WORD.sub("", normalize_header_name(value))


def _display_header(value):
    text = unicodedata.normalize("NFC", str(value if value is not None else ""))
    return " ".join(text.split())


# ---------------------------------------------------------------------------
# Spooled rows and the merge result
# ---------------------------------------------------------------------------


class _RowSpool:
    """Validated rows as compact JSON lines; small merges stay in memory."""

    def __init__(self):
        # The container's dedicated scratch directory, or the platform default; never the
        # working directory, which the container's non-root user can't write.
        self._file = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MEMORY_BYTES, mode="w+b", dir=scratch_file_dir())
        self._offsets = array("q")
        self._end = 0
        self.count = 0
        self.closed = False

    def append(self, values):
        data = json.dumps(values, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        self._file.seek(self._end)
        self._file.write(data)
        self._offsets.append(self._end)
        self._end += len(data)
        self.count += 1

    def _read(self, index):
        self._file.seek(self._offsets[index])
        line = self._file.readline()
        if not line:
            raise TabularMergeError("count_mismatch", "The merged rows could not be read back completely.")
        return json.loads(line)

    def iter_indexed(self, order=None):
        """``(index, values)`` in spool order, or in ``order`` when given."""
        if self.closed:
            raise TabularMergeError("result_closed", "The merged rows are no longer available.")
        self._file.flush()
        indices = range(self.count) if order is None else order
        for index in indices:
            if self.closed:
                raise TabularMergeError("result_closed", "The merged rows are no longer available.")
            yield index, self._read(index)

    def close(self):
        if not self.closed:
            self.closed = True
            self._file.close()


class TabularMergeResult:
    """The merged table: ordered columns, an exact row count, rows and a report.

    Rows can be iterated more than once until ``close()``; each pass verifies the
    count. Use it as a context manager so the spooled rows are always released.
    """

    def __init__(self, columns, report, spool, *, nullable=(), row_count=None, order=None, keep=None):
        self._columns = tuple(columns)
        self._nullable = frozenset(nullable)
        self._report = report
        self._spool = spool
        self._row_count = spool.count if row_count is None else row_count
        self._order = order
        self._keep = keep

    @property
    def columns(self):
        return self._columns

    @property
    def nullable_columns(self):
        """Columns that hold null for rows from files that don't have them."""
        return self._nullable

    @property
    def row_count(self):
        return self._row_count

    @property
    def report(self):
        return json.loads(json.dumps(self._report))

    def iter_rows(self):
        width = len(self._columns)
        yielded = 0
        for index, values in self._spool.iter_indexed(self._order):
            if len(values) < width:
                values.extend([None] * (width - len(values)))
            if self._keep is not None and not self._keep(index, values):
                continue
            yielded += 1
            yield values
        if yielded != self._row_count:
            raise TabularMergeError("count_mismatch", "The merged rows could not be read back completely.")

    def iter_records(self):
        columns = self._columns
        for values in self.iter_rows():
            yield dict(zip(columns, values))

    def close(self):
        self._spool.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


@contextmanager
def read_tabular_source_records(
    source, *, sheet=None, header_row=None, cell_range=None, table_id=None, limits=None, cancel_requested=None,
):
    """Read a complete selected table, preserving its original record numbers.

    Unlike a merge's first-sheet default, calculation requires an explicit sheet
    for a workbook with multiple visible worksheets.
    """
    limits = limits or TabularMergeLimits()
    options = TabularMergeOptions(sheet=sheet, header_row=header_row, include_source_column=False)
    _validate_sources([source], limits, minimum=1)
    if cell_range is not None and table_id is not None:
        raise TabularMergeError("invalid_options", "Select one named table or one explicit range, not both.")
    if source.resolved_extension() == ".csv" and sheet is not None:
        raise TabularMergeError("invalid_options", "CSV data does not have named worksheets.")
    if (cell_range is not None or table_id is not None) and source.resolved_extension() not in (".xlsx", ".xlsm"):
        raise TabularMergeError("invalid_options", "Named tables and cell ranges require an XLSX or XLSM source.")
    if cell_range is not None and header_row is None:
        raise TabularMergeError("invalid_options", "An explicit range requires its actual worksheet header row.")
    content = _load_source_bytes(source, limits)
    reader = _open_reader(source, content, limits, require_formula_cache=True)
    table = None
    try:
        visible = [name for name, state in reader.sheet_states() if state == "visible"]
        if sheet is None and len(visible) > 1:
            raise TabularMergeError("sheet_required", "Select the worksheet to calculate over.")
        selected = reader.plan(options, limits)[0][0]
        if table_id is not None:
            cell_range = _named_workbook_table_range(content, selected, table_id, limits)
        if cell_range is not None:
            from openpyxl.utils.cell import range_boundaries

            try:
                first_column, first_row, last_column, last_row = range_boundaries(cell_range)
            except (TypeError, ValueError) as exc:
                raise TabularMergeError("invalid_options", "The selected cell range is invalid.") from exc
            if (
                any(type(value) is not int or value < 1
                    for value in (first_column, first_row, last_column, last_row))
                or first_column > last_column or first_row > last_row
                or last_column > 16384 or last_row > 1048576
                or last_column - first_column + 1 > limits.max_columns
                or last_row - first_row > limits.max_total_rows
                or (header_row is not None and not first_row <= header_row <= last_row)
            ):
                raise TabularMergeError("invalid_options", "The selected cell range exceeds its bounds.")
            table = reader.open_table(selected, header_row or first_row, cell_range=cell_range)
        else:
            table = reader.open_table(selected, header_row)
        entry = _new_source_entry(source, reader, selected)
        columns = tuple(name for name, _key in _header_names(table.header, source, limits, entry))

        def records():
            count = 0
            for number, values in table.rows():
                _check_cancel(cancel_requested)
                cells = list(values)
                if len(cells) > len(columns):
                    if any(_cell_has_content(value) for value in cells[len(columns):]):
                        raise TabularMergeError("row_has_extra_values", "A source row has more values than headers.")
                    cells = cells[:len(columns)]
                if not any(_cell_has_content(value) for value in cells):
                    continue
                cells.extend([""] * (len(columns) - len(cells)))
                if any(len(value) > limits.max_cell_chars for value in cells):
                    raise TabularMergeError("cell_too_large", "A source cell exceeds the calculation limit.")
                count += 1
                if count > limits.max_total_rows:
                    raise TabularMergeError("row_limit_exceeded", "The source exceeds the calculation row limit.")
                yield number, dict(zip(columns, cells))

        yield columns, records(), selected
    finally:
        if table is not None:
            table.close()
        reader.close()


TABULAR_COLUMN_TEXT_VALUES_MAX = 50
TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH = 120
TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES = 24 * 1024
# The most bytes one prepared table, and the whole preparation, may take.
TABULAR_CALCULATION_CONTEXT_MAX_BYTES = 96 * 1024
# Why a column's distinct text values are not listed: it has more than are listed, the table's
# budget for listed text is spent, or the preparation's size limit is reached (from 1.0.88).
TABULAR_TEXT_VALUES_NOT_LISTED = ("more_distinct_values_than_listed", "table_limit", "preparation_limit")
_MORE_THAN_LISTED, _TABLE_LIMIT, _PREPARATION_LIMIT = TABULAR_TEXT_VALUES_NOT_LISTED
_NUMERIC_VALUE_KINDS = ("number", "numeric_text", "comma_decimal_text")


def _column_values(
    value_kinds, two_readings, text_values, long_text, point_only=None, date_ranges=None, date_formats=None,
    *, long_text_values=None, long_text_cut=None,
):
    """What each column's cells hold, and the distinct text values a column holds.

    Counts for every column. For a column that holds text, the distinct text values and how
    often each occurs, so a calculation can name them. Until 1.0.88 only text among a column's
    numbers was listed: a column of text alone was counted, never listed, and in run 18 a
    calculation author stated that a rule was missing when the rule was the values of such a
    column (TRE-14). The text among numbers keeps its place: those columns are listed first,
    then the text columns, in column order, from what the table's budget has left.

    That list is bounded three ways and each bound is reported instead of applied silently: at
    most TABULAR_COLUMN_TEXT_VALUES_MAX distinct values per column, values no longer than
    TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH characters, and TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES
    for one table. ``withdraw_text_column_listings`` reports the fourth, the preparation's size.

    Text longer than TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH is listed too from 1.0.176, under
    ``long_text_values``, after every list of shorter values and from the table budget they
    left, a column whole or not at all. Until then it was only counted
    (``text_longer_than_listed``), and in run 22 a calculation author was given a rule written
    in one long cell of each of nine files only as "1 value too long to list", said so, and
    declared every classification the question asked for a rule the sources do not define
    (TRE-10 t2). A column whose long values are not listed says why in
    ``long_text_values_not_listed`` with the same closed reasons, and keeps its count. A
    context column lists none: its cells are given whole in ``context_columns``.
    """
    long_text_values = long_text_values or {}
    long_text_cut = long_text_cut or {}
    described, pending, pending_long = [], [], []
    for column, kinds in value_kinds.items():
        entry = {"column": column, **{kind: count for kind, count in kinds.items() if count}}
        # How every program reads this column, decided from all of its cells: the same
        # function the calculation applies when it loads the table.
        reading = tabular_column_reading(kinds, (point_only or {}).get(column, 0))
        entry["reads_as"] = reading["reads_as"]
        if "decimal_mark" in reading:
            entry["decimal_mark"] = reading["decimal_mark"]
        formats = (date_formats or {}).get(column)
        if formats and reading["reads_as"] != "date":
            # The formats of a closed list that read every filled cell of a column that does
            # not read as ISO 8601 dates (from 1.0.11), as the decimal mark is reported. The
            # program declares one in its dataset's date_formats; nothing here chooses.
            entry["date_formats"] = formats
        if (date_ranges or {}).get(column):
            # The earliest and latest date the column's date cells write (from 0.261.546). A
            # question that says "yesterday" or "tonight" is read against today's date,
            # and nothing showed its author that the table's dates lay elsewhere.
            entry["earliest_date"], entry["latest_date"] = (
                found.isoformat() for found in date_ranges[column]
            )
        if two_readings[column]:
            # Cells that write one number with a decimal point and another with a decimal comma.
            entry["two_readings"] = two_readings[column]
        numeric = sum(kinds[kind] for kind in _NUMERIC_VALUE_KINDS)
        if kinds["text"]:
            listed = text_values[column]
            if long_text[column]:
                entry["text_longer_than_listed"] = long_text[column]
                long_listed = long_text_values.get(column)
                if column in long_text_cut:
                    entry["long_text_values_not_listed"] = long_text_cut[column]
                elif long_listed:
                    pending_long.append((entry, long_listed))
            if listed is None:
                entry["text_values_not_listed"] = _MORE_THAN_LISTED
            elif listed:
                # Text among numbers first, then text columns; each in column order.
                pending.append((0 if numeric else 1, len(described), entry, listed))
        described.append(entry)
    remaining = TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES
    for _first, _position, entry, listed in sorted(pending, key=lambda item: item[:2]):
        values = [
            {"value": value, "count": count}
            for value, count in sorted(listed.items(), key=lambda item: (-item[1], item[0]))
        ]
        size = len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
        if size > remaining:
            entry["text_values_not_listed"] = _TABLE_LIMIT
        else:
            remaining -= size
            entry["text_values"] = values
    # Long values from what the shorter lists left, in column order (from 1.0.176). A column
    # whose long values are listed no longer counts them apart: the list holds them.
    for entry, listed in pending_long:
        values = [
            {"value": value, "count": count}
            for value, count in sorted(listed.items(), key=lambda item: (-item[1], item[0]))
        ]
        size = len(json.dumps(values, ensure_ascii=False).encode("utf-8"))
        if size > remaining:
            entry["long_text_values_not_listed"] = _TABLE_LIMIT
        else:
            remaining -= size
            del entry["text_longer_than_listed"]
            entry["long_text_values"] = values
    return described


def prepared_table_parts(dataset, measure):
    """What one prepared table's size is made of, in bytes, and its rows (from 1.0.202).

    The parts the preparation request controls: the whole cells of its context columns, the
    description of every column (with its listed text values), and its key profiles. ``measure`` counts a JSON value.
    """
    return {
        "rows": dataset.get("physical_row_count"),
        "context_column_bytes": measure(dataset.get("context_columns") or []),
        "column_values_bytes": measure(dataset.get("column_values") or []),
        "key_profile_bytes": measure(dataset.get("key_profiles") or []),
    }


def withdraw_text_column_listings(datasets, total, limit, measure):
    """Withdraw the text values listed for text columns, last first, while ``total`` exceeds ``limit``.

    ``datasets`` are prepared tables, changed in place. ``total`` is the byte size of what holds
    them, as ``measure`` counts a JSON value; one entry's change in size is the whole's, so
    each withdrawal moves ``total`` by exactly that. Returns the new total.

    The text values of a column of text alone are listed from 1.0.88. A preparation that fit
    its size limit before they were listed still fits: only those lists give way, and each one
    says why (``preparation_limit``). A list is withdrawn only when that makes its entry smaller.

    Lists of long text values (from 1.0.176) give way first, in any column, last first: a
    preparation that fit its limit before they were listed keeps everything it had.
    """
    long_listed = [
        entry for dataset in datasets for entry in (dataset.get("column_values") or ())
        if isinstance(entry, dict) and "long_text_values" in entry
    ]
    for entry in reversed(long_listed):
        if total <= limit:
            break
        withdrawn = {key: value for key, value in entry.items() if key != "long_text_values"}
        withdrawn["text_longer_than_listed"] = sum(
            item.get("count", 0) for item in entry["long_text_values"] if isinstance(item, dict)
        )
        withdrawn["long_text_values_not_listed"] = _PREPARATION_LIMIT
        before, after = measure(entry), measure(withdrawn)
        if after < before:
            entry.clear()
            entry.update(withdrawn)
            total += after - before
    listed = [
        entry for dataset in datasets for entry in (dataset.get("column_values") or ())
        if isinstance(entry, dict) and "text_values" in entry
        and not any(entry.get(kind) for kind in _NUMERIC_VALUE_KINDS)
    ]
    for entry in reversed(listed):
        if total <= limit:
            break
        withdrawn = {key: value for key, value in entry.items() if key != "text_values"}
        withdrawn["text_values_not_listed"] = _PREPARATION_LIMIT
        before, after = measure(entry), measure(withdrawn)
        if after < before:
            entry.clear()
            entry.update(withdrawn)
            total += after - before
    return total


def prepare_tabular_source_context(
    source, request, *, limits=None, cancel_requested=None,
):
    """Extract exact, bounded context from one completely read authorized table."""
    limits = limits or TabularMergeLimits()
    if not isinstance(request, dict):
        raise TabularMergeError("invalid_options", "The calculation context request is invalid.")
    context_columns = request.get("context_columns") or []
    key_profiles = request.get("key_profiles") or []
    if (
        type(context_columns) is not list
        or len(context_columns) > len(set(context_columns)) or len(context_columns) > 256
        or any(type(column) is not str or not column for column in context_columns)
        or type(key_profiles) is not list or len(key_profiles) > 8
    ):
        raise TabularMergeError("invalid_options", "The calculation context request is invalid.")
    content = _load_source_bytes(source, limits)
    fingerprint_source = TabularMergeSource(
        source.source_id, source.file_name, lambda: content, extension=source.extension,
    )
    with read_tabular_source_records(
        fingerprint_source, sheet=request.get("sheet"), header_row=request.get("header_row"),
        cell_range=request.get("cell_range"), table_id=request.get("table_id"),
        limits=limits, cancel_requested=cancel_requested,
    ) as (columns, rows, sheet):
        requested = set(context_columns)
        for profile in key_profiles:
            if (
                type(profile) is not dict or set(profile) != {"name", "columns"}
                or not isinstance(profile.get("name"), str) or not profile["name"]
                or type(profile.get("columns")) is not list or not 1 <= len(profile["columns"]) <= 8
                or len(profile["columns"]) != len(set(profile["columns"]))
                or any(type(column) is not str for column in profile["columns"])
            ):
                raise TabularMergeError(
                    "invalid_options", "The calculation context profile request is invalid.",
                )
            requested.update(profile["columns"])
        if not requested.issubset(set(columns)):
            # Which columns were asked for and are not in the table, and the table's own header,
            # so the request's author can write it again (from 1.0.189). Run 23 (NASA-09 t2)
            # asked for "quality_status" of a table whose column is "quality" four times.
            raise TabularMergeError(
                "column_not_found", "A requested calculation context column is unavailable.",
                details={
                    "names_not_found": [
                        column for column in list(context_columns) + [
                            name for profile in key_profiles for name in profile["columns"]
                        ] if column not in set(columns)
                    ],
                    "names_that_exist": list(columns),
                },
            )
        values = {column: {} for column in context_columns}
        # Counts only, for every column: their size does not grow with the number of rows.
        value_kinds = {column: dict.fromkeys(TABULAR_VALUE_KINDS, 0) for column in columns}
        two_readings = dict.fromkeys(columns, 0)
        point_only = dict.fromkeys(columns, 0)
        date_ranges = dict.fromkeys(columns)
        # The date formats that still read every filled cell of each column; None once none does.
        date_candidates = {column: DateFormatCandidates() for column in columns}
        # The distinct text a column holds, kept only while it is a short list: None once a
        # column has more distinct text values than can be listed.
        text_values = {column: {} for column in columns}
        long_text = dict.fromkeys(columns, 0)
        # The distinct text longer than TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH (from 1.0.176), kept
        # within the same count and the table's byte budget while reading: None once a column
        # passes either, with the reason in ``long_text_cut``. A context column's cells are
        # given whole in ``context_columns``, so none is kept for it.
        context_set = set(context_columns)
        long_text_values = {column: (None if column in context_set else {}) for column in columns}
        long_text_bytes = dict.fromkeys(columns, 0)
        long_text_cut = {}
        profile_names = [profile["name"] for profile in key_profiles]
        if len(profile_names) != len(set(profile_names)):
            raise TabularMergeError(
                "invalid_options", "Key-profile names must be unique within one calculation context request.",
            )
        profile_state = {
            name: {
                "rows": 0, "null_count": 0, "counts": {}, "primitive_types": [
                    set() for _ in key_profiles[index]["columns"]
                ],
            }
            for index, name in enumerate(profile_names)
        }
        row_count = 0
        retained_bytes = 0
        for row_number, row in rows:
            _check_cancel(cancel_requested)
            row_count += 1
            for column, kinds in value_kinds.items():
                cell = row[column]
                kind = tabular_value_kind(cell)
                kinds[kind] += 1
                candidates = date_candidates[column]
                if candidates is not None:
                    candidates.add(cell)
                    if candidates.exhausted:
                        date_candidates[column] = None
                if kind in ("numeric_text", "comma_decimal_text"):
                    point, comma = tabular_number_readings(cell)
                    two_readings[column] += int(point is not None and comma is not None and point != comma)
                    point_only[column] += int(point is not None and comma is None)
                elif kind == "text":
                    text = cell.strip()
                    listed = text_values[column]
                    if len(text) > TABULAR_COLUMN_TEXT_VALUE_MAX_LENGTH:
                        long_text[column] += 1
                        kept = long_text_values[column]
                        if kept is not None:
                            if text not in kept:
                                long_text_bytes[column] += len(json.dumps(
                                    {"value": text, "count": 1}, ensure_ascii=False,
                                ).encode("utf-8")) + 2
                            kept[text] = kept.get(text, 0) + 1
                            if len(kept) > TABULAR_COLUMN_TEXT_VALUES_MAX:
                                long_text_values[column] = None
                                long_text_cut[column] = _MORE_THAN_LISTED
                            elif long_text_bytes[column] > TABULAR_COLUMN_TEXT_VALUES_MAX_BYTES:
                                long_text_values[column] = None
                                long_text_cut[column] = _TABLE_LIMIT
                    elif listed is not None:
                        listed[text] = listed.get(text, 0) + 1
                        if len(listed) > TABULAR_COLUMN_TEXT_VALUES_MAX:
                            text_values[column] = None
                elif kind == "date_text":
                    found = tabular_cell_date(cell)
                    if found is not None:
                        low, high = date_ranges[column] or (found, found)
                        date_ranges[column] = (min(low, found), max(high, found))
            for column in context_columns:
                cell = row[column]
                key = json.dumps(cell, ensure_ascii=False, sort_keys=True, allow_nan=False)
                is_new = key not in values[column]
                entry = values[column].setdefault(key, {"value": deepcopy(cell), "rows": []})
                entry["rows"].append(row_number)
                retained_bytes += (
                    len(json.dumps(
                        {"value": entry["value"], "rows": [row_number]},
                        ensure_ascii=False, allow_nan=False,
                    ).encode("utf-8")) + 16
                    if is_new else len(str(row_number).encode()) + 1
                )
            for profile in key_profiles:
                observation = [
                    row[column] for column in profile["columns"]
                ]
                encoded = json.dumps(
                    observation, ensure_ascii=False, allow_nan=False,
                ).encode("utf-8")
                state = profile_state[profile["name"]]
                state["rows"] += 1
                state["null_count"] += int(any(
                    value is None for value in observation
                ))
                digest = hashlib.sha256(encoded).hexdigest()
                is_new = digest not in state["counts"]
                state["counts"][digest] = state["counts"].get(digest, 0) + 1
                for index, value in enumerate(observation):
                    state["primitive_types"][index].add(
                        "null" if value is None
                        else "blank" if value == ""
                        else "boolean" if type(value) is bool
                        else "number" if type(value) in (int, float)
                        else "string"
                    )
                if is_new:
                    retained_bytes += len(str(state["counts"][digest]).encode()) + 1
                working_bytes = sum(
                    len(digest_value) + 16
                    for profile_value in profile_state.values()
                    for digest_value in profile_value["counts"]
                )
                if working_bytes > limits.max_source_bytes:
                    raise TabularMergeError(
                        "calculation_context_work_limit",
                        "The complete profile statistics exceed the tabular working limit.",
                    )
            if retained_bytes > TABULAR_CALCULATION_CONTEXT_MAX_BYTES:
                raise TabularMergeError(
                    "calculation_context_too_large",
                    "The complete calculation context exceeds its retained-value limit.",
                    # The bound, its limit and the measure, so the request's author can ask for
                    # fewer context columns (from 1.0.202). Counts and closed names only.
                    details={
                        "bound": "table_context_values_bytes",
                        "limit": TABULAR_CALCULATION_CONTEXT_MAX_BYTES, "measure": retained_bytes,
                        "rows_read": row_count, "context_columns": len(context_columns),
                    },
                )
        profiles = []
        for profile in key_profiles:
            state = profile_state[profile["name"]]
            profiles.append({
                "name": profile["name"], "columns": deepcopy(profile["columns"]),
                "null_count": state["null_count"], "distinct_count": len(state["counts"]),
                "multiplicity_counts": sorted(state["counts"].values()),
                "primitive_types": [
                    sorted(observed) for observed in state["primitive_types"]
                ],
                "row_count": state["rows"],
            })
        result = {
            "alias": request["alias"], "document_id": request["document_id"],
            "content_sha256": hashlib.sha256(content).hexdigest(),
            "sheet": sheet, "selection": {
                key: request[key]
                for key in ("header_row", "cell_range", "table_id") if key in request
            },
            "headers": list(columns), "physical_row_count": row_count,
            "context_columns": [
                {
                    "column": column,
                    "distinct_values": list(values[column].values()),
                }
                for column in context_columns
            ],
            "key_profiles": profiles,
            # What each column's cells hold, as the calculation reads them. numeric_text is
            # text that writes a number; text is a cell no numeric operation can read.
            "column_values": _column_values(
                value_kinds, two_readings, text_values, long_text, point_only, date_ranges, {
                    column: candidates.formats()
                    for column, candidates in date_candidates.items() if candidates is not None
                }, long_text_values=long_text_values, long_text_cut=long_text_cut,
            ),
        }
        def encoded_size(value):
            return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))

        withdraw_text_column_listings(
            [result], encoded_size(result), TABULAR_CALCULATION_CONTEXT_MAX_BYTES, encoded_size,
        )
        if encoded_size(result) > TABULAR_CALCULATION_CONTEXT_MAX_BYTES:
            raise TabularMergeError(
                "calculation_context_too_large",
                "The complete calculation context exceeds its retained-value limit.",
                details={
                    "bound": "table_preparation_bytes",
                    "limit": TABULAR_CALCULATION_CONTEXT_MAX_BYTES, "measure": encoded_size(result),
                    **prepared_table_parts(result, encoded_size),
                },
            )
        return result


def _named_workbook_table_range(content, sheet, table_id, limits):
    """Resolve saved table definitions without loading or executing a workbook."""
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    relationships = "http://schemas.openxmlformats.org/package/2006/relationships"
    document_relationships = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

    def target(base, value):
        if not isinstance(value, str) or any(marker in value for marker in (":", "\\", "?", "#")):
            raise TabularMergeError("invalid_options", "The workbook table relationship is invalid.")
        name = posixpath.normpath(value.lstrip("/") if value.startswith("/") else posixpath.join(base, value))
        if not name.startswith("xl/") or "/../" in name:
            raise TabularMergeError("invalid_options", "The workbook table relationship is invalid.")
        return name

    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        def part(name):
            entry = archive.getinfo(name)
            if entry.file_size > min(limits.max_source_bytes, 8 * 1024 * 1024):
                raise TabularMergeError("workbook_too_large", "A table definition exceeds the inspection limit.")
            return ElementTree.fromstring(archive.read(entry))

        try:
            workbook = part("xl/workbook.xml")
            references = part("xl/_rels/workbook.xml.rels")
            selected = [
                node for node in workbook.findall(f".//{{{main}}}sheet") if node.get("name") == sheet
            ]
            if len(selected) != 1:
                raise TabularMergeError(
                    "sheet_not_found", "The selected worksheet is unavailable.",
                    details={
                        "names_not_found": [sheet] if isinstance(sheet, str) else [],
                        "names_that_exist": [
                            node.get("name") for node in workbook.findall(f".//{{{main}}}sheet")
                            if isinstance(node.get("name"), str)
                        ],
                    },
                )
            identifier = selected[0].get(f"{{{document_relationships}}}id")
            reference = [
                node for node in references.findall(f"{{{relationships}}}Relationship")
                if node.get("Id") == identifier and node.get("TargetMode") != "External"
                and node.get("Type") == f"{document_relationships}/worksheet"
            ]
            if len(reference) != 1:
                raise TabularMergeError("invalid_options", "The selected worksheet relationship is invalid.")
            worksheet_path = target("xl", reference[0].get("Target"))
            ids = set()
            with archive.open(worksheet_path) as stream:
                for _event, node in ElementTree.iterparse(stream):
                    if node.tag == f"{{{main}}}tablePart":
                        ids.add(node.get(f"{{{document_relationships}}}id"))
                    node.clear()
            relative = posixpath.join(
                posixpath.dirname(worksheet_path), "_rels", posixpath.basename(worksheet_path) + ".rels",
            )
            table_refs = part(relative)
            matches = []
            for node in table_refs.findall(f"{{{relationships}}}Relationship"):
                if (
                    node.get("Id") not in ids or node.get("TargetMode") == "External"
                    or node.get("Type") != f"{document_relationships}/table"
                ):
                    continue
                table = part(target(posixpath.dirname(worksheet_path), node.get("Target")))
                if table.tag != f"{{{main}}}table":
                    raise TabularMergeError("unreadable_workbook", "The saved table definition is invalid.")
                if table_id not in (table.get("name"), table.get("displayName")):
                    continue
                if table.get("headerRowCount", "1") != "1":
                    raise TabularMergeError("invalid_options", "The selected table has no supported header row.")
                reference = table.get("ref")
                totals = table.get("totalsRowCount", "0")
                if totals not in ("0", "1"):
                    raise TabularMergeError("invalid_options", "The saved table totals row is invalid.")
                if totals == "1" and isinstance(reference, str):
                    from openpyxl.utils.cell import get_column_letter, range_boundaries

                    first_column, first_row, last_column, last_row = range_boundaries(reference)
                    if last_row <= first_row:
                        raise TabularMergeError("invalid_options", "The saved table range is invalid.")
                    reference = f"{get_column_letter(first_column)}{first_row}:{get_column_letter(last_column)}{last_row - 1}"
                matches.append(reference)
            if len(matches) != 1 or not isinstance(matches[0], str):
                raise TabularMergeError("table_not_found", "The selected named table is unavailable.")
            return matches[0]
        except (KeyError, ElementTree.ParseError, zipfile.BadZipFile) as exc:
            raise TabularMergeError("unreadable_workbook", "The saved table definition could not be read.") from exc


def merge_tabular_sources(
    sources: Sequence[TabularMergeSource],
    *,
    options: Optional[TabularMergeOptions] = None,
    limits: Optional[TabularMergeLimits] = None,
    cancel_requested: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[dict], None]] = None,
    min_sources: int = 2,
) -> TabularMergeResult:
    """Append the rows of the sources, in the given order, into one table.

    The first file (or sheet) defines the column order for ``by_name`` and ``exact_order``;
    ``union`` adds each new column the first time a file has it; ``mapped`` uses exactly
    the requested columns. Under ``on_incompatible="fail"`` a mismatch reads every remaining
    header so the report lists all mismatches, then nothing is merged. ``min_sources`` is 1
    only for a scheduled merge of whatever files arrived, which may be a single file.
    """
    if min_sources not in (1, 2):
        raise ValueError("min_sources must be 1 or 2.")
    options = options or TabularMergeOptions()
    limits = limits or TabularMergeLimits()
    sources = list(sources or ())
    _validate_sources(sources, limits, minimum=min_sources)
    merger = _Merger(options, limits, len(sources), cancel_requested)
    try:
        for index, source in enumerate(sources):
            _check_cancel(cancel_requested)
            rows = merger.add_source(source)
            if on_progress is not None:
                on_progress({
                    "index": index + 1, "total": len(sources), "file_name": source.file_name, "rows": rows,
                })
        return merger.finish()
    except BaseException:
        merger.discard()
        raise


class _Merger:
    """The single-pass state of one merge."""

    def __init__(self, options, limits, source_count, cancel_requested):
        self.options = options
        self.limits = limits
        self.cancel_requested = cancel_requested
        self.report = _new_report(options, source_count)
        self.alias_index = _alias_index(options)
        self.provenance = None
        self.data_display = []
        self.data_keys = []
        self.data_index = {}
        self.seen_counts = []
        self.reference = None
        self.mismatch = False
        self.merged_tables = 0
        self.excluded_tables = 0
        self.rows_read = 0
        self.blank_rows = 0
        self.duplicates_removed = 0
        self.sheet_null = False
        self.dedupe_keys = [normalize_header_name(name) for name in options.dedupe_columns]
        self.sort_keys = [normalize_header_name(item.column) for item in options.sort_by]
        self.seen_digests = set()
        self.last_digest = {}
        self.row_starts = []
        self.row_entries = []
        self.sort_values = []
        if options.schema_policy == SCHEMA_POLICY_MAPPED:
            for name in options.columns:
                self._add_data_column(name, normalize_header_name(name))
            self._init_provenance(set(self.data_keys))
            self._require_named_columns(self.dedupe_keys, "dedupe_column_not_found", "remove duplicates")
            self._require_named_columns(self.sort_keys, "sort_column_not_found", "sort")
        # Created last, so a refused configuration leaves nothing to release.
        self.spool = _RowSpool()

    def discard(self):
        self.spool.close()

    def add_source(self, source):
        content = _load_source_bytes(source, self.limits)
        reader = _open_reader(source, content, self.limits)
        rows = 0
        try:
            try:
                plan = reader.plan(self.options, self.limits)
            except TabularMergeError as exc:
                if exc.code != "sheet_not_found" or self.options.on_incompatible != ON_INCOMPATIBLE_EXCLUDE:
                    raise
                entry = _new_source_entry(source, reader, self.options.sheet)
                self.report["sources"].append(entry)
                self._incompatible(entry, "sheet_not_found")
                return 0
            for sheet, skip_reason in plan:
                _check_cancel(self.cancel_requested)
                entry = _new_source_entry(source, reader, sheet)
                self.report["sources"].append(entry)
                if skip_reason is not None:
                    entry["status"] = SOURCE_STATUS_SKIPPED
                    entry["reason"] = skip_reason
                    continue
                try:
                    table = reader.open_table(sheet, self.options.header_row)
                except TabularMergeError as exc:
                    if exc.code != "empty_source" or isinstance(exc, TabularMergeCancelled):
                        raise
                    if self.options.sheets == SHEETS_ALL:
                        entry["status"] = SOURCE_STATUS_SKIPPED
                        entry["reason"] = "no_header_row"
                        continue
                    if self.options.on_incompatible != ON_INCOMPATIBLE_EXCLUDE:
                        raise
                    self._incompatible(entry, "no_header_row")
                    continue
                try:
                    entry["header_row"] = table.header_row
                    self._add_table(source, table, entry)
                finally:
                    table.close()
                rows += entry["rows"]
        finally:
            reader.close()
        return rows

    # -- columns -----------------------------------------------------------

    def _add_data_column(self, display, key):
        self.data_index[key] = len(self.data_keys)
        self.data_keys.append(key)
        self.data_display.append(display)
        self.seen_counts.append(0)

    def _init_provenance(self, taken_keys):
        names = []
        if self.options.include_source_column:
            taken = set(taken_keys)
            names.append(self._claim_provenance_name(
                _display_header(self.options.source_column_name), taken, "source_column_renamed",
                "file name column",
            ))
            if self.options.sheets == SHEETS_ALL:
                taken.add(names[0].casefold())
                names.append(self._claim_provenance_name(
                    DEFAULT_SHEET_COLUMN_NAME, taken, "sheet_column_renamed", "sheet name column",
                ))
        self.provenance = names
        self.report["source_column"] = names[0] if names else None
        self.report["sheet_column"] = names[1] if len(names) > 1 else None
        self._check_width()

    def _claim_provenance_name(self, base, taken, code, label):
        candidate = base
        suffix = 2
        while candidate.casefold() in taken:
            candidate = _suffixed_name(base, suffix)
            suffix += 1
        if candidate != base:
            self.report["warnings"].append({
                "code": code,
                "message": f'The files already have a "{base}" column, so the {label} is "{candidate}".',
            })
        return candidate

    def _unique_data_name(self, display):
        taken = {name.casefold() for name in (self.provenance or []) + self.data_display}
        if display.casefold() not in taken:
            return display
        suffix = 2
        candidate = _suffixed_name(display, suffix)
        while candidate.casefold() in taken:
            suffix += 1
            candidate = _suffixed_name(display, suffix)
        self.report["warnings"].append({
            "code": "column_renamed",
            "message": f'A column named "{display}" is shown as "{candidate}" because that name is already used.',
        })
        return candidate

    def _check_width(self):
        width = len(self.provenance or ()) + len(self.data_keys)
        if width > self.limits.max_columns:
            raise TabularMergeError(
                "too_many_columns",
                f"The merged table would have {width} columns; at most {self.limits.max_columns} are supported.",
            )

    def _require_named_columns(self, keys, code, purpose):
        missing = [key for key in keys if key not in self.data_index]
        if missing:
            raise TabularMergeError(
                code, f"The column(s) to {purpose} by aren't in the merged table: {', '.join(_quoted(missing))}.",
                details={"names_not_found": list(missing), "names_that_exist": list(self.data_index)},
            )

    # -- tables ------------------------------------------------------------

    def _add_table(self, source, table, entry):
        header = _header_names(table.header, source, self.limits, entry)
        header = _apply_aliases(header, self.alias_index, source, entry)
        policy = self.options.schema_policy
        if policy in (SCHEMA_POLICY_BY_NAME, SCHEMA_POLICY_EXACT_ORDER):
            if self.reference is None:
                self.reference = header
                for display, key in header:
                    self._add_data_column(display, key)
                self._init_provenance(set(self.data_keys))
                self._require_named_columns(self.dedupe_keys, "dedupe_column_not_found", "remove duplicates")
                self._require_named_columns(self.sort_keys, "sort_column_not_found", "sort")
                mapping = list(range(len(header)))
            else:
                mapping = _match_header(self.reference, header, policy, entry)
                if mapping is None:
                    self._incompatible(entry, "columns_differ")
                    return
        elif policy == SCHEMA_POLICY_UNION:
            mapping = self._union_mapping(header, entry)
        else:
            mapping = self._mapped_mapping(header, entry)
            if mapping is None:
                self._incompatible(entry, "no_matching_columns")
                return

        if self.mismatch:
            entry["status"] = SOURCE_STATUS_NOT_PROCESSED
            return
        self._append_rows(source, table, entry, mapping, len(header))
        entry["status"] = SOURCE_STATUS_MERGED
        self.merged_tables += 1
        for position, column in enumerate(mapping):
            if column is not None:
                self.seen_counts[position] += 1

    def _union_mapping(self, header, entry):
        first = self.provenance is None
        if first:
            self._init_provenance({key for _, key in header})
        added = []
        for display, key in header:
            if key not in self.data_index:
                name = self._unique_data_name(display)
                self._add_data_column(name, key)
                self._check_width()
                added.append(name)
        positions = {key: index for index, (_, key) in enumerate(header)}
        mapping = [positions.get(key) for key in self.data_keys]
        if not first:
            entry["missing_columns"] = [
                name for name, column in zip(self.data_display, mapping) if column is None
            ]
            entry["extra_columns"] = added
        return mapping

    def _mapped_mapping(self, header, entry):
        positions = {key: index for index, (_, key) in enumerate(header)}
        mapping = [positions.get(key) for key in self.data_keys]
        entry["missing_columns"] = [name for name, column in zip(self.data_display, mapping) if column is None]
        entry["ignored_columns"] = [display for display, key in header if key not in self.data_index]
        if all(column is None for column in mapping):
            return None
        return mapping

    def _incompatible(self, entry, reason):
        entry["reason"] = reason
        if self.options.on_incompatible == ON_INCOMPATIBLE_EXCLUDE:
            entry["status"] = SOURCE_STATUS_EXCLUDED
            self.excluded_tables += 1
        else:
            entry["status"] = SOURCE_STATUS_SCHEMA_MISMATCH
            self.mismatch = True

    # -- rows --------------------------------------------------------------

    def _append_rows(self, source, table, entry, mapping, width):
        options = self.options
        limits = self.limits
        prefix = []
        if self.provenance:
            prefix.append(source.file_name)
            if len(self.provenance) > 1:
                prefix.append(table.sheet)
                if table.sheet is None:
                    self.sheet_null = True
        self.row_starts.append(self.spool.count)
        self.row_entries.append(entry)
        dedupe_positions = (
            [self.data_index.get(key) for key in self.dedupe_keys]
            if options.dedupe == DEDUPE_KEY_COLUMNS else None
        )
        sort_positions = [self.data_index.get(key) for key in self.sort_keys]
        keep_last = options.dedupe != DEDUPE_NONE and options.dedupe_keep == DEDUPE_KEEP_LAST
        checked = 0
        for row_number, values in table.rows():
            if checked % _CANCEL_CHECK_INTERVAL == 0:
                _check_cancel(self.cancel_requested)
            checked += 1
            cells = list(values)
            if len(cells) > width:
                if any(_cell_has_content(value) for value in cells[width:]):
                    raise TabularMergeError(
                        "row_has_extra_values",
                        f"Row {row_number} in {_safe_name(source)} has more values than there are columns.",
                    )
                cells = cells[:width]
            if not any(_cell_has_content(value) for value in cells):
                entry["blank_rows_skipped"] += 1
                self.blank_rows += 1
                continue
            if len(cells) < width:
                entry["short_rows_padded"] += 1
                cells.extend([""] * (width - len(cells)))
            for value in cells:
                if len(value) > limits.max_cell_chars:
                    raise TabularMergeError(
                        "cell_too_large",
                        f"Row {row_number} in {_safe_name(source)} has a value longer than "
                        f"{limits.max_cell_chars} characters.",
                    )
            if self.rows_read >= limits.max_total_rows:
                raise TabularMergeError(
                    "row_limit_exceeded",
                    f"The selected files hold more than {limits.max_total_rows:,} rows. "
                    "Merge fewer files here, or use a workflow for larger merges.",
                )
            self.rows_read += 1
            data = [cells[column] if column is not None else None for column in mapping]
            if options.dedupe != DEDUPE_NONE:
                digest = _row_digest(
                    data if dedupe_positions is None else _values_at(data, dedupe_positions)
                )
                if digest is not None:
                    if keep_last:
                        previous = self.last_digest.get(digest)
                        if previous is not None:
                            owner = self._entry_for_row(previous)
                            owner["rows"] -= 1
                            owner["duplicates_removed"] += 1
                            self.duplicates_removed += 1
                        self.last_digest[digest] = self.spool.count
                    elif digest in self.seen_digests:
                        entry["duplicates_removed"] += 1
                        self.duplicates_removed += 1
                        continue
                    else:
                        self.seen_digests.add(digest)
            if self.sort_keys:
                if self.spool.count >= limits.max_sort_rows:
                    raise TabularMergeError(
                        "sort_limit_exceeded",
                        f"Sorting is available for merges of up to {limits.max_sort_rows:,} rows.",
                    )
                self.sort_values.append(tuple(
                    _sort_value(data[column] if column is not None else None, item)
                    for column, item in zip(sort_positions, options.sort_by)
                ))
            self.spool.append(prefix + data)
            entry["rows"] += 1

    def _entry_for_row(self, index):
        return self.row_entries[bisect.bisect_right(self.row_starts, index) - 1]

    # -- finish ------------------------------------------------------------

    def finish(self):
        report = self.report
        if self.mismatch:
            report["status"] = "failed"
            report["columns"] = list(self.provenance or ()) + list(self.data_display)
            for entry in report["sources"]:
                if entry["status"] in (SOURCE_STATUS_MERGED, SOURCE_STATUS_NOT_PROCESSED):
                    entry["status"] = SOURCE_STATUS_COMPATIBLE
                    entry["rows"] = 0
                    entry["blank_rows_skipped"] = 0
                    entry["short_rows_padded"] = 0
                    entry["duplicates_removed"] = 0
            raise TabularMergeError("schema_mismatch", _mismatch_message(report), report=report)
        if self.merged_tables == 0:
            report["status"] = "failed"
            raise TabularMergeError(
                "nothing_to_merge",
                "None of the selected files has a sheet with column headers and matching columns to merge.",
                report=report,
            )
        self._require_named_columns(self.dedupe_keys, "dedupe_column_not_found", "remove duplicates")
        self._require_named_columns(self.sort_keys, "sort_column_not_found", "sort")

        columns = tuple(self.provenance) + tuple(self.data_display)
        nullable = set()
        if len(self.provenance) > 1 and self.sheet_null:
            nullable.add(self.provenance[1])
        for name, seen in zip(self.data_display, self.seen_counts):
            if seen < self.merged_tables:
                nullable.add(name)
        keep_last = self.options.dedupe != DEDUPE_NONE and self.options.dedupe_keep == DEDUPE_KEEP_LAST
        row_count = self.spool.count - (self.duplicates_removed if keep_last else 0)
        order = self._sort_order() if self.sort_keys else None
        keep = self._keep_last_predicate() if keep_last else None

        report["status"] = "merged"
        report["columns"] = list(columns)
        report["nullable_columns"] = [name for name in columns if name in nullable]
        report["totals"] = {
            "sources": report["totals"]["sources"],
            "tables_merged": self.merged_tables,
            "rows": row_count,
            "columns": len(columns),
            "blank_rows_skipped": self.blank_rows,
            "duplicates_removed": self.duplicates_removed,
            "excluded": self.excluded_tables,
        }
        limitations = []
        if any(entry.get("format") != TABULAR_MERGE_FORMAT_CSV for entry in report["sources"]):
            limitations.extend(_EXCEL_LIMITATIONS)
        if self.excluded_tables:
            considered = sum(
                entry["status"] in (SOURCE_STATUS_MERGED, SOURCE_STATUS_EXCLUDED) for entry in report["sources"]
            )
            limitations.append(_EXCLUDED_LIMITATION.format(count=self.excluded_tables, total=considered))
        if any(name in nullable for name in self.data_display):
            limitations.append(_BLANK_COLUMNS_LIMITATION)
        if any(entry.get("ignored_columns") for entry in report["sources"] if entry["status"] == SOURCE_STATUS_MERGED):
            limitations.append(_IGNORED_COLUMNS_LIMITATION)
        report["limitations"] = limitations
        result = TabularMergeResult(
            columns, report, self.spool, nullable=nullable, row_count=row_count, order=order, keep=keep,
        )
        self.sort_values = []
        return result

    def _sort_order(self):
        values = self.sort_values
        order = list(range(self.spool.count))
        for position in reversed(range(len(self.options.sort_by))):
            descending = self.options.sort_by[position].descending
            order.sort(key=lambda index, position=position: values[index][position], reverse=descending)
        return order

    def _keep_last_predicate(self):
        offset = len(self.provenance)
        positions = (
            [self.data_index[key] for key in self.dedupe_keys]
            if self.options.dedupe == DEDUPE_KEY_COLUMNS else None
        )
        last = self.last_digest

        def keep(index, values):
            data = values[offset:]
            digest = _row_digest(data if positions is None else _values_at(data, positions))
            return digest is None or last.get(digest) == index

        return keep


def _validate_sources(sources, limits, *, minimum=2):
    if len(sources) < minimum:
        raise TabularMergeError(
            "too_few_sources", "Merging needs at least two files." if minimum > 1 else "Select a file to inspect.",
        )
    if len(sources) > limits.max_sources:
        raise TabularMergeError(
            "too_many_sources",
            f"{len(sources)} files were selected; at most {limits.max_sources} can be used here.",
        )
    seen = set()
    for source in sources:
        if not isinstance(source, TabularMergeSource):
            raise TabularMergeError("invalid_source", "Each merge source must be a TabularMergeSource.")
        if not isinstance(source.source_id, str) or not source.source_id.strip():
            raise TabularMergeError("invalid_source", "Each merge source needs an identifier.")
        if source.source_id in seen:
            raise TabularMergeError("duplicate_source", "The same file was selected more than once.")
        seen.add(source.source_id)
        if not callable(source.load_bytes):
            raise TabularMergeError("invalid_source", "Each merge source needs a byte loader.")
        if TABULAR_MERGE_EXTENSION_FORMATS.get(source.resolved_extension()) is None:
            raise TabularMergeError(
                "unsupported_format",
                f"{_safe_name(source)} isn't a CSV or Excel file (.csv, .xlsx, .xlsm, .xls).",
            )


def _new_report(options, source_count):
    return {
        "version": TABULAR_MERGE_REPORT_VERSION,
        "status": "running",
        "policy": options.policy_report(),
        "columns": [],
        "nullable_columns": [],
        "source_column": None,
        "sheet_column": None,
        "totals": {
            "sources": source_count, "tables_merged": 0, "rows": 0, "columns": 0,
            "blank_rows_skipped": 0, "duplicates_removed": 0, "excluded": 0,
        },
        "sources": [],
        "warnings": [],
        "limitations": [],
    }


def _new_source_entry(source, reader, sheet):
    entry = {
        "source_id": source.source_id,
        "file_name": _safe_name(source),
        "format": TABULAR_MERGE_EXTENSION_FORMATS.get(source.resolved_extension()),
        "sheet": sheet,
        "encoding": None,
        "delimiter": None,
        "header_row": None,
        "rows": 0,
        "blank_rows_skipped": 0,
        "short_rows_padded": 0,
        "duplicates_removed": 0,
        "status": SOURCE_STATUS_NOT_PROCESSED,
        "reason": None,
        "missing_columns": [],
        "extra_columns": [],
        "ignored_columns": [],
        "renamed_columns": [],
        "order_differs": False,
        "warnings": [],
    }
    entry.update(reader.describe())
    return entry


def _safe_name(source):
    name = str(getattr(source, "file_name", "") or "").strip()
    return name or "A selected file"


def _suffixed_name(base, suffix):
    ending = f" ({suffix})"
    name = base
    while len((name + ending).encode("utf-8")) > MAX_COLUMN_NAME_BYTES and name:
        name = name[:-1].rstrip()
    return name + ending


def _check_cancel(cancel_requested):
    if cancel_requested is not None and cancel_requested():
        raise TabularMergeCancelled()


def _load_source_bytes(source, limits):
    content = source.load_bytes()
    if isinstance(content, bytearray):
        content = bytes(content)
    if not isinstance(content, bytes):
        raise TabularMergeError("source_unavailable", f"{_safe_name(source)} could not be read.")
    if len(content) > limits.max_source_bytes:
        raise TabularMergeError(
            "source_too_large",
            f"{_safe_name(source)} is larger than the {limits.max_source_bytes // (1024 * 1024)} MB merge limit.",
        )
    return content


def _alias_index(options):
    index = {}
    for target, aliases in options.column_aliases:
        target_key = normalize_header_name(target)
        for alias in aliases:
            index[normalize_header_name(alias)] = (target, target_key)
    return index


def _header_names(raw_header, source, limits, entry):
    """Display and comparison names for one header row; trailing blanks are dropped."""
    cells = list(raw_header)
    while cells and not _display_header(cells[-1]):
        cells.pop()
    if not cells:
        raise TabularMergeError("empty_source", f"{_safe_name(source)} has no header row.")
    names = []
    seen = {}
    for position, value in enumerate(cells, start=1):
        display = _display_header(value)
        if not display:
            display = f"Column {position}"
            entry["warnings"].append({
                "code": "blank_header",
                "message": f'Column {position} has no header, so it is named "{display}".',
            })
        if len(display.encode("utf-8")) > limits.max_header_bytes:
            raise TabularMergeError(
                "header_too_long",
                f"A column header in {_safe_name(source)} is longer than {limits.max_header_bytes} bytes.",
            )
        normalized = display.casefold()
        if normalized in seen:
            raise TabularMergeError(
                "duplicate_columns",
                f'{_safe_name(source)} has more than one "{display}" column.',
            )
        seen[normalized] = position
        names.append((display, normalized))
    return names


def _apply_aliases(header, alias_index, source, entry):
    """Rename headers that are aliases of a target column; renaming must not duplicate one."""
    if not alias_index:
        return header
    renamed = []
    result = []
    seen = set()
    for display, key in header:
        target = alias_index.get(key)
        if target is not None:
            renamed.append({"from": display, "to": target[0]})
            display, key = target
        if key in seen:
            raise TabularMergeError(
                "duplicate_columns",
                f'{_safe_name(source)} has more than one column that becomes "{display}".',
            )
        seen.add(key)
        result.append((display, key))
    entry["renamed_columns"] = renamed
    return result


def _match_header(reference, header, schema_policy, entry):
    """Positions in ``header`` for each reference column, or None on a mismatch."""
    reference_keys = [normalized for _, normalized in reference]
    header_keys = [normalized for _, normalized in header]
    positions = {key: index for index, key in enumerate(header_keys)}
    missing = [display for display, key in reference if key not in positions]
    reference_set = set(reference_keys)
    extra = [display for display, key in header if key not in reference_set]
    entry["missing_columns"] = missing
    entry["extra_columns"] = extra
    if missing or extra:
        return None
    if reference_keys != header_keys:
        entry["order_differs"] = True
        if schema_policy == SCHEMA_POLICY_EXACT_ORDER:
            return None
    return [positions[key] for key in reference_keys]


def _mismatch_message(report):
    reference = report["sources"][0]["file_name"] if report["sources"] else "the first file"
    parts = []
    for entry in report["sources"]:
        if entry["status"] != SOURCE_STATUS_SCHEMA_MISMATCH:
            continue
        details = []
        if entry["reason"] == "no_matching_columns":
            details.append("none of the requested columns")
        if entry["missing_columns"] and entry["reason"] != "no_matching_columns":
            details.append(f"missing {', '.join(_quoted(entry['missing_columns']))}")
        if entry["extra_columns"]:
            details.append(f"extra {', '.join(_quoted(entry['extra_columns']))}")
        if not details and entry["order_differs"]:
            details.append("columns in a different order")
        label = entry["file_name"] if not entry.get("sheet") else f'{entry["file_name"]} sheet "{entry["sheet"]}"'
        parts.append(f"{label} ({'; '.join(details)})")
    return (
        f"These files don't have the same columns as {reference}: {'; '.join(parts)}. "
        "Nothing was merged."
    )


def _quoted(values, limit=8):
    values = list(values)
    shown = [f'"{value}"' for value in values[:limit]]
    if len(values) > limit:
        shown.append(f"and {len(values) - limit} more")
    return shown


def _cell_has_content(value):
    return bool(value) and bool(str(value).strip())


def _values_at(data, positions):
    return [data[position] if position is not None and position < len(data) else None for position in positions]


def _row_digest(values):
    """A collision-resistant key for duplicate detection, or None when every value is blank.

    Missing (null) and empty values compare equal, and trailing blanks are ignored, so a row
    read before a later file added a column matches the same row read after it.
    """
    normalized = ["" if value is None else value for value in values]
    while normalized and normalized[-1] == "":
        normalized.pop()
    if not any(_cell_has_content(value) for value in normalized):
        return None
    encoded = json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.blake2b(encoded, digest_size=16).digest()


def _sort_value(value, sort):
    """A comparable key; typed values sort before text that isn't that type, blanks last."""
    ascending = not sort.descending
    typed_rank = 0 if ascending else 2
    blank_rank = 2 if ascending else 0
    if value is None or not str(value).strip():
        return (blank_rank, "")
    if sort.value_type == SORT_TYPE_NUMBER:
        number = _parse_number(value)
        if number is not None:
            return (typed_rank, number)
        return (1, value.casefold())
    if sort.value_type == SORT_TYPE_DATE:
        moment = _parse_date(value)
        if moment is not None:
            return (typed_rank, moment)
        return (1, value.casefold())
    return (typed_rank, value.casefold())


def _parse_number(value):
    text = value.strip()
    if text[:1] in _CURRENCY_PREFIXES:
        text = text[1:].strip()
    if not _NUMBER_TEXT.fullmatch(text):
        return None
    try:
        number = float(text.replace(",", ""))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _parse_date(value):
    text = value.strip()
    if len(text) < 10 or not text[:4].isdigit():
        return None
    try:
        if len(text) == 10:
            day = date.fromisoformat(text)
            return datetime(day.year, day.month, day.day)
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


# ---------------------------------------------------------------------------
# Inspection
# ---------------------------------------------------------------------------


def _date_extents(header, kinds, days):
    """Each column every filled cell of which reads as a date, with its earliest and latest day.

    The reading is the calculation's own (``tabular_column_reading``), so a column is listed
    here exactly when a calculation reads it as dates. ``cells_read`` counts its filled cells.
    """
    extents = []
    for index, name in enumerate(header):
        if tabular_column_reading(kinds[index])["reads_as"] != "date":
            continue
        extents.append({
            "column": name,
            "earliest_day": days[index][0].isoformat(), "latest_day": days[index][1].isoformat(),
            "cells_read": kinds[index]["date_text"],
        })
    return extents


def preview_tabular_source(source):
    """Read headers and at most three rows per visible sheet, and every date column's extent.

    Planning uses much smaller limits than execution. An explicit first-row header
    also prevents a blank/malicious input from triggering an unbounded header scan.

    ``date_columns`` (from 1.0.58) names each column every filled cell of which reads as a
    date, with the earliest and latest day it holds, measured over every row of the bytes
    read. The samples stay discovery only. Run 17 (FAA-02): asked about "yesterday" over
    exercise data dated 2026-11-15, the planner read the day from today's calendar alone,
    because nothing it was given said which days the data holds, and every row was filtered
    out.
    """
    limits = TabularMergeLimits(
        max_source_bytes=8 * 1024 * 1024, max_columns=50,
        max_workbook_uncompressed_bytes=32 * 1024 * 1024,
        max_workbook_entries=1000, max_sheets_per_source=8,
    )
    _validate_sources([source], limits, minimum=1)
    content = _load_source_bytes(source, limits)
    reader = _open_reader(source, content, limits)
    try:
        options = TabularInspectOptions(sheets=SHEETS_ALL, header_row=1, sample_rows=3)
        tables = []
        for sheet, skip_reason in reader.plan(options, limits):
            if skip_reason:
                continue
            table = reader.open_table(sheet, 1)
            try:
                header = list(table.header)
                if len(header) > limits.max_columns:
                    raise TabularMergeError("too_many_columns", "This source exceeds the planning column limit.")
                if any(not isinstance(value, str) or not value.strip() for value in header):
                    raise TabularMergeError("ambiguous_headers", "This source needs explicit column headers.")
                header = [value.strip() for value in header]
                if any(len(value) > 128 for value in header):
                    raise TabularMergeError("header_too_long", "A column exceeds the native header limit.")
                if len({value.casefold() for value in header}) != len(header):
                    raise TabularMergeError("duplicate_columns", "This source needs unambiguous column headers.")
                samples = []
                kinds = [dict.fromkeys(TABULAR_VALUE_KINDS, 0) for _ in header]
                days = [[None, None] for _ in header]
                for _row_number, values in table.rows():
                    if len(samples) < options.sample_rows:
                        samples.append([_clip_sample(value) for value in values[:len(header)]])
                    for index, value in enumerate(values[:len(header)]):
                        kind = tabular_value_kind(value)
                        kinds[index][kind] += 1
                        if kind == "date_text":
                            day = tabular_cell_date(value)
                            low, high = days[index]
                            days[index] = [day if low is None else min(low, day), day if high is None else max(high, day)]
                tables.append({
                    "sheet": sheet, "header_row": table.header_row,
                    "columns": header,
                    "sample_rows": samples, "content_complete": False,
                    "date_columns": _date_extents(header, kinds, days),
                })
            finally:
                table.close()
        return {"status": "inspected", "tables": tables, "content_complete": False}
    finally:
        reader.close()


def inspect_tabular_sources(
    sources: Sequence[TabularMergeSource],
    *,
    options: Optional[TabularInspectOptions] = None,
    limits: Optional[TabularMergeLimits] = None,
    cancel_requested: Optional[Callable[[], bool]] = None,
) -> dict:
    """Describe each file's sheets, headers, row counts and samples, and how their columns line up.

    A file that can't be read is reported with its problem rather than failing the inspection.
    """
    options = options or TabularInspectOptions()
    limits = limits or TabularMergeLimits()
    sources = list(sources or ())
    _validate_sources(sources, limits, minimum=1)
    report = {
        "version": TABULAR_INSPECTION_VERSION,
        "options": {
            "sheet": options.sheet, "sheets": options.sheets,
            "header_row": options.header_row, "sample_rows": options.sample_rows,
        },
        "sources": [],
        "compatibility": None,
        "samples_omitted": False,
        "limitations": [],
    }
    inspected = []
    for source in sources:
        _check_cancel(cancel_requested)
        entry = {
            "source_id": source.source_id,
            "file_name": _safe_name(source),
            "format": TABULAR_MERGE_EXTENSION_FORMATS.get(source.resolved_extension()),
            "status": "inspected",
            "problem": None,
            "encoding": None,
            "delimiter": None,
            "sheets": [],
            "tables": [],
        }
        report["sources"].append(entry)
        reader = None
        try:
            content = _load_source_bytes(source, limits)
            reader = _open_reader(source, content, limits)
            entry.update(reader.describe())
            entry["sheets"] = [{"name": name, "visible": state == "visible"} for name, state in reader.sheet_states()]
            for sheet, skip_reason in reader.plan(options, limits):
                _check_cancel(cancel_requested)
                table_entry = {"sheet": sheet, "status": "inspected", "reason": None, "problem": None}
                entry["tables"].append(table_entry)
                if skip_reason is not None:
                    table_entry.update(status=SOURCE_STATUS_SKIPPED, reason=skip_reason)
                    continue
                try:
                    table = reader.open_table(sheet, options.header_row)
                except TabularMergeCancelled:
                    raise
                except TabularMergeError as exc:
                    table_entry.update(status="problem", problem={"code": exc.code, "message": exc.message})
                    continue
                try:
                    header = _inspect_table(source, table, table_entry, options, limits, cancel_requested)
                except TabularMergeCancelled:
                    raise
                except TabularMergeError as exc:
                    table_entry.update(status="problem", problem={"code": exc.code, "message": exc.message})
                    continue
                finally:
                    table.close()
                inspected.append((entry, table_entry, header))
        except TabularMergeCancelled:
            raise
        except TabularMergeError as exc:
            entry["status"] = "problem"
            entry["problem"] = {"code": exc.code, "message": exc.message}
        finally:
            if reader is not None:
                reader.close()

    report["compatibility"] = _compatibility(inspected)
    limitations = ["Row counts leave out blank rows."]
    if options.sample_rows:
        limitations.append(
            f"Samples show up to {options.sample_rows} row(s) per sheet, and sample values longer than "
            f"{_INSPECT_CELL_CHARS} characters are shortened."
        )
    if any(entry["format"] != TABULAR_MERGE_FORMAT_CSV for entry in report["sources"]):
        limitations.append("Excel formulas are shown as their last calculated values.")
    report["limitations"] = limitations
    _fit_inspection_budget(report)
    return report


def _inspect_table(source, table, table_entry, options, limits, cancel_requested):
    probe = {"warnings": []}
    header = _header_names(table.header, source, limits, probe)
    width = len(header)
    samples = []
    count = 0
    capped = False
    extra_rows = 0
    first_data_row = None
    for row_number, values in table.rows():
        if count % _CANCEL_CHECK_INTERVAL == 0:
            _check_cancel(cancel_requested)
        cells = list(values)
        if not any(_cell_has_content(value) for value in cells):
            continue
        if first_data_row is None:
            first_data_row = (row_number, cells)
        if len(cells) > width and any(_cell_has_content(value) for value in cells[width:]):
            extra_rows += 1
        count += 1
        if len(samples) < options.sample_rows:
            row = [_clip_sample(value) for value in cells[:width]]
            samples.append(row + [""] * (width - len(row)))
        if count >= limits.max_total_rows:
            capped = True
            break
    warnings = list(probe["warnings"])
    header_values = sum(_cell_has_content(value) for value in table.header)
    if (
        options.header_row is None and header_values == 1 and first_data_row is not None
        and sum(_cell_has_content(value) for value in first_data_row[1]) > 1
    ):
        warnings.append({
            "code": "possible_title_row",
            "message": (
                f"Row {table.header_row} has only one value, so it may be a title rather than column "
                f"headers; row {first_data_row[0]} may hold the headers."
            ),
            "suggested_header_row": first_data_row[0],
        })
    if extra_rows:
        warnings.append({
            "code": "rows_with_extra_values",
            "message": f"{extra_rows} row(s) have more values than there are column headers.",
        })
    table_entry.update({
        "header_row": table.header_row,
        "columns": [display for display, _ in header],
        "row_count": count,
        "row_count_capped": capped,
        "sample_rows": samples,
        "warnings": warnings,
    })
    return header


def _clip_sample(value):
    text = "" if value is None else str(value)
    if len(text) > _INSPECT_CELL_CHARS:
        return text[:_INSPECT_CELL_CHARS - 1] + "\u2026"
    return text


def _compatibility(inspected):
    groups = {}
    order = None
    same_order = True
    presence = {}
    for entry, table_entry, header in inspected:
        keys = [key for _, key in header]
        group = groups.setdefault(
            tuple(sorted(keys)), {"columns": [display for display, _ in header], "tables": []},
        )
        group["tables"].append({
            "source_id": entry["source_id"], "file_name": entry["file_name"], "sheet": table_entry["sheet"],
        })
        if order is None:
            order = keys
        elif keys != order:
            same_order = False
        for display, key in header:
            item = presence.setdefault(key, {"name": display, "present_in": 0})
            item["present_in"] += 1
    near = {}
    for key, item in presence.items():
        squashed = _NOT_WORD.sub("", key)
        if squashed:
            near.setdefault(squashed, []).append(item["name"])
    similar = [{"names": names} for names in near.values() if len(names) > 1]
    identical = len(groups) == 1
    if not inspected:
        suggested = None
    elif identical:
        suggested = SCHEMA_POLICY_BY_NAME
    else:
        suggested = SCHEMA_POLICY_MAPPED if similar else SCHEMA_POLICY_UNION
    return {
        "tables": len(inspected),
        "identical_columns": bool(inspected) and identical,
        "same_order": bool(inspected) and identical and same_order,
        "groups": list(groups.values()),
        "columns": [{"name": item["name"], "present_in": item["present_in"]} for item in presence.values()],
        "similar_columns": similar,
        "suggested_policy": suggested,
    }


def _json_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _fit_inspection_budget(report):
    if _json_size(report) <= _INSPECT_MAX_BYTES:
        return
    for entry in report["sources"]:
        for table in entry["tables"]:
            if table.get("sample_rows"):
                table["sample_rows"] = []
    report["samples_omitted"] = True
    report["limitations"].append("Sample rows were left out to keep the inspection small.")
    if _json_size(report) > _INSPECT_MAX_BYTES:
        raise TabularMergeError(
            "inspection_too_large", "The selected files have too many sheets or columns to inspect here.",
        )


# ---------------------------------------------------------------------------
# Readers
# ---------------------------------------------------------------------------


class _Table:
    """A header plus a row iterator over one sheet or CSV body."""

    format = ""
    sheet = None
    header_row = None

    @property
    def header(self):
        raise NotImplementedError

    def rows(self):
        raise NotImplementedError

    def close(self):
        return None


class _Reader:
    """One opened source file; workbooks can hold several tables."""

    format = ""

    def __init__(self, source):
        self.source = source

    def describe(self):
        return {}

    def sheet_states(self):
        return []

    def plan(self, options, limits):
        """``(sheet, skip_reason)`` for each table to read, in order."""
        states = self.sheet_states()
        if options.sheets == SHEETS_ALL:
            if not states:
                raise TabularMergeError("empty_source", f"{_safe_name(self.source)} has no worksheets.")
            if len(states) > limits.max_sheets_per_source:
                raise TabularMergeError(
                    "too_many_sheets",
                    f"{_safe_name(self.source)} has more than {limits.max_sheets_per_source} sheets.",
                )
            return [(name, None if state == "visible" else "hidden_sheet") for name, state in states]
        return [(_select_sheet(states, options.sheet, self.source), None)]

    def open_table(self, sheet, header_row):
        raise NotImplementedError

    def close(self):
        return None


def _open_reader(source, content, limits, *, require_formula_cache=False):
    table_format = TABULAR_MERGE_EXTENSION_FORMATS[source.resolved_extension()]
    if table_format == TABULAR_MERGE_FORMAT_CSV:
        return _CsvReader(source, content)
    if table_format == TABULAR_MERGE_FORMAT_XLSX:
        return _XlsxReader(source, content, limits, require_formula_cache=require_formula_cache)
    return _XlsReader(source, content)


class _CsvReader(_Reader):
    format = TABULAR_MERGE_FORMAT_CSV

    def __init__(self, source, content):
        super().__init__(source)
        self._text, self._encoding = _decode_csv(content, source)
        self._delimiter = _detect_delimiter(self._text)

    def describe(self):
        return {"encoding": self._encoding, "delimiter": self._delimiter}

    def plan(self, options, limits):
        return [(None, None)]

    def open_table(self, sheet, header_row):
        return _CsvTable(self.source, self._text, self._delimiter, header_row)


class _CsvTable(_Table):
    format = TABULAR_MERGE_FORMAT_CSV

    def __init__(self, source, text, delimiter, header_row):
        self._source = source
        self._reader = csv.reader(
            io.StringIO(text, newline=""), delimiter=delimiter, quotechar='"', doublequote=True, strict=False,
        )
        self._header = None
        # Rows are counted as records, as a spreadsheet shows them, not as physical lines.
        record = 0
        try:
            for values in self._reader:
                record += 1
                if header_row is not None and record < header_row:
                    continue
                if any(_cell_has_content(value) for value in values):
                    self._header = values
                    self.header_row = record
                    self._record = record
                    break
                if header_row is not None:
                    raise TabularMergeError(
                        "empty_source", f"Row {header_row} in {_safe_name(source)} is blank, so it has no column headers.",
                    )
        except csv.Error as exc:
            raise TabularMergeError(
                "unreadable_csv", f"{_safe_name(source)} couldn't be read as CSV near line {self._reader.line_num}.",
            ) from exc
        if self._header is None:
            raise TabularMergeError(
                "empty_source",
                f"{_safe_name(source)} has no header row." if header_row is None
                else f"{_safe_name(source)} has fewer than {header_row} rows.",
            )

    @property
    def header(self):
        return self._header

    def rows(self):
        reader = self._reader
        try:
            for values in reader:
                self._record += 1
                yield self._record, values
        except csv.Error as exc:
            raise TabularMergeError(
                "unreadable_csv", f"{_safe_name(self._source)} couldn't be read as CSV near line {reader.line_num}.",
            ) from exc


def _decode_csv(content, source):
    for bom, encoding in (
        (codecs.BOM_UTF32_LE, "utf-32"), (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"), (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if content.startswith(bom):
            try:
                return content.decode(encoding), encoding
            except UnicodeDecodeError as exc:
                raise TabularMergeError(
                    "unreadable_csv", f"{_safe_name(source)} has text that doesn't match its encoding.",
                ) from exc
    if b"\x00" in content[:_CSV_SNIFF_BYTES]:
        raise TabularMergeError("unreadable_csv", f"{_safe_name(source)} doesn't look like a text CSV file.")
    for encoding in ("utf-8", "cp1252"):
        try:
            return content.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return content.decode("latin-1"), "latin-1"


def _detect_delimiter(text):
    """The most frequent supported delimiter outside quotes on the first nonblank line."""
    counts = {delimiter: 0 for delimiter in _CSV_DELIMITERS}
    in_quotes = False
    seen_content = False
    for character in text[:_CSV_SNIFF_BYTES]:
        if character == '"':
            in_quotes = not in_quotes
            seen_content = True
            continue
        if in_quotes:
            continue
        if character in "\r\n":
            if seen_content:
                break
            continue
        if character in counts:
            counts[character] += 1
        if not character.isspace():
            seen_content = True
    best = max(_CSV_DELIMITERS, key=lambda delimiter: (counts[delimiter], -_CSV_DELIMITERS.index(delimiter)))
    return best if counts[best] else ","


class _XlsxReader(_Reader):
    format = TABULAR_MERGE_FORMAT_XLSX

    def __init__(self, source, content, limits, *, require_formula_cache=False):
        super().__init__(source)
        _guard_workbook_archive(content, source, limits)
        # openpyxl is imported only when a workbook is merged; it is a large binary dependency.
        from openpyxl import load_workbook

        self._formula_workbook = None
        try:
            self._workbook = load_workbook(
                io.BytesIO(content), read_only=True, data_only=True, keep_links=False,
            )
            if require_formula_cache:
                self._formula_workbook = load_workbook(
                    io.BytesIO(content), read_only=True, data_only=False, keep_links=False,
                )
        except Exception as exc:
            self.close()
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(source)} couldn't be opened as an Excel workbook.",
            ) from exc

    def sheet_states(self):
        try:
            return [
                (worksheet.title, getattr(worksheet, "sheet_state", "visible"))
                for worksheet in self._workbook.worksheets
            ]
        except Exception as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(self.source)} couldn't be read as an Excel workbook.",
            ) from exc

    def open_table(self, sheet, header_row, *, cell_range=None):
        try:
            return _XlsxTable(
                self.source, self._workbook[sheet], sheet, header_row,
                formula_worksheet=self._formula_workbook[sheet] if self._formula_workbook is not None else None,
                cell_range=cell_range,
            )
        except TabularMergeError:
            raise
        except Exception as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(self.source)} couldn't be read as an Excel workbook.",
            ) from exc

    def close(self):
        for attribute in ("_workbook", "_formula_workbook"):
            workbook = getattr(self, attribute, None)
            if workbook is not None:
                setattr(self, attribute, None)
                try:
                    workbook.close()
                except Exception:
                    # The reader is closing; library cleanup failures are safe to ignore.
                    pass


class _XlsxTable(_Table):
    format = TABULAR_MERGE_FORMAT_XLSX

    def __init__(self, source, worksheet, sheet, header_row, *, formula_worksheet=None, cell_range=None):
        self._source = source
        self.sheet = sheet
        worksheet.reset_dimensions()
        bounds = {}
        if header_row is not None:
            bounds["min_row"] = header_row
        if cell_range is not None:
            from openpyxl.utils.cell import range_boundaries

            first_column, _first_row, last_column, last_row = range_boundaries(cell_range)
            bounds.update(min_col=first_column, max_col=last_column, max_row=last_row)
        self._iterator = worksheet.iter_rows(values_only=True, **bounds)
        if formula_worksheet is not None:
            formula_worksheet.reset_dimensions()
        self._formulas = formula_worksheet.iter_rows(**bounds) if formula_worksheet is not None else None
        self._row_number = bounds.get("min_row", 1) - 1
        self._header = None
        for values in self._iterator:
            self._row_number += 1
            self._check_formula_values(values)
            if header_row is not None and self._row_number < header_row:
                continue
            cells = [_excel_text(value) for value in values]
            if any(_cell_has_content(value) for value in cells):
                self._header = cells
                self.header_row = self._row_number
                break
            if header_row is not None:
                raise TabularMergeError(
                    "empty_source",
                    f'Row {header_row} of sheet "{sheet}" in {_safe_name(source)} is blank, so it has no column headers.',
                )
        if self._header is None:
            raise TabularMergeError(
                "empty_source", f'Sheet "{sheet}" in {_safe_name(source)} has no header row.',
            )

    @property
    def header(self):
        return self._header

    def rows(self):
        try:
            for values in self._iterator:
                self._row_number += 1
                self._check_formula_values(values)
                yield self._row_number, [_excel_text(value) for value in values]
        except TabularMergeError:
            raise
        except Exception as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(self._source)} couldn't be read near row {self._row_number}.",
            ) from exc

    def _check_formula_values(self, values):
        if self._formulas is None:
            return
        formulas = next(self._formulas, ())
        if any(cell.data_type == "f" and (index >= len(values) or values[index] is None)
               for index, cell in enumerate(formulas)):
            raise TabularMergeError(
                "formula_cache_missing", "A formula has no saved value. Save recalculated values before calculating.",
            )


def _guard_workbook_archive(content, source, limits):
    if content[:8] == _OLE_MAGIC:
        raise TabularMergeError(
            "encrypted_workbook",
            f"{_safe_name(source)} is password-protected or encrypted, so it can't be merged.",
        )
    if content[:4] != _ZIP_MAGIC:
        raise TabularMergeError("unreadable_workbook", f"{_safe_name(source)} isn't a valid Excel workbook.")
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise TabularMergeError(
            "unreadable_workbook", f"{_safe_name(source)} isn't a valid Excel workbook.",
        ) from exc
    with archive:
        entries = archive.infolist()
        if len(entries) > limits.max_workbook_entries:
            raise TabularMergeError("workbook_too_large", f"{_safe_name(source)} has too many internal parts to merge.")
        if sum(entry.file_size for entry in entries) > limits.max_workbook_uncompressed_bytes:
            raise TabularMergeError(
                "workbook_too_large", f"{_safe_name(source)} is too large to merge once uncompressed.",
            )
        try:
            unsafe = first_unsafe_xml_part(archive, entries)
        except UnreadablePackageError as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(source)} isn't a valid Excel workbook.",
            ) from exc
    if unsafe is not None:
        raise TabularMergeError(
            "unreadable_workbook",
            f"{_safe_name(source)} isn't a valid Excel workbook; it has XML that Excel files can't contain.",
        )


class _XlsReader(_Reader):
    format = TABULAR_MERGE_FORMAT_XLS

    def __init__(self, source, content):
        super().__init__(source)
        if content[:8] != _OLE_MAGIC:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(source)} isn't a valid Excel 97-2003 (.xls) workbook.",
            )
        # xlrd is imported only when a legacy workbook is merged.
        import xlrd

        self._xlrd = xlrd
        try:
            self._book = xlrd.open_workbook(file_contents=content, on_demand=True)
        except Exception as exc:
            code = "encrypted_workbook" if "encrypt" in str(exc).lower() else "unreadable_workbook"
            message = (
                f"{_safe_name(source)} is password-protected or encrypted, so it can't be merged."
                if code == "encrypted_workbook"
                else f"{_safe_name(source)} couldn't be opened as an Excel workbook."
            )
            raise TabularMergeError(code, message) from exc

    def sheet_states(self):
        try:
            names = self._book.sheet_names()
            visibility = getattr(self._book, "_sheet_visibility", None)
            if not isinstance(visibility, list) or len(visibility) != len(names):
                visibility = [
                    getattr(self._book.sheet_by_index(index), "visibility", 0) for index in range(len(names))
                ]
            return [(name, "visible" if state == 0 else "hidden") for name, state in zip(names, visibility)]
        except Exception as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(self.source)} couldn't be read as an Excel workbook.",
            ) from exc

    def open_table(self, sheet, header_row):
        try:
            worksheet = self._book.sheet_by_name(sheet)
            return _XlsTable(self.source, self._xlrd, worksheet, self._book.datemode, sheet, header_row)
        except TabularMergeError:
            raise
        except Exception as exc:
            raise TabularMergeError(
                "unreadable_workbook", f"{_safe_name(self.source)} couldn't be read as an Excel workbook.",
            ) from exc

    def close(self):
        book = getattr(self, "_book", None)
        if book is not None:
            self._book = None
            try:
                book.release_resources()
            except Exception:
                # The reader is closing; library cleanup failures are safe to ignore.
                pass


class _XlsTable(_Table):
    format = TABULAR_MERGE_FORMAT_XLS

    def __init__(self, source, xlrd, worksheet, datemode, sheet, header_row):
        self._source = source
        self._xlrd = xlrd
        self._worksheet = worksheet
        self._datemode = datemode
        self.sheet = sheet
        self._next_row = 0
        self._header = None
        while self._next_row < worksheet.nrows:
            row_number = self._next_row + 1
            cells = self._row_values(self._next_row)
            self._next_row += 1
            if header_row is not None and row_number < header_row:
                continue
            if any(_cell_has_content(value) for value in cells):
                self._header = cells
                self.header_row = row_number
                break
            if header_row is not None:
                raise TabularMergeError(
                    "empty_source",
                    f'Row {header_row} of sheet "{sheet}" in {_safe_name(source)} is blank, so it has no column headers.',
                )
        if self._header is None:
            raise TabularMergeError(
                "empty_source", f'Sheet "{sheet}" in {_safe_name(source)} has no header row.',
            )

    @property
    def header(self):
        return self._header

    def rows(self):
        while self._next_row < self._worksheet.nrows:
            row_number = self._next_row + 1
            cells = self._row_values(self._next_row)
            self._next_row += 1
            yield row_number, cells

    def _row_values(self, row_index):
        xlrd = self._xlrd
        values = []
        for cell in self._worksheet.row(row_index):
            if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                values.append("")
            elif cell.ctype == xlrd.XL_CELL_DATE:
                try:
                    values.append(_excel_text(xlrd.xldate_as_datetime(cell.value, self._datemode)))
                except Exception:
                    values.append(_excel_text(cell.value))
            elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                values.append("TRUE" if cell.value else "FALSE")
            elif cell.ctype == xlrd.XL_CELL_ERROR:
                values.append(xlrd.error_text_from_code.get(cell.value, "#ERROR"))
            else:
                values.append(_excel_text(cell.value))
        return values


def _select_sheet(sheets: List[Tuple[str, str]], requested, source):
    names = [name for name, _ in sheets]
    if not names:
        raise TabularMergeError("empty_source", f"{_safe_name(source)} has no worksheets.")
    if requested is not None:
        if requested in names:
            return requested
        folded = requested.casefold()
        for name in names:
            if name.casefold() == folded:
                return name
        raise TabularMergeError(
            "sheet_not_found",
            f'{_safe_name(source)} has no sheet named "{requested}". Its sheets are: '
            f"{', '.join(_quoted(names))}.",
            details={"available_sheets": names, "names_not_found": [requested], "names_that_exist": list(names)},
        )
    for name, state in sheets:
        if state == "visible":
            return name
    return names[0]


def _excel_text(value):
    """Canonical text for one Excel cell value."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value.is_integer() and abs(value) < _MAX_EXACT_INTEGER_FLOAT:
            return str(int(value))
        return repr(value)
    if isinstance(value, datetime):
        if value.tzinfo is None and value.time() == time(0, 0):
            return value.date().isoformat()
        return value.isoformat(timespec="seconds" if value.microsecond == 0 else "microseconds")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.isoformat(timespec="seconds" if value.microsecond == 0 else "microseconds")
    if isinstance(value, timedelta):
        total_seconds = int(value.total_seconds())
        sign = "-" if total_seconds < 0 else ""
        hours, remainder = divmod(abs(total_seconds), 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{sign}{hours}:{minutes:02d}:{seconds:02d}"
    return str(value)


__all__ = [
    "DEDUPE_EXACT_ROWS",
    "DEDUPE_KEEP_FIRST",
    "DEDUPE_KEEP_LAST",
    "DEDUPE_KEY_COLUMNS",
    "DEDUPE_NONE",
    "DEFAULT_INSPECT_SAMPLE_ROWS",
    "DEFAULT_SHEET_COLUMN_NAME",
    "DEFAULT_SOURCE_COLUMN_NAME",
    "MAX_INSPECT_SAMPLE_ROWS",
    "ON_INCOMPATIBLE_EXCLUDE",
    "ON_INCOMPATIBLE_FAIL",
    "SCHEMA_POLICY_BY_NAME",
    "SCHEMA_POLICY_EXACT_ORDER",
    "SCHEMA_POLICY_MAPPED",
    "SCHEMA_POLICY_UNION",
    "SHEETS_ALL",
    "SHEETS_FIRST",
    "SORT_TYPE_DATE",
    "SORT_TYPE_NUMBER",
    "SORT_TYPE_TEXT",
    "TABULAR_COLUMN_MAPPING_PROFILE",
    "TABULAR_INSPECTION_VERSION",
    "TABULAR_MERGE_DEDUPE_KEEP",
    "TABULAR_MERGE_DEDUPE_MODES",
    "TABULAR_MERGE_INCOMPATIBLE_MODES",
    "TABULAR_MERGE_REPORT_VERSION",
    "TABULAR_MERGE_SCHEMA_POLICIES",
    "TABULAR_MERGE_SHEET_MODES",
    "TABULAR_MERGE_SORT_TYPES",
    "TABULAR_MERGE_SUPPORTED_EXTENSIONS",
    "TabularInspectOptions",
    "TabularMergeCancelled",
    "TabularMergeError",
    "TabularMergeLimits",
    "TabularMergeOptions",
    "TabularMergeResult",
    "TabularMergeSort",
    "TabularMergeSource",
    "display_header_name",
    "inspect_tabular_sources",
    "iter_csv_rows",
    "merge_tabular_sources",
    "normalize_header_name",
    "squash_header_name",
    "tabular_column_mapping_schema",
    "tabular_inspect_options_from_arguments",
    "tabular_mapping_from_profile",
    "tabular_merge_format_for_file_name",
    "tabular_merge_options_from_arguments",
]
