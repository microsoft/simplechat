# functions_tabular_csv_query.py
"""Shared bounded CSV query evaluation for foreground tools and durable exports."""

import ast
import io
import os
import tokenize

import pandas


TABULAR_CSV_ENCODINGS = ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1')


def read_tabular_csv(source, **read_options):
    """Read a CSV after resolving UTF-8 and common ANSI encodings."""
    if isinstance(source, (str, os.PathLike)):
        with open(source, 'rb') as source_file:
            source_bytes = source_file.read()
    elif hasattr(source, 'read'):
        current_position = source.tell() if hasattr(source, 'tell') else None
        if hasattr(source, 'seek'):
            source.seek(0)
        source_value = source.read()
        if current_position is not None and hasattr(source, 'seek'):
            source.seek(current_position)
        source_bytes = source_value.encode('utf-8') if isinstance(source_value, str) else source_value
    else:
        source_bytes = source

    if not isinstance(source_bytes, bytes):
        raise TypeError('CSV source must be a path, byte stream, or bytes')

    for encoding in TABULAR_CSV_ENCODINGS:
        try:
            decoded_csv = source_bytes.decode(encoding)
            return pandas.read_csv(io.StringIO(decoded_csv), **read_options)
        except UnicodeDecodeError:
            continue

    raise UnicodeDecodeError(
        'tabular_csv',
        source_bytes,
        0,
        len(source_bytes),
        'Unable to decode CSV using supported encodings',
    )


TABULAR_ROW_LOCAL_QUERY_AST_NODES = (
    ast.Expression,
    ast.BoolOp,
    ast.BinOp,
    ast.UnaryOp,
    ast.Compare,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Set,
    ast.And,
    ast.Or,
    ast.Not,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.Is,
    ast.IsNot,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.BitAnd,
    ast.BitOr,
    ast.BitXor,
    ast.USub,
    ast.UAdd,
    ast.Invert,
    ast.Call,
    ast.Attribute,
    ast.keyword,
)

TABULAR_ROW_LOCAL_STRING_ATTRIBUTES = {
    'astype',
    'contains',
    'endswith',
    'lower',
    'startswith',
    'str',
}


def _is_row_local_string_cast(call_node):
    """Return True for a column-level astype('str') call."""
    return bool(
        isinstance(call_node, ast.Call)
        and isinstance(call_node.func, ast.Attribute)
        and call_node.func.attr == 'astype'
        and isinstance(call_node.func.value, ast.Name)
        and len(call_node.args) == 1
        and isinstance(call_node.args[0], ast.Constant)
        and call_node.args[0].value == 'str'
        and not call_node.keywords
    )


def _is_row_local_lower_call(call_node):
    """Return True for an allowlisted column string lower() call."""
    if not (
        isinstance(call_node, ast.Call)
        and isinstance(call_node.func, ast.Attribute)
        and call_node.func.attr == 'lower'
        and not call_node.args
        and not call_node.keywords
    ):
        return False

    string_accessor = call_node.func.value
    return bool(
        isinstance(string_accessor, ast.Attribute)
        and string_accessor.attr == 'str'
        and _is_row_local_string_cast(string_accessor.value)
    )


def _is_row_local_string_accessor(attribute_node, allow_lower=False):
    """Return True for .str on an allowlisted cast or lower() result."""
    if not isinstance(attribute_node, ast.Attribute) or attribute_node.attr != 'str':
        return False
    if _is_row_local_string_cast(attribute_node.value):
        return True
    return bool(allow_lower and _is_row_local_lower_call(attribute_node.value))


def _has_exact_false_keywords(call_node, expected_names):
    """Return True when a call has exactly the required False keyword arguments."""
    keyword_values = {
        keyword.arg: keyword.value
        for keyword in call_node.keywords
        if keyword.arg
    }
    return bool(
        set(keyword_values) == set(expected_names)
        and all(
            isinstance(keyword_values[name], ast.Constant)
            and keyword_values[name].value is False
            for name in expected_names
        )
    )


