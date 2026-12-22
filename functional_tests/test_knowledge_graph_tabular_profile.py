#!/usr/bin/env python3
# test_knowledge_graph_tabular_profile.py
"""
Functional test for the knowledge graph's tabular profile pass.
Version: 1.0.345
Implemented in: 1.0.345

This test ensures that a tabular file's tables are listed and profiled as the graph's column
classification needs them: every row is read, exact counts hold up to the value limit and are
marked as estimates above it, text encodings and delimiters match what a calculation reads, and
memory does not grow with the number of rows.
"""

import csv
import json
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook
from openpyxl.worksheet.table import Table

APP = Path(__file__).resolve().parents[1] / 'application' / 'single_app'
FIXTURES = Path(__file__).resolve().parent / 'fixtures' / 'orchestration_run22_tre10'
sys.path.insert(0, str(APP))

from functions_knowledge_graph_tabular import (  # noqa: E402
    KnowledgeGraphTabularError,
    KnowledgeGraphTabularLimits,
    KnowledgeGraphTabularSource,
    _DistinctEstimate,
    list_tabular_tables,
    profile_tabular_table,
)
from functions_tabular_merge import TabularMergeSource, read_tabular_source_records  # noqa: E402


def _profile_all(path, **options):
    with KnowledgeGraphTabularSource('doc-1', path.name, str(path)) as source:
        return [profile_tabular_table(source, table, **options) for table in list_tabular_tables(source)]


def _columns(profile):
    return {column['name']: column for column in profile['columns']}


def _write_csv(path, rows, *, encoding='utf-8', delimiter=','):
    with open(path, 'w', encoding=encoding, newline='') as stream:
        csv.writer(stream, delimiter=delimiter).writerows(rows)
    return path


def _error_code(action):
    with pytest.raises(KnowledgeGraphTabularError) as raised:
        action()
    return raised.value.code


def test_csv_profile_describes_every_column():
    """All 17 ledger columns are profiled, not the 12 the schema summary shows."""
    path = FIXTURES / 'ledger.csv'
    [profile] = _profile_all(path)
    columns = _columns(profile)
    assert profile['row_count'] == 24
    assert len(columns) == 17
    assert columns['posting_id']['distinct_count'] == 24
    assert columns['vendor_ref']['distinct_count'] == 10
    assert columns['vendor_ref']['distinct_count_estimated'] is False
    assert columns['vendor_ref']['top_values'][0] == ['N7-VA', 5]
    assert columns['posted_usd']['value_kinds'] == {'numeric_text': 24}
    assert columns['posting_date']['value_kinds'] == {'date_text': 24}
    assert columns['exercise']['distinct_count'] == 1
    assert len(columns['vendor_name']['samples']) == 5
    json.dumps(profile)


@pytest.mark.parametrize('encoding, delimiter', [
    ('utf-8', ','), ('utf-8-sig', ';'), ('utf-16', '\t'), ('cp1252', '|'), ('utf-32', ','),
])
def test_csv_text_matches_what_a_calculation_reads(tmp_path, encoding, delimiter):
    """The graph points a calculation at a value, so both must read the same text."""
    rows = [['Name', '  Unit  price '], ['Café Zoë', '1,5'], ['', ''], ['Line\nbreak', '"2"']]
    path = _write_csv(tmp_path / 'people.csv', rows, encoding=encoding, delimiter=delimiter)
    [profile] = _profile_all(path)
    with read_tabular_source_records(TabularMergeSource('doc-1', path.name, path.read_bytes)) as (names, records, _):
        records = [record for _number, record in records]
    assert [column['name'] for column in profile['columns']] == list(names)
    assert profile['row_count'] == len(records) == 2
    for name in names:
        assert _columns(profile)[name]['samples'] == [record[name] for record in records]


def test_late_non_utf8_byte_still_decides_the_encoding(tmp_path):
    """The whole file decides the encoding, not its start."""
    path = tmp_path / 'late.csv'
    path.write_bytes(b'name\n' + b'plain\n' * 400_000 + 'Zoë\n'.encode('cp1252'))
    [profile] = _profile_all(path)
    assert ['Zoë', 1] in _columns(profile)['name']['top_values']


