# functions_knowledge_graph_records.py
"""JSON, XML and YAML files as tables of records, for the knowledge graph.

These files say how their content is structured, so nobody has to guess at it. Every array of
objects, and every XML element that repeats under one parent, is a table whose rows are the
records. What a record holds directly, or in single objects inside it, are its columns. Records
inside records are a table of their own that knows its parent table. The file itself is a table of
one row, which is all there is to a configuration file.

The tables then go through the two passes of a spreadsheet (``functions_knowledge_graph_tabular``)
with the same limits, and the model says what each column holds. Nothing here reads storage or
calls a model.

Every value knows which indexed chunk of the file holds it, so what the graph says cites the
passage a reader can open.
"""

import bisect
import json
import xml.parsers.expat
from itertools import islice

import yaml

from functions_knowledge_graph_tabular import MultiValue


FORMATS = {'.json': 'json', '.xml': 'xml', '.yaml': 'yaml', '.yml': 'yaml'}

# A file is parsed in memory, so its size and the number of its values are bounded. YAML aliases
# can name one value many times over; each time counts.
MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_VALUES = 1_000_000
MAX_DEPTH = 100

KEY_COLUMN = '(key)'
VALUE_COLUMN = '(value)'
TEXT_COLUMN = '#text'

_ROWS_PER_BATCH = 2000
_YAML_LOADER = getattr(yaml, 'CSafeLoader', yaml.SafeLoader)
_YAML_NULL, _YAML_MERGE = 'tag:yaml.org,2002:null', 'tag:yaml.org,2002:merge'


