# functions_knowledge_graph_tabular.py
"""List and profile the tables of a tabular file for the knowledge graph.

This is the first pass of the design in docs/explanation/features/KNOWLEDGE_GRAPH_TABULAR.md.
It reads each table once, row by row, and keeps for every column its counts, a bounded set of
distinct values and a few samples. The column classification step reads that profile. Nothing
here calls a model, reads storage or decides what a column means.

Memory does not grow with the number of rows: a CSV is decoded from the file as it is read, and
everything kept per column has a fixed bound. The caller supplies a file on local disk.

Column kinds come from ``tabular_value_kind``, the reading every calculation applies, so the
graph and the tabular tools agree on what a column holds.
"""

import codecs
from collections import Counter
import csv
from dataclasses import dataclass
import hashlib
from itertools import islice
import math
import os
import struct
from xml.etree import ElementTree
import zipfile
import zlib

import xlrd
from xlrd.compdoc import CompDocError

from excel_workbook_reader import ExcelWorkbookReader, _unique_column_names
from functions_tabular_merge import (
    _CSV_SNIFF_BYTES, _cell_has_content, _detect_delimiter, _display_header, _excel_text,
)
from functions_tabular_transformations import tabular_value_kind


CSV_EXTENSIONS = ('.csv',)
WORKBOOK_EXTENSIONS = ('.xlsx', '.xlsm', '.xls')
CSV_TABLE_KEY = 'csv'

PROFILE_TOP_VALUES = 5
PROFILE_SAMPLES = 5
PROFILE_VALUE_CHARS = 120

_READ_BLOCK_BYTES = 1024 * 1024
_ROWS_PER_BATCH = 2000
_SAMPLED_ROWS = 32
# A longer value is remembered by its start and its hash, so one column of long text stays small.
_REMEMBERED_VALUE_CHARS = 256

_BYTE_ORDER_MARKS = (
    (codecs.BOM_UTF32_LE, 'utf-32'), (codecs.BOM_UTF32_BE, 'utf-32'),
    (codecs.BOM_UTF8, 'utf-8-sig'),
    (codecs.BOM_UTF16_LE, 'utf-16'), (codecs.BOM_UTF16_BE, 'utf-16'),
)
_WORKBOOK_ERRORS = (
    ValueError, KeyError, IndexError, AssertionError, EOFError, struct.error, zlib.error,
    zipfile.BadZipFile, ElementTree.ParseError, xlrd.XLRDError, CompDocError,
)

TABULAR_ERROR_CODES = frozenset({
    'unsupported_file_type', 'unreadable_csv', 'unreadable_workbook', 'empty_table',
    'ambiguous_header', 'too_many_columns', 'unknown_table', 'cancelled',
})


class KnowledgeGraphTabularError(Exception):
    """A table that cannot be read for the graph, with a stable code and a safe message."""

    def __init__(self, code, message):
        if code not in TABULAR_ERROR_CODES:
            raise ValueError(f'Unknown tabular error code: {code}')
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class KnowledgeGraphTabularLimits:
    """Bounds of one table's profile."""

    max_values_per_column: int = 2000
    max_columns_per_table: int = 256

    def __post_init__(self):
        for name in ('max_values_per_column', 'max_columns_per_table'):
            value = getattr(self, name)
            if type(value) is not int or value < 1:
                raise ValueError(f'{name} must be a positive integer.')


