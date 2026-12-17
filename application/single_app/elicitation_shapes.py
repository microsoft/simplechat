# elicitation_shapes.py
"""The question field shapes the server admits, each with how the page collects it (from 1.0.224).

A question is drawn by the V2 page (``application/v2_ui/src/lib/elicitationAnswers.ts``). A field
the page cannot fill to its minimum cannot be submitted: run 24's TRE-14 asked for exactly three
free-text items on a control that collected two, and the only way past it was to decline. So a
shape is admitted only when it has a row here, and a row's minimum must be one its control can
collect. ``functional_tests/test_elicitation_shape_table.py`` runs every row through the page's
answer builder and back through the server's answer check, so a row cannot name a control the
page does not draw.

A row is looked up by ``(type, item_type, closed, input, format)``, read from the field as the
server normalized it:

- ``type``: the field's schema type; ``item_type``: an array's item type, else None;
- ``closed``: the field (or an array's items) declares an enum;
- ``input``: the field's ui hint, ``'choices'``, ``'files'`` or None;
- ``format``: ``'time'``, ``'date-time'`` (from 1.0.268) or None.

``control`` is the page's ``ElicitationFieldKind`` for the shape. ``collects`` says how many values
the control can give: ``one``; ``options`` (each offered value once); ``entries`` (as many as the
person writes or selects, up to the array limit); ``options_and_entries`` (the offered values and
as many written entries). ``typed_options`` (from 1.0.231) says whether the options of the shape may
carry a typed value (``elicitation_typed_choices.py``): true for the four closed string choice
controls, whose submitted value is always one of the offered options. A later column is added to
every row, and a new shape is a new row.
"""

ELICITATION_COLLECTS_ONE = 'one'
ELICITATION_COLLECTS_OPTIONS = 'options'
ELICITATION_COLLECTS_ENTRIES = 'entries'
ELICITATION_COLLECTS_OPTIONS_AND_ENTRIES = 'options_and_entries'

# The refusals of the admission check, each a rule the question's author can correct.
SHAPE_NOT_COLLECTABLE = 'field_shape_not_collectable'
ARRAY_BOUNDS_CONTRADICT = 'array_bounds_contradict'
ARRAY_MINIMUM_NOT_COLLECTABLE = 'array_minimum_not_collectable'


def _row(shape, field_type, item_type, closed, input_kind, value_format, control, collects, typed_options=False):
    return {
        'shape': shape, 'type': field_type, 'item_type': item_type, 'closed': closed,
        'input': input_kind, 'format': value_format, 'control': control, 'collects': collects,
        'typed_options': typed_options,
    }


ELICITATION_SHAPES = (
    _row('text', 'string', None, False, None, None, 'text', ELICITATION_COLLECTS_ONE),
    _row('time', 'string', None, False, None, 'time', 'time', ELICITATION_COLLECTS_ONE),
    _row('date_time', 'string', None, False, None, 'date-time', 'dateTime', ELICITATION_COLLECTS_ONE),
    _row('number', 'number', None, False, None, None, 'number', ELICITATION_COLLECTS_ONE),
    _row('integer', 'integer', None, False, None, None, 'number', ELICITATION_COLLECTS_ONE),
    _row('yes_no', 'boolean', None, False, None, None, 'boolean', ELICITATION_COLLECTS_ONE),
    _row('one_of_text', 'string', None, True, None, None, 'radio', ELICITATION_COLLECTS_ONE, True),
    _row('one_of_numbers', 'number', None, True, None, None, 'radio', ELICITATION_COLLECTS_ONE),
    _row('one_of_integers', 'integer', None, True, None, None, 'radio', ELICITATION_COLLECTS_ONE),
    _row('one_of_yes_no', 'boolean', None, True, None, None, 'radio', ELICITATION_COLLECTS_ONE),
    _row('one_suggested_or_own', 'string', None, False, 'choices', None, 'suggestedSingle',
         ELICITATION_COLLECTS_ONE),
    _row('one_suggested', 'string', None, True, 'choices', None, 'suggestedSingle', ELICITATION_COLLECTS_ONE,
         True),
    _row('one_file', 'string', None, False, 'files', None, 'files', ELICITATION_COLLECTS_ONE),
    _row('list_of_text', 'array', 'string', False, None, None, 'arrayText', ELICITATION_COLLECTS_ENTRIES),
    _row('list_of_numbers', 'array', 'number', False, None, None, 'arrayText', ELICITATION_COLLECTS_ENTRIES),
    _row('list_of_integers', 'array', 'integer', False, None, None, 'arrayText', ELICITATION_COLLECTS_ENTRIES),
    _row('list_of_yes_no', 'array', 'boolean', False, None, None, 'arrayText', ELICITATION_COLLECTS_ENTRIES),
    _row('several_of_text', 'array', 'string', True, None, None, 'checkboxes', ELICITATION_COLLECTS_OPTIONS,
         True),
    _row('several_of_numbers', 'array', 'number', True, None, None, 'checkboxes', ELICITATION_COLLECTS_OPTIONS),
    _row('several_of_integers', 'array', 'integer', True, None, None, 'checkboxes', ELICITATION_COLLECTS_OPTIONS),
    _row('several_of_yes_no', 'array', 'boolean', True, None, None, 'checkboxes', ELICITATION_COLLECTS_OPTIONS),
    _row('several_suggested_or_own', 'array', 'string', False, 'choices', None, 'suggestedMultiple',
         ELICITATION_COLLECTS_OPTIONS_AND_ENTRIES),
    _row('several_suggested', 'array', 'string', True, 'choices', None, 'suggestedMultiple',
         ELICITATION_COLLECTS_OPTIONS, True),
    _row('several_files', 'array', 'string', False, 'files', None, 'files', ELICITATION_COLLECTS_ENTRIES),
)