def test_uneven_rows_and_headers(tmp_path):
    path = tmp_path / 'uneven.csv'
    path.write_text('id,,id,\n1,a\n2,b,c,,extra\n\n', encoding='utf-8')
    [profile] = _profile_all(path)
    assert [column['name'] for column in profile['columns']] == ['id [A]', 'Column 2', 'id [C]']
    assert profile['row_count'] == 2
    assert profile['rows_with_extra_values'] == 1
    assert [column['filled_count'] for column in profile['columns']] == [2, 2, 1]


def test_values_above_the_limit_are_estimated_and_say_so(tmp_path):
    rows = [['code', 'site']] + [[f'C{index}', f'S{index % 7}'] for index in range(50_000)]
    rows += [['C3', 'S0']] * 10
    path = _write_csv(tmp_path / 'codes.csv', rows)
    [profile] = _profile_all(path, limits=KnowledgeGraphTabularLimits(max_values_per_column=100))
    code, site = profile['columns']
    assert code['distinct_count_estimated'] is True
    assert abs(code['distinct_count'] - 50_000) < 50_000 * 0.04
    assert code['top_values'][0] == ['C3', 11]
    assert (site['distinct_count'], site['distinct_count_estimated']) == (7, False)


def test_the_limit_itself_is_still_exact(tmp_path):
    path = _write_csv(tmp_path / 'edge.csv', [['code']] + [[f'C{index % 100}'] for index in range(500)])
    exact = _profile_all(path, limits=KnowledgeGraphTabularLimits(max_values_per_column=100))[0]['columns'][0]
    assert (exact['distinct_count'], exact['distinct_count_estimated']) == (100, False)
    over = _profile_all(path, limits=KnowledgeGraphTabularLimits(max_values_per_column=99))[0]['columns'][0]
    assert over['distinct_count_estimated'] is True and over['distinct_count'] >= 100


@pytest.mark.parametrize('actual', [10, 1_000, 40_000, 200_000])
def test_estimator_error_stays_small(actual):
    estimate = _DistinctEstimate()
    for index in range(actual):
        estimate.add(f'value {index}')
    assert abs(estimate.count() - actual) <= max(1, actual * 0.04)


def test_long_values_stay_distinct_and_are_shortened(tmp_path):
    path = _write_csv(tmp_path / 'notes.csv', [['note'], ['x' * 5000 + 'a'], ['x' * 5000 + 'b']])
    column = _profile_all(path)[0]['columns'][0]
    assert column['distinct_count'] == 2
    assert column['mean_characters'] == 5001
    assert all(len(value) == 121 and value.endswith('…') for value in column['samples'])


def test_workbook_tables_are_listed_and_profiled(tmp_path):
    """Two tables on one sheet, a named table and a second sheet are separate tables."""
    book = Workbook()
    sheet = book.active
    sheet.title = 'Orders'
    for row in (['Order', 'Site', 'Amount'], ['A1', 'North', 10], ['A2', 'South', 2.5], ['A3', 'North', None]):
        sheet.append(row)
    sheet.add_table(Table(displayName='OrderList', ref='A1:C4'))
    for index, row in enumerate((['Site', 'Open', 'Since'], ['North', True, '2026-01-02'], ['South', False, '2026-02-03'])):
        for offset, value in enumerate(row):
            sheet.cell(row=9 + index, column=1 + offset, value=value)
    staff = book.create_sheet('Staff')
    for row in (['Name', 'Total'], ['Ana', '=1+1'], ['Ben', '=2+2']):
        staff.append(row)
    path = tmp_path / 'book.xlsx'
    book.save(path)

    with KnowledgeGraphTabularSource('doc-1', path.name, str(path)) as source:
        tables = list_tabular_tables(source)
        profiles = [profile_tabular_table(source, table) for table in tables]
    assert [(table['sheet'], table['origin'], table['cell_range']) for table in tables] == [
        ('Orders', 'named', 'A1:C4'), ('Orders', 'inferred', 'A9:C11'), ('Staff', 'inferred', 'A1:B3')]
    assert tables[0]['table_name'] == 'OrderList'
    json.dumps(tables)
    orders, sites, people = profiles
    assert orders['row_count'] == 3
    assert _columns(orders)['Amount']['samples'] == ['10', '2.5']
    assert _columns(orders)['Site']['top_values'] == [['North', 2], ['South', 1]]
    assert _columns(sites)['Open']['samples'] == ['TRUE', 'FALSE']
    assert _columns(people)['Total']['unsaved_formula_count'] == 2
    assert _columns(people)['Total']['filled_count'] == 0