class KnowledgeGraphTabularSource:
    """One tabular file on local disk. Use it as a context manager; it keeps the file open.

    The caller has already authorized the document and downloaded it.
    """

    def __init__(self, document_id, file_name, path):
        self.document_id = document_id
        self.file_name = file_name
        self.path = path
        self.extension = os.path.splitext(file_name or '')[1].lower()
        if self.extension not in CSV_EXTENSIONS + WORKBOOK_EXTENSIONS:
            raise KnowledgeGraphTabularError(
                'unsupported_file_type', 'Only CSV, XLSX, XLSM and XLS files hold tables for the graph.')
        self._csv_format = None
        self._workbook = None
        self._workbook_tables = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    @property
    def is_csv(self):
        return self.extension in CSV_EXTENSIONS

    def close(self):
        if self._workbook is not None:
            self._workbook.close()
            self._workbook = None

    def csv_format(self):
        """The encoding and delimiter, decided once for the file."""
        if self._csv_format is None:
            encoding = _detect_csv_encoding(self.path)
            with open(self.path, encoding=encoding, newline='') as stream:
                self._csv_format = encoding, _detect_delimiter(stream.read(_CSV_SNIFF_BYTES))
        return self._csv_format

    def workbook(self):
        if self._workbook is None:
            try:
                self._workbook = ExcelWorkbookReader(self.path, extension=self.extension)
            except _WORKBOOK_ERRORS as exc:
                raise _unreadable_workbook() from exc
        return self._workbook

    def workbook_for_rows(self):
        """A reader that can still open every sheet.

        xlrd cannot load a sheet of the oldest XLS formats again once the reader released it, so
        each read of an XLS table opens the file anew. XLSX keeps one reader and its shared text.
        """
        if self.extension == '.xls':
            self.close()
        return self.workbook()

    def workbook_tables(self):
        """The workbook's table descriptors by id, in manifest order."""
        if self._workbook_tables is None:
            reader = self.workbook()
            try:
                manifest = reader.build_manifest()
            except _WORKBOOK_ERRORS as exc:
                raise _unreadable_workbook() from exc
            self._workbook_tables = {
                table['id']: {**table, 'sheet_state': sheet.get('state')}
                for sheet in manifest['sheets'] for table in sheet['tables']
            }
        return self._workbook_tables


def _unreadable_workbook():
    return KnowledgeGraphTabularError(
        'unreadable_workbook', 'The workbook is damaged, protected or larger than the reader supports.')


def _detect_csv_encoding(path):
    """The encoding a calculation reads the file in, decided without holding the file.

    A byte order mark decides. Otherwise it is UTF-8 when the whole file is valid UTF-8, then
    Windows-1252, then Latin-1, which reads anything.
    """
    with open(path, 'rb') as stream:
        head = stream.read(_CSV_SNIFF_BYTES)
        for mark, encoding in _BYTE_ORDER_MARKS:
            if head.startswith(mark):
                return encoding
        if b'\x00' in head:
            raise KnowledgeGraphTabularError('unreadable_csv', "The file doesn't look like a text CSV file.")
        decoders = {name: codecs.getincrementaldecoder(name)() for name in ('utf-8', 'cp1252')}
        block = head
        while decoders:
            for name, decoder in list(decoders.items()):
                try:
                    decoder.decode(block, final=not block)
                except UnicodeDecodeError:
                    del decoders[name]
            if not block:
                break
            block = stream.read(_READ_BLOCK_BYTES)
    return next(iter(decoders), 'latin-1')


def _csv_rows(source):
    """Yield the header cells, then every data row, as lists of text."""
    encoding, delimiter = source.csv_format()
    with open(source.path, encoding=encoding, newline='') as stream:
        reader = csv.reader(stream, delimiter=delimiter, quotechar='"', doublequote=True, strict=False)
        try:
            header = next((row for row in reader if any(map(_cell_has_content, row))), None)
            if header is None:
                raise KnowledgeGraphTabularError('empty_table', 'The file has no header row.')
            yield header
            yield from reader
        except csv.Error as exc:
            raise KnowledgeGraphTabularError(
                'unreadable_csv', f"The file couldn't be read as CSV near line {reader.line_num}.") from exc
        except UnicodeDecodeError as exc:
            raise KnowledgeGraphTabularError(
                'unreadable_csv', "The file has text that doesn't match its encoding.") from exc


def _csv_columns(header):
    cells = [_display_header(cell) for cell in header]
    while cells and not cells[-1]:
        cells.pop()
    return _unique_column_names(
        [cell or f'Column {position}' for position, cell in enumerate(cells, start=1)], 1)


def _workbook_cell(cell):
    """A cell's text as a calculation writes it, and what kept it from having one."""
    if cell['value_status'] == 'cache_missing':
        return '', 'unsaved_formula'
    if cell['value_status'] == 'error':
        return '', 'error'
    value = cell['value']
    if isinstance(value, str):
        if cell['value_type'] == 'date' and value.endswith('T00:00:00'):
            value = value[:-len('T00:00:00')]
        return value, None
    return _excel_text(value), None