class KnowledgeGraphRecordsError(Exception):
    """The file cannot be read as records. ``code`` is ``too_large`` or ``not_parsed``."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# One shape for the three formats
# ---------------------------------------------------------------------------

class _Scalar:
    """One value: its text and the first and last chunk that hold it."""

    __slots__ = ('text', 'first', 'last')

    def __init__(self, text, first, last):
        self.text, self.first, self.last = text, first, last


class _Items(list):
    """The items of an array, or the XML elements of one name under one parent."""

    namespace = None


class _Budget:
    """Counts values and depth while a file is read."""

    def __init__(self):
        self._left = MAX_VALUES

    def take(self, depth):
        self._left -= 1
        if self._left < 0:
            raise KnowledgeGraphRecordsError('too_large')
        if depth > MAX_DEPTH:
            raise KnowledgeGraphRecordsError('not_parsed')


class _ChunkPositions:
    """Finds the chunk that holds a position of the text.

    The upload cut the text into consecutive slices without changing it, except for blank space
    at their ends, so each is found by looking for it after the one before.
    """

    def __init__(self, text, text_units):
        self._starts, self._units, cursor = [], [], 0
        for number, unit in enumerate(text_units):
            start = text.find(unit['text'].strip(), cursor)
            if start >= 0:
                self._starts.append(start)
                self._units.append(number)
                cursor = start + len(unit['text'].strip())

    def unit(self, position):
        found = bisect.bisect_right(self._starts, position) - 1
        return self._units[found] if found >= 0 else 0


# --- JSON ---------------------------------------------------------------------------------

def _json_leaf_units(text_units):
    """``{key path: chunk number}``. Each chunk carries the whole path of every value in it, with
    the positions of an array as keys."""
    units = {}
    for number, unit in enumerate(text_units):
        try:
            content = json.loads(unit['text'])
        except ValueError:
            continue
        waiting = [((), content)]
        while waiting:
            path, value = waiting.pop()
            if isinstance(value, (dict, list)) and value:
                pairs = value.items() if isinstance(value, dict) else enumerate(value)
                waiting.extend(((*path, str(key)), child) for key, child in pairs)
            else:
                units.setdefault(hash(path), number)
    return units


def _parse_json(text, text_units):
    def convert(value, path, depth):
        budget.take(depth)
        if isinstance(value, dict):
            return {key: convert(child, (*path, key), depth + 1) for key, child in value.items()}
        if isinstance(value, list):
            return _Items(convert(child, (*path, str(index)), depth + 1) for index, child in enumerate(value))
        unit = units.get(hash(path), 0)
        shown = '' if value is None else str(value).lower() if isinstance(value, bool) else value
        return _Scalar(shown, unit, unit)

    # Numbers keep the text they are written with.
    content = json.loads(text, parse_int=str, parse_float=str, parse_constant=str)
    units, budget = _json_leaf_units(text_units), _Budget()
    return convert(content, (), 0)


# --- YAML ---------------------------------------------------------------------------------

def _parse_yaml(text, text_units):
    positions, budget = _ChunkPositions(text, text_units), _Budget()

    def pairs(node, depth):
        """The entries of a mapping, with those it takes over from others by ``<<`` behind its own."""
        merged = []
        for key, value in node.value:
            if key.tag == _YAML_MERGE:
                sources = value.value if isinstance(value, yaml.SequenceNode) else [value]
                for source in sources:
                    if isinstance(source, yaml.MappingNode):
                        budget.take(depth + 1)
                        merged.extend(pairs(source, depth + 1))
            else:
                yield (key.value if isinstance(key, yaml.ScalarNode) else '(complex key)'), value
        yield from merged

    def convert(node, depth):
        budget.take(depth)
        if isinstance(node, yaml.MappingNode):
            result = {}
            for key, value in pairs(node, depth):
                if key not in result:
                    result[key] = convert(value, depth + 1)
            return result
        if isinstance(node, yaml.SequenceNode):
            return _Items(convert(child, depth + 1) for child in node.value)
        first = positions.unit(node.start_mark.index)
        last = positions.unit(max(node.start_mark.index, node.end_mark.index - 1))
        return _Scalar('' if node.tag == _YAML_NULL else node.value, first, last)

    documents = [convert(node, 0) for node in yaml.compose_all(text, Loader=_YAML_LOADER) if node is not None]
    return documents[0] if len(documents) == 1 else _Items(documents)


# --- XML ----------------------------------------------------------------------------------

class _Element:
    __slots__ = ('name', 'namespace', 'attributes', 'children', 'content', 'start', 'end')

    def __init__(self, name, attributes, start):
        self.namespace, _, self.name = name.rpartition(' ')
        self.attributes, self.children, self.start, self.end = attributes, [], start, start
        # The texts and children in reading order.
        self.content = []


def _read_elements(data):
    """The root element. Entities are refused: they can multiply without end or name other files."""
    budget, root, open_elements = _Budget(), [], []
    parser = xml.parsers.expat.ParserCreate(encoding='utf-8', namespace_separator=' ')
    parser.buffer_text = True

    def start(name, attributes):
        budget.take(len(open_elements))
        for _attribute in attributes:
            budget.take(0)
        element = _Element(name, attributes, parser.CurrentByteIndex)
        (open_elements[-1].children if open_elements else root).append(element)
        if open_elements:
            open_elements[-1].content.append(element)
        open_elements.append(element)

    def end(_name):
        open_elements.pop().end = parser.CurrentByteIndex

    def characters(text):
        open_elements[-1].content.append(text)

    def refuse(*_arguments):
        raise KnowledgeGraphRecordsError('not_parsed')

    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler, parser.EntityDeclHandler = characters, refuse
    parser.Parse(data, True)
    return root[0]


def _is_mixed(element):
    return bool(element.children) and any(isinstance(part, str) and part.strip() for part in element.content)


def _parse_xml(text, text_units):
    data = text.encode('utf-8')
    root = _read_elements(data)
    # Positions are counted in bytes here, so the chunks are placed in the bytes too.
    positions = _ChunkPositions(data, [{'text': unit['text'].encode('utf-8')} for unit in text_units])

    # An element that repeats under one parent anywhere is a record everywhere it is found.
    repeating, waiting = set(), [((root.name,), root)]
    while waiting:
        path, element = waiting.pop()
        seen = set()
        for child in element.children:
            child_path = (*path, child.name)
            if child.name in seen:
                repeating.add(child_path)
            seen.add(child.name)
            waiting.append((child_path, child))

    def scalar(value, element):
        return _Scalar(value, positions.unit(element.start), positions.unit(element.end))

    def whole_text(element):
        parts = [part if isinstance(part, str) else whole_text(part) for part in element.content]
        return ' '.join(''.join(parts).split())

    def convert(element, path):
        inside = {f'@{name.rpartition(" ")[2]}': scalar(value, element) for name, value in element.attributes.items()}
        if not element.children or _is_mixed(element):
            shown = whole_text(element)
            if not inside:
                return scalar(shown, element)
            if shown:
                inside[TEXT_COLUMN] = scalar(shown, element)
            return inside
        for child in element.children:
            child_path = (*path, child.name)
            value = convert(child, child_path)
            if child_path in repeating:
                items = inside.setdefault(child.name, _Items())
                items.namespace = items.namespace or child.namespace or None
                items.append(value)
            else:
                inside[child.name] = value
        return inside

    return root.name, convert(root, (root.name,))


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------

class _RecordTable:
    def __init__(self, path, name, parent, namespace=None):
        self.path, self.name, self.parent, self.namespace = path, name, parent, namespace
        self.columns, self.rows = {}, []

    def put(self, row, column, scalar):
        row.setdefault(self.columns.setdefault(column, len(self.columns)), []).append(scalar)


def _is_record_map(value):
    """Whether an object holds records by key, like the services of a compose file: at least two
    values, all of them objects, that have a key in common."""
    records = list(value.values())
    return (
        len(records) >= 2 and all(isinstance(record, dict) and record for record in records)
        and bool(set.intersection(*(set(record) for record in records)))
    )


class _Tables:
    """Turns the parsed file into tables, in the order they are met."""

    def __init__(self, is_xml):
        self._xml, self.by_path = is_xml, {}

    def _child(self, path, key):
        if self._xml:
            return f'{path}/{key}'
        return f'{path}.{key}' if key.replace('_', '').replace('-', '').isalnum() else f'{path}[{json.dumps(key)}]'

    def _items(self, path):
        return path if self._xml else f'{path}[*]'

    def _record(self, path, keys, parent, value, key=None, namespace=None):
        table = self.by_path.get(path)
        if table is None:
            table = self.by_path[path] = _RecordTable(path, '.'.join(keys) or None, parent, namespace)
        row = {}
        if key is not None:
            first = next(iter(self._scalars(value)), None)
            unit = first.first if first else 0
            table.put(row, KEY_COLUMN, _Scalar(key, unit, unit))
        if isinstance(value, dict):
            self._fill(table, row, value, '', path, keys)
        else:
            table.put(row, VALUE_COLUMN, value)
        table.rows.append(row)

    def _scalars(self, value):
        if isinstance(value, _Scalar):
            yield value
        else:
            for child in value.values() if isinstance(value, dict) else value:
                yield from self._scalars(child)

    def _fill(self, table, row, value, prefix, path, keys):
        for key, child in value.items():
            column, child_path, child_keys = f'{prefix}{key}', self._child(path, key), (*keys, key)
            if isinstance(child, _Scalar):
                table.put(row, column, child)
            elif isinstance(child, dict):
                if not self._xml and _is_record_map(child):
                    self._map(child, child_path, child_keys, table.path)
                else:
                    self._fill(table, row, child, f'{column}.', child_path, child_keys)
            else:
                self._list(table, row, column, child, self._items(child_path), child_keys)

    def _map(self, value, path, keys, parent):
        for key, record in value.items():
            self._record(f'{path}.*', keys, parent, record, key=key)

    def _list(self, table, row, column, items, path, keys):
        """The records of an array are rows of their own table; its plain values stay in the row."""
        for item in items:
            if isinstance(item, _Scalar):
                table.put(row, column, item)
            elif isinstance(item, dict):
                self._record(path, keys, table.path, item, namespace=items.namespace)
            else:
                self._list(table, row, column, item, self._items(path), keys)

    def read(self, content):
        root = '$'
        if self._xml:
            name, content = content
            self._record(f'/{name}', (), None, content)
        elif isinstance(content, _Items):
            waiting = [(self._items(root), content)]
            while waiting:
                path, items = waiting.pop()
                for item in items:
                    if isinstance(item, _Items):
                        waiting.append((self._items(path), item))
                    else:
                        self._record(path, (), None, item)
        elif isinstance(content, dict) and _is_record_map(content):
            self._map(content, root, (), None)
        else:
            self._record(root, (), None, content)
        return self._with_columns()

    def _with_columns(self):
        """Leave out tables that hold nothing but other tables, and connect those to the next one up."""
        def nearest(path):
            while path is not None and not self.by_path[path].columns:
                path = self.by_path[path].parent
            return path

        tables = [table for table in self.by_path.values() if table.columns]
        for table in tables:
            table.parent = nearest(table.parent)
        return {table.path: table for table in tables}


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------

def _cell(scalars):
    values = [scalar.text for scalar in scalars if scalar.text.strip()] if scalars else []
    return MultiValue(values) if len(values) > 1 else values[0] if values else ''


class KnowledgeGraphRecordSource:
    """One JSON, XML or YAML file on local disk, read as tables. It takes the place of a
    ``KnowledgeGraphTabularSource`` in the two passes over a file.

    ``text_units`` are the file's indexed chunks, in order.
    """

    is_csv, is_records = False, True

    def __init__(self, document_id, extension, path, text_units):
        self.document_id, self.extension, self.format = document_id, extension, FORMATS[extension]
        self._units = text_units
        self._tables = self._read(path)
        self._found = {}

    def _read(self, path):
        try:
            # The upload read the file this way, and the chunks are slices of what it read.
            with open(path, encoding='utf-8') as stream:
                text = stream.read()
            content = {'json': _parse_json, 'xml': _parse_xml, 'yaml': _parse_yaml}[self.format](text, self._units)
        except (ValueError, RecursionError, yaml.YAMLError, xml.parsers.expat.ExpatError) as error:
            raise KnowledgeGraphRecordsError('not_parsed') from error
        return _Tables(self.format == 'xml').read(content)

    def list_tables(self):
        return [{
            'table_key': table.path, 'table_name': table.name, 'origin': 'file', 'sheet': None, 'sheet_state': None,
            'cell_range': None, 'header_row': None, 'header_status': 'inferred', 'row_count': len(table.rows),
            'columns': list(table.columns), 'format': self.format, 'path': table.path,
            'parent_table_key': table.parent, 'namespace': table.namespace,
        } for table in self._tables.values()]

    def batches(self, table_key):
        """The rows of a table as lists of cells, a few thousand at a time."""
        table = self._tables[table_key]
        width, rows = range(len(table.columns)), iter(table.rows)
        while batch := list(islice(rows, _ROWS_PER_BATCH)):
            yield [[_cell(row.get(index)) for index in width] for row in batch]

    def _chunk(self, number):
        unit = self._units[number]
        return {'chunk_id': unit['chunk_id'], 'page_number': unit.get('page_number')}

    def table_chunk(self, table_key):
        """The chunk where a table starts, or where the file does for a table that is not there."""
        table = self._tables.get(table_key)
        first = next((scalars[0].first for row in table.rows for scalars in row.values()), 0) if table else 0
        return self._chunk(first)

    def value_chunk(self, table_key, column, value, target_column=None, target_value=None):
        """The chunk that holds a value, or a pair of values, for the first time in its table."""
        wanted = (table_key, column, target_column)
        if wanted not in self._found:
            table, found = self._tables[table_key], {}
            source, target = table.columns[column], table.columns.get(target_column)
            for row in table.rows:
                others = [scalar.text for scalar in row.get(target, ())] if target_column is not None else [None]
                for scalar in row.get(source, ()):
                    for other in others:
                        found.setdefault((scalar.text, other), scalar.first)
            self._found[wanted] = found
        return self._chunk(self._found[wanted].get((value, target_value), 0))

    def text_unit_numbers(self, table_key, columns):
        """The numbers of the chunks that hold any value of these columns."""
        table = self._tables[table_key]
        indexes, numbers = [table.columns[column] for column in columns], set()
        for row in table.rows:
            for index in indexes:
                for scalar in row.get(index, ()):
                    if scalar.text.strip():
                        numbers.update(range(scalar.first, scalar.last + 1))
        return numbers


__all__ = [
    'FORMATS', 'KnowledgeGraphRecordSource', 'KnowledgeGraphRecordsError', 'MAX_FILE_BYTES',
]