def test_legacy_xls_is_profiled(tmp_path):
    """A small hand-built BIFF2 sheet: one text header and two numbers."""
    def record(kind, body):
        return struct.pack('<HH', kind, len(body)) + body

    def label(row, text):
        return record(0x04, struct.pack('<HH3xB', row, 0, len(text)) + text.encode('ascii'))

    def number(row, value):
        return record(0x03, struct.pack('<HH3xd', row, 0, value))

    path = tmp_path / 'legacy.xls'
    path.write_bytes(
        record(0x09, struct.pack('<HH', 2, 0x10)) + label(0, 'Amount') + number(1, 5.0) + number(2, 7.5)
        + record(0x0A, b''))
    [profile] = _profile_all(path)
    assert profile['row_count'] == 2
    assert _columns(profile)['Amount']['samples'] == ['5', '7.5']


def test_failures_have_closed_codes(tmp_path):
    empty = tmp_path / 'empty.csv'
    empty.write_text('\n , \n', encoding='utf-8')
    assert _error_code(lambda: _profile_all(empty)) == 'empty_table'
    binary = tmp_path / 'binary.csv'
    binary.write_bytes(b'a,b\n\x00\x01')
    assert _error_code(lambda: _profile_all(binary)) == 'unreadable_csv'
    broken = tmp_path / 'broken.csv'
    broken.write_text('a,b\n1,"never closed ' + 'x' * 200_000, encoding='utf-8')
    assert _error_code(lambda: _profile_all(broken)) == 'unreadable_csv'
    for name in ('broken.xlsx', 'broken.xls'):
        path = tmp_path / name
        path.write_bytes(b'not a workbook')
        assert _error_code(lambda path=path: _profile_all(path)) == 'unreadable_workbook'
    hollow = tmp_path / 'hollow.xlsx'
    with zipfile.ZipFile(hollow, 'w') as archive:
        archive.writestr('note.txt', 'no workbook here')
    assert _error_code(lambda: _profile_all(hollow)) == 'unreadable_workbook'
    assert _error_code(lambda: KnowledgeGraphTabularSource('doc-1', 'a.docx', 'a.docx')) == 'unsupported_file_type'

    ledger = FIXTURES / 'ledger.csv'
    narrow = KnowledgeGraphTabularLimits(max_columns_per_table=5)
    assert _error_code(lambda: _profile_all(ledger, limits=narrow)) == 'too_many_columns'
    assert _error_code(lambda: _profile_all(ledger, cancel_requested=lambda: True)) == 'cancelled'
    with KnowledgeGraphTabularSource('doc-1', ledger.name, str(ledger)) as source:
        [table] = list_tabular_tables(source)
        assert _error_code(lambda: profile_tabular_table(source, {**table, 'table_key': 'other'})) == 'unknown_table'
        ambiguous = {**table, 'header_status': 'ambiguous'}
        assert _error_code(lambda: profile_tabular_table(source, ambiguous)) == 'ambiguous_header'


_PEAK_SCRIPT = '''
import sys, tracemalloc
sys.path.insert(0, sys.argv[1])
from functions_knowledge_graph_tabular import (
    KnowledgeGraphTabularSource, list_tabular_tables, profile_tabular_table)
tracemalloc.start()
with KnowledgeGraphTabularSource('doc-1', 'big.csv', sys.argv[2]) as source:
    [table] = list_tabular_tables(source)
    profile = profile_tabular_table(source, table)
print(profile['row_count'], tracemalloc.get_traced_memory()[1])
'''


def _peak_bytes(path):
    done = subprocess.run(
        [sys.executable, '-c', _PEAK_SCRIPT, str(APP), str(path)], capture_output=True, text=True, check=True)
    rows, peak = done.stdout.split()[-2:]
    return int(rows), int(peak)


def test_memory_does_not_grow_with_rows(tmp_path):
    """Four times the rows must not cost more memory, and never the size of the file."""
    peaks = {}
    for count in (25_000, 100_000):
        path = tmp_path / f'rows_{count}.csv'
        _write_csv(path, [['id', 'site', 'note']] + [
            [f'ORD-{index:08d}', f'Site {index % 25}', f'note {index} ' + 'padding ' * 12] for index in range(count)])
        rows, peaks[count] = _peak_bytes(path)
        assert rows == count
        file_bytes = path.stat().st_size
    assert peaks[100_000] < peaks[25_000] * 1.25, peaks
    assert peaks[100_000] < file_bytes, (peaks, file_bytes)


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