def _is_row_local_string_match_call(call_node):
    """Return True for a generated literal string match on one column."""
    if not (
        isinstance(call_node, ast.Call)
        and isinstance(call_node.func, ast.Attribute)
        and call_node.func.attr in {'contains', 'startswith', 'endswith'}
        and len(call_node.args) == 1
        and isinstance(call_node.args[0], ast.Constant)
        and isinstance(call_node.args[0].value, str)
    ):
        return False

    method_name = call_node.func.attr
    if method_name == 'contains':
        return bool(
            _is_row_local_string_accessor(call_node.func.value)
            and _has_exact_false_keywords(call_node, {'case', 'regex', 'na'})
        )
    return bool(
        _is_row_local_string_accessor(call_node.func.value, allow_lower=True)
        and _has_exact_false_keywords(call_node, {'na'})
    )


def _is_supported_row_local_call(call_node):
    """Return True only for generated, side-effect-free per-column string calls."""
    return bool(
        _is_row_local_string_cast(call_node)
        or _is_row_local_lower_call(call_node)
        or _is_row_local_string_match_call(call_node)
    )


def _replace_backtick_column_references(expression, names=None):
    """Replace pandas backtick column labels with parseable placeholder names.

    ``names``, when given, is a list that receives each label in placeholder order.
    """
    output = []
    placeholder_index = 0
    character_index = 0
    active_quote = None
    escaped = False
    while character_index < len(expression):
        character = expression[character_index]
        if escaped:
            output.append(character)
            escaped = False
            character_index += 1
            continue
        if character == '\\' and active_quote:
            output.append(character)
            escaped = True
            character_index += 1
            continue
        if active_quote:
            output.append(character)
            if character == active_quote:
                active_quote = None
            character_index += 1
            continue
        if character in {'\'', '"'}:
            active_quote = character
            output.append(character)
            character_index += 1
            continue
        if character != '`':
            output.append(character)
            character_index += 1
            continue

        closing_index = expression.find('`', character_index + 1)
        if closing_index < 0 or not expression[character_index + 1:closing_index].strip():
            raise ValueError('Source query contains an invalid backtick column reference')
        if names is not None:
            names.append(expression[character_index + 1:closing_index])
        output.append(f'__simplechat_column_{placeholder_index}')
        placeholder_index += 1
        character_index = closing_index + 1

    return ''.join(output)


def validate_tabular_csv_query_expression(query_expression):
    """Return a row-local expression or reject operations that change across chunks."""
    normalized_expression = str(query_expression or '').strip()
    if not normalized_expression:
        raise ValueError('Source query expression is required')
    if '@' in normalized_expression:
        raise ValueError(
            'Source query variables cannot be replayed in bounded chunks'
        )

    parseable_expression = _replace_backtick_column_references(normalized_expression)
    try:
        parsed_expression = ast.parse(parseable_expression, mode='eval')
    except SyntaxError as exc:
        raise ValueError('Source query is not a valid row-local expression') from exc

    unsupported_nodes = [
        node.__class__.__name__
        for node in ast.walk(parsed_expression)
        if not isinstance(node, TABULAR_ROW_LOCAL_QUERY_AST_NODES)
    ]
    if unsupported_nodes:
        raise ValueError(
            'Source query uses an operation that cannot be replayed equivalently in bounded chunks: '
            f'{unsupported_nodes[0]}'
        )
    for node in ast.walk(parsed_expression):
        if isinstance(node, ast.Name) and node.id.startswith('__') and not node.id.startswith('__simplechat_column_'):
            raise ValueError('Source query contains an unsupported private identifier')
        if isinstance(node, ast.Attribute) and node.attr not in TABULAR_ROW_LOCAL_STRING_ATTRIBUTES:
            raise ValueError(
                'Source query uses an operation that cannot be replayed equivalently in bounded chunks: '
                f'{node.attr}'
            )
        if isinstance(node, ast.Call) and not _is_supported_row_local_call(node):
            raise ValueError(
                'Source query uses a method call that cannot be replayed equivalently in bounded chunks'
            )
    return normalized_expression