def list_tabular_tables(source):
    """Every table of the file in file order, as JSON-ready records.

    A CSV file is one table, whose ``row_count`` is None until it is profiled. A workbook's
    tables come from its manifest: named tables, and the data blocks found on each sheet.
    """
    if source.is_csv:
        rows = _csv_rows(source)
        try:
            columns = _csv_columns(next(rows))
        finally:
            rows.close()
        return [{
            'table_key': CSV_TABLE_KEY, 'table_name': None, 'origin': 'file', 'sheet': None,
            'sheet_state': None, 'cell_range': None, 'header_row': None, 'header_status': 'inferred',
            'row_count': None, 'columns': columns,
        }]
    return [{
        'table_key': key, 'table_name': table['name'], 'origin': table['origin'],
        'sheet': table['sheet'], 'sheet_state': table['sheet_state'], 'cell_range': table['range'],
        'header_row': table['header_row'], 'header_status': table['header_status'],
        'row_count': table['row_count'], 'columns': [column['name'] for column in table['columns']],
    } for key, table in source.workbook_tables().items()]


def _value_hash(value):
    return hashlib.blake2b(value.encode('utf-8', 'surrogatepass'), digest_size=8).digest()


def _remembered(value):
    if len(value) <= _REMEMBERED_VALUE_CHARS:
        return value
    return f'{value[:_REMEMBERED_VALUE_CHARS]}\x00{_value_hash(value).hex()}'


def _shown(value):
    value = value.partition('\x00')[0]
    return value if len(value) <= PROFILE_VALUE_CHARS else value[:PROFILE_VALUE_CHARS] + '…'


class _DistinctEstimate:
    """A HyperLogLog count in 16 KB, with Ertl's estimator. Standard error is about 0.8%."""

    INDEX_BITS = 14
    REGISTERS = 1 << INDEX_BITS
    RANK_BITS = 64 - INDEX_BITS

    def __init__(self):
        self._registers = bytearray(self.REGISTERS)

    def add(self, value):
        number = int.from_bytes(_value_hash(value), 'big')
        index = number >> self.RANK_BITS
        rank = self.RANK_BITS - (number & ((1 << self.RANK_BITS) - 1)).bit_length() + 1
        if rank > self._registers[index]:
            self._registers[index] = rank

    def count(self):
        registers, counts = self.REGISTERS, Counter(self._registers)
        total = registers * self._tau(1 - counts[self.RANK_BITS + 1] / registers)
        for rank in range(self.RANK_BITS, 0, -1):
            total = 0.5 * (total + counts[rank])
        total += registers * self._sigma(counts[0] / registers)
        return round(registers * registers / (2 * math.log(2) * total))

    @staticmethod
    def _sigma(share):
        if share == 1:
            return math.inf
        weight, total, previous = 1.0, share, None
        while total != previous:
            share, previous = share * share, total
            total += share * weight
            weight += weight
        return total

    @staticmethod
    def _tau(share):
        if share in (0, 1):
            return 0.0
        weight, total, previous = 1.0, 1 - share, None
        while total != previous:
            share, previous, weight = math.sqrt(share), total, weight * 0.5
            total -= (1 - share) ** 2 * weight
        return total / 3