_BY_KEY = {
    (row['type'], row['item_type'], row['closed'], row['input'], row['format']): row
    for row in ELICITATION_SHAPES
}


def shape_key(rules, hint):
    """``(type, item_type, closed, input, format)`` of a normalized field and its kept ui hint."""
    rules = rules if isinstance(rules, dict) else {}
    hint = hint if isinstance(hint, dict) else {}
    is_array = rules.get('type') == 'array'
    value_rules = (rules.get('items') or {}) if is_array else rules
    input_kind = hint.get('input') if hint.get('input') in ('choices', 'files') else None
    return (
        rules.get('type'),
        value_rules.get('type') if is_array else None,
        isinstance(value_rules.get('enum'), list) and bool(value_rules.get('enum')),
        input_kind,
        rules.get('format') if not is_array and rules.get('format') else None,
    )


def shape_of(rules, hint):
    """The row for a normalized field, or None when the page has no control for it."""
    return _BY_KEY.get(shape_key(rules, hint))


def offered_count(rules, hint):
    """How many distinct values a field offers to pick from: its enum, or its choices."""
    hint = hint if isinstance(hint, dict) else {}
    if hint.get('input') == 'choices':
        return len(hint.get('choices') or ())
    value_rules = (rules.get('items') or {}) if rules.get('type') == 'array' else rules
    return len(value_rules.get('enum') or ())


def collectable_count(row, rules, hint, array_limit):
    """The most values the row's control can give for this field."""
    collects = row['collects']
    if collects == ELICITATION_COLLECTS_ONE:
        return 1
    if collects == ELICITATION_COLLECTS_OPTIONS:
        return min(offered_count(rules, hint), array_limit)
    return array_limit


def admission_problem(rules, hint, *, required, array_limit):
    """Why the page cannot collect a normalized field, as ``(rule, detail)``, or None.

    ``required`` is whether an answer must hold the field (listed as required, or shown only for
    some answers of another field). ``detail`` holds counts and the row id only, never the author's
    words, so it can be logged and returned to the author.
    """
    row = shape_of(rules, hint)
    if row is None:
        key = shape_key(rules, hint)
        return SHAPE_NOT_COLLECTABLE, {
            'field_type': key[0], 'item_type': key[1], 'closed': key[2], 'input': key[3],
            'format': key[4], 'admitted_shapes': [item['shape'] for item in ELICITATION_SHAPES],
        }
    if rules.get('type') != 'array':
        return None
    minimum = max(rules.get('minItems', 0), 1 if required else 0)
    maximum = min(rules.get('maxItems', array_limit), array_limit)
    collectable = collectable_count(row, rules, hint, array_limit)
    detail = {
        'shape': row['shape'], 'minimum': minimum, 'maximum': maximum,
        'collectable_count': collectable,
    }
    if maximum < minimum:
        return ARRAY_BOUNDS_CONTRADICT, detail
    if minimum > collectable:
        return ARRAY_MINIMUM_NOT_COLLECTABLE, detail
    return None


__all__ = [
    'ARRAY_BOUNDS_CONTRADICT',
    'ARRAY_MINIMUM_NOT_COLLECTABLE',
    'ELICITATION_COLLECTS_ENTRIES',
    'ELICITATION_COLLECTS_ONE',
    'ELICITATION_COLLECTS_OPTIONS',
    'ELICITATION_COLLECTS_OPTIONS_AND_ENTRIES',
    'ELICITATION_SHAPES',
    'SHAPE_NOT_COLLECTABLE',
    'admission_problem',
    'collectable_count',
    'offered_count',
    'shape_key',
    'shape_of',
]