_QUERY_COMPARISONS = {
    ast.Eq: 'eq', ast.NotEq: 'ne', ast.Lt: 'lt', ast.LtE: 'lte', ast.Gt: 'gt', ast.GtE: 'gte',
}
_QUERY_COLUMN_ON_THE_RIGHT = {'eq': 'eq', 'ne': 'ne', 'lt': 'gt', 'lte': 'gte', 'gt': 'lt', 'gte': 'lte'}
_QUERY_NOT_WRITTEN = object()
_QUERY_BOOLEAN_TOKENS = {'&': 'and', '|': 'or', '~': 'not'}


def tabular_csv_query_conditions(query_expression, columns):
    """What a row expression asks of a row's columns, as the calculation's filter observation reads it.

    From 1.0.58. Returns the tree ``functions_tabular_relational.filter_conditions_observation``
    reads: ``("all" | "any", [nodes])``, ``("compare", leaf)`` or ``("other", None)``. A leaf
    compares one of ``columns`` with values the expression writes: ``eq``, ``ne``, ``lt``,
    ``lte``, ``gt`` or ``gte`` with the column on either side, or ``in`` with written values.
    Anything else (``not``, two columns, arithmetic, a string method, a name that is not a
    column) is a leaf no range answers. ``and``/``&`` is ``all`` and ``or``/``|`` is ``any``,
    as pandas evaluates them. Raises ``ValueError`` for an expression
    ``validate_tabular_csv_query_expression`` refuses.

    Run 17 (FAA-02): a native query step kept 0 of 300 rows with
    ``local_date == '2026-12-05'`` while the data held only 2026-11-15, and nothing compared
    the written date with the column, because only the relational filter was observed.
    """
    validate_tabular_csv_query_expression(query_expression)
    names = []
    parseable = _replace_backtick_column_references(str(query_expression).strip(), names)
    # pandas reads "&", "|" and "~" as "and", "or" and "not" before it parses, so they bind
    # more loosely than a comparison; Python's own parse would bind them tighter.
    tokens = [
        (tokenize.NAME, _QUERY_BOOLEAN_TOKENS[token.string])
        if token.type == tokenize.OP and token.string in _QUERY_BOOLEAN_TOKENS
        else (token.type, token.string)
        for token in tokenize.generate_tokens(io.StringIO(parseable).readline)
    ]
    parsed = ast.parse(tokenize.untokenize(tokens).strip(), mode='eval')
    columns = set(columns or ())

    def column_of(node):
        if not isinstance(node, ast.Name):
            return None
        name = node.id
        if name.startswith('__simplechat_column_'):
            position = int(name[len('__simplechat_column_'):])
            name = names[position] if position < len(names) else None
        return name if name in columns else None

    def written(node):
        if isinstance(node, ast.Constant) and not isinstance(node.value, bool) and node.value is not None:
            return node.value
        if (
            isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and isinstance(node.operand.value, (int, float)) and not isinstance(node.operand.value, bool)
        ):
            return -node.operand.value
        return _QUERY_NOT_WRITTEN

    def comparison(left, operator, right):
        if type(operator) in _QUERY_COMPARISONS:
            asks = _QUERY_COMPARISONS[type(operator)]
            for column_node, value_node, operation in (
                (left, right, asks), (right, left, _QUERY_COLUMN_ON_THE_RIGHT[asks]),
            ):
                column, value = column_of(column_node), written(value_node)
                if column is not None and value is not _QUERY_NOT_WRITTEN:
                    return ('compare', {
                        'column': column, 'operation': operation, 'values': [value], 'value_type': '',
                    })
        elif isinstance(operator, ast.In) and isinstance(right, (ast.List, ast.Tuple, ast.Set)):
            column = column_of(left)
            values = [written(item) for item in right.elts]
            if column is not None and values and all(value is not _QUERY_NOT_WRITTEN for value in values):
                return ('compare', {'column': column, 'operation': 'in', 'values': values, 'value_type': ''})
        return ('other', None)

    def condition(node):
        if isinstance(node, ast.BoolOp):
            return ('all' if isinstance(node.op, ast.And) else 'any', [condition(item) for item in node.values])
        if isinstance(node, ast.Compare):
            operands = [node.left, *node.comparators]
            parts = [
                comparison(operands[index], operator, operands[index + 1])
                for index, operator in enumerate(node.ops)
            ]
            return parts[0] if len(parts) == 1 else ('all', parts)
        return ('other', None)

    return condition(parsed.body)