class _ColumnProfile:
    """What is kept of one column. Its size depends on the limits, not on the rows."""

    def __init__(self, name, position, max_values):
        self.name = name
        self.position = position
        self._max_values = max_values
        # The first max_values distinct values, each with its exact count over the whole table.
        self._values = {}
        self._estimate = None
        self._filled = 0
        self._characters = 0
        self._kinds = Counter()
        self.problems = Counter()

    def add(self, cells):
        for value, count in Counter(cells).items():
            if not _cell_has_content(value):
                continue
            self._filled += count
            self._characters += len(value) * count
            self._kinds[tabular_value_kind(value)] += count
            value = _remembered(value)
            if value in self._values:
                self._values[value] += count
            elif self._estimate is None and len(self._values) < self._max_values:
                self._values[value] = count
            else:
                if self._estimate is None:
                    self._estimate = _DistinctEstimate()
                    for known in self._values:
                        self._estimate.add(known)
                self._estimate.add(value)

    def result(self, sampled_cells):
        distinct = len(self._values)
        if self._estimate is not None:
            distinct = min(self._filled, max(distinct + 1, self._estimate.count()))
        filled_samples = [cell for cell in sampled_cells if _cell_has_content(cell)]
        shown = min(PROFILE_SAMPLES, len(filled_samples))
        top = sorted(self._values.items(), key=lambda item: -item[1])[:PROFILE_TOP_VALUES]
        return {
            'name': self.name,
            'position': self.position,
            'filled_count': self._filled,
            'distinct_count': distinct,
            'distinct_count_estimated': self._estimate is not None,
            'value_kinds': dict(sorted(self._kinds.items())),
            'mean_characters': round(self._characters / self._filled, 1) if self._filled else 0,
            'error_count': self.problems['error'],
            'unsaved_formula_count': self.problems['unsaved_formula'],
            'top_values': [[_shown(value), count] for value, count in top],
            'samples': [_shown(filled_samples[index * len(filled_samples) // shown]) for index in range(shown)],
        }


class _SampledRows:
    """Rows spread evenly over a table whose length is not known until its end."""

    def __init__(self):
        self.rows = []
        self._stride = 1

    def add(self, first_index, batch):
        offset = -first_index % self._stride
        while offset < len(batch):
            self.rows.append([_remembered(cell) for cell in batch[offset]])
            if len(self.rows) == 2 * _SAMPLED_ROWS:
                self.rows = self.rows[::2]
                self._stride *= 2
            offset += self._stride - (first_index + offset) % self._stride


def _csv_table_rows(source, width, counters):
    rows = _csv_rows(source)
    next(rows)
    for row in rows:
        if len(row) != width:
            if any(map(_cell_has_content, row[width:])):
                counters['rows_with_extra_values'] += 1
            row = row[:width] + [''] * (width - len(row))
        yield row


def _workbook_table_rows(source, table, columns):
    try:
        for _row_number, cells in source.workbook_for_rows().iter_table_rows(table):
            row = []
            for column, cell in zip(columns, cells):
                text, problem = _workbook_cell(cell)
                if problem:
                    column.problems[problem] += 1
                row.append(text)
            yield row
    except _WORKBOOK_ERRORS as exc:
        raise _unreadable_workbook() from exc


def profile_tabular_table(source, table, *, limits=None, cancel_requested=None):
    """Read one table completely and return its column profile, as a JSON-ready record.

    ``table`` is a record from ``list_tabular_tables``. Blank rows are skipped, as a calculation
    skips them. ``distinct_count`` is exact up to ``max_values_per_column`` and an estimate
    above it, which ``distinct_count_estimated`` says. ``top_values`` then ranks the values met
    first, each with its exact count.
    """
    limits = limits or KnowledgeGraphTabularLimits()
    key, names = table['table_key'], table['columns']
    if table['header_status'] == 'ambiguous':
        raise KnowledgeGraphTabularError('ambiguous_header', 'The table has no clear header row.')
    if len(names) > limits.max_columns_per_table:
        raise KnowledgeGraphTabularError(
            'too_many_columns',
            f'The table has {len(names)} columns, over the limit of {limits.max_columns_per_table}.')
    columns = [
        _ColumnProfile(name, position, limits.max_values_per_column)
        for position, name in enumerate(names, start=1)
    ]
    counters = Counter()
    if source.is_csv and key == CSV_TABLE_KEY:
        rows = _csv_table_rows(source, len(names), counters)
    elif not source.is_csv and key in source.workbook_tables():
        rows = _workbook_table_rows(source, source.workbook_tables()[key], columns)
    else:
        raise KnowledgeGraphTabularError('unknown_table', 'The file has no such table.')

    row_count, sampled = 0, _SampledRows()
    filled_rows = (row for row in rows if any(map(_cell_has_content, row)))
    while batch := list(islice(filled_rows, _ROWS_PER_BATCH)):
        if cancel_requested is not None and cancel_requested():
            raise KnowledgeGraphTabularError('cancelled', 'Reading the table was cancelled.')
        for column, cells in zip(columns, zip(*batch)):
            column.add(cells)
        sampled.add(row_count, batch)
        row_count += len(batch)
    return {
        'table_key': key,
        'table_name': table['table_name'],
        'sheet': table['sheet'],
        'row_count': row_count,
        'rows_with_extra_values': counters['rows_with_extra_values'],
        'columns': [
            column.result([row[index] for row in sampled.rows]) for index, column in enumerate(columns)
        ],
    }


__all__ = [
    'KnowledgeGraphTabularError',
    'KnowledgeGraphTabularLimits',
    'KnowledgeGraphTabularSource',
    'TABULAR_ERROR_CODES',
    'list_tabular_tables',
    'profile_tabular_table',
]