def detect_tabular_csv_numeric_columns(csv_stream, source_chunk_rows, tabular_plugin):
    """Find columns that pandas can convert to numeric across every bounded chunk."""
    numeric_columns = None
    for source_chunk in read_tabular_csv(
        csv_stream,
        keep_default_na=False,
        dtype=str,
        chunksize=max(1, int(source_chunk_rows or 1)),
    ):
        source_chunk = tabular_plugin._normalize_dataframe_columns(source_chunk)
        if numeric_columns is None:
            numeric_columns = set(source_chunk.columns)
        for column_name in list(numeric_columns):
            try:
                pandas.to_numeric(source_chunk[column_name])
            except (TypeError, ValueError):
                numeric_columns.discard(column_name)
    return numeric_columns or set()


def iter_tabular_csv_query_rows(
    csv_stream,
    query_expression,
    return_columns,
    source_chunk_rows,
    tabular_plugin,
    start_source_row=0,
    replay_stats=None,
):
    """Yield physical source row numbers and query-matched records in bounded chunks."""
    source_chunk_rows = max(1, int(source_chunk_rows or 1))
    start_source_row = max(0, int(start_source_row or 0))
    normalized_query_expression = validate_tabular_csv_query_expression(query_expression)
    numeric_columns = detect_tabular_csv_numeric_columns(
        csv_stream,
        source_chunk_rows,
        tabular_plugin,
    )
    parsed_return_columns = tabular_plugin._parse_optional_column_list_argument(return_columns)

    read_options = {
        'keep_default_na': False,
        'dtype': str,
        'chunksize': source_chunk_rows,
    }
    if start_source_row:
        read_options['skiprows'] = lambda row_index: 0 < row_index <= start_source_row

    source_row_offset = start_source_row
    for source_chunk in read_tabular_csv(csv_stream, **read_options):
        source_chunk = tabular_plugin._normalize_dataframe_columns(source_chunk)
        source_chunk.index = range(source_row_offset, source_row_offset + len(source_chunk))
        source_row_offset += len(source_chunk)
        for column_name in numeric_columns:
            if column_name in source_chunk.columns:
                source_chunk[column_name] = pandas.to_numeric(source_chunk[column_name])

        filtered_chunk, used_reviewer_style_fallback = tabular_plugin._apply_query_expression_with_fallback(
            source_chunk,
            query_expression=normalized_query_expression,
            normalize_match=False,
        )
        if isinstance(replay_stats, dict) and used_reviewer_style_fallback:
            replay_stats['used_reviewer_style_fallback'] = True
        selected_columns = [
            column_name
            for column_name in (parsed_return_columns or list(filtered_chunk.columns))
            if column_name in filtered_chunk.columns
        ]
        output_records = tabular_plugin._build_row_output_records(
            filtered_chunk,
            selected_columns,
        )
        for source_row_index, output_record in zip(filtered_chunk.index, output_records):
            yield int(source_row_index) + 1, output_record
