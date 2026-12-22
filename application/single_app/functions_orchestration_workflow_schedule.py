# functions_orchestration_workflow_schedule.py
"""The schedule question for a workflow proposal, written by the server from the trigger schema.

Version: 1.0.179
Implemented in: 1.0.179

A workflow's schedule is typed: a calendar trigger has a frequency (daily, weekdays, weekly or
monthly), ``days_of_week`` for weekly, ``day_of_month`` for monthly and a ``time_of_day``; an
interval trigger has a unit and a value; a manual trigger has neither. Before 1.0.179 the planner
wrote the question that asks for it as free text, and offered choices no trigger can express
("first business day"), then asked again (run 22, TRIB-10 and OIG-10).

Now the planner asks with a typed reason and states what the user already said:

    {"kind": "elicitation", "message": "...",
     "clarification_context": {"reason": "workflow_schedule", "document_ids": [],
                               "known": {"type": "calendar", "frequency": "monthly"}}}

and ``workflow_schedule_question`` writes the fields from the trigger schema: only the fields
still missing, only values the schema accepts, and fields that apply to one frequency carry a
typed ``applies_when`` hint, so the card shows them only for that choice. Any fields the planner
wrote itself are not used. The stored question carries a server-set ``workflow_schedule`` spec,
and ``workflow_schedule_answer`` turns the answer into a trigger (or a File Sync schedule) and
checks it with the same rules a blueprint's trigger meets, including the administrator's minimum
interval. A refused answer comes back to the same card as a field error, so the question is asked
once and every accepted answer is a real trigger.

The planner is then held to the answer: ``schedule_answer_mismatch`` refuses a proposal whose
trigger is not the one the user chose, and a second schedule question in one turn is refused.
"""

import copy
import re

from functions_orchestration_workflow_availability import (
    revised_proposal_record, workflow_create_finding, workflow_create_refusal,
)
from functions_workflow_drafts import BLUEPRINT_INTERVAL_UNITS, check_workflow_blueprint
from functions_workflow_schedules import WORKFLOW_SCHEDULE_DAYS, WORKFLOW_SCHEDULE_FREQUENCIES

WORKFLOW_SCHEDULE_REASON = 'workflow_schedule'
WORKFLOW_SCHEDULE_SPEC_VERSION = 1

# What the stored question and the answered record carry.
SCHEDULE_SPEC_FIELD = 'workflow_schedule'
SCHEDULE_QUESTION_MARKER = 'workflow_schedule_question'

TARGET_TRIGGER = 'trigger'
TARGET_FILE_SYNC_SCHEDULE = 'file_sync_schedule'

FIELD_FREQUENCY = 'frequency'
FIELD_DAYS = 'days_of_week'
FIELD_DAY_OF_MONTH = 'day_of_month'
FIELD_TIME = 'time_of_day'
FIELD_UNIT = 'unit'
FIELD_VALUE = 'value'

CHOICE_INTERVAL = 'interval'
CHOICE_MANUAL = 'manual'

KNOWN_FIELDS = ('type', FIELD_FREQUENCY, FIELD_DAYS, FIELD_DAY_OF_MONTH, FIELD_TIME, FIELD_UNIT, FIELD_VALUE)
KNOWN_TYPES = ('calendar', 'interval', 'manual', 'file_sync')
CALENDAR_FIELDS = (FIELD_FREQUENCY, FIELD_DAYS, FIELD_DAY_OF_MONTH, FIELD_TIME)
INTERVAL_FIELDS = (FIELD_UNIT, FIELD_VALUE)
TIME_PATTERN = re.compile(r'^([01][0-9]|2[0-3]):[0-5][0-9]$')

# Which calendar frequencies need which field, from the trigger schema's own rules
# (``functions_workflow_drafts._calendar_rules``): weekly needs days, monthly a day of the month.
FREQUENCY_FIELDS = {
    'daily': (FIELD_TIME,),
    'weekdays': (FIELD_TIME,),
    'weekly': (FIELD_DAYS, FIELD_TIME),
    'monthly': (FIELD_DAY_OF_MONTH, FIELD_TIME),
}
UNIT_SECONDS = {'minutes': 60, 'hours': 3600}
UNIT_MAXIMUM = {'minutes': 59, 'hours': 24}

FREQUENCY_LABELS = {
    'daily': ('Every day', ''),
    'weekdays': ('Every weekday', 'Monday to Friday'),
    'weekly': ('Every week', 'On the days you choose'),
    'monthly': ('Every month', 'On one day of the month'),
    CHOICE_INTERVAL: ('Every few minutes or hours', ''),
    CHOICE_MANUAL: ('Only when I start it', 'No schedule'),
}
UNIT_LABELS = {'minutes': 'Minutes', 'hours': 'Hours'}

# What the planner is told when its schedule question is refused, by reason.
QUESTION_CORRECTIONS = {
    'workflow_schedule_unavailable': (
        'A workflow_schedule question can be asked only while a workflow may be proposed for this '
        'request. Plan without it.'
    ),
    'workflow_schedule_known_invalid': (
        'clarification_context.known holds only trigger fields the user already gave, with the '
        'trigger schema\'s values: type (calendar, interval, manual or file_sync), frequency, '
        'days_of_week, day_of_month (1 to 31), time_of_day (HH:MM), unit and value. Leave out what '
        'the user did not say, and do not mix calendar and interval fields.'
    ),
    'workflow_schedule_complete': (
        'The schedule the user gave is already complete, so there is nothing to ask: write it as '
        'the blueprint trigger.'
    ),
    'workflow_schedule_already_asked': (
        'The schedule was already asked in this turn; its answer is in clarifications as '
        'workflow_schedule. Do not ask again: use that trigger, or plan without a workflow if the '
        'user declined.'
    ),
    'workflow_schedule_interval_unavailable': (
        'No interval meets the administrator\'s minimum (limits.min_interval_seconds), so an interval '
        'schedule cannot be offered. Ask for a calendar schedule instead.'
    ),
}


class WorkflowScheduleQuestionError(ValueError):
    """A schedule question the planner can correct. ``reason`` is a key of QUESTION_CORRECTIONS."""

    def __init__(self, reason, guidance=None):
        super().__init__(reason)
        self.reason = reason
        self.guidance = guidance or QUESTION_CORRECTIONS[reason]


class WorkflowScheduleAnswerError(ValueError):
    """An answer that does not make a real trigger. ``field`` names the question field at fault."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.message = message
        self.field = field


def is_workflow_schedule_question(elicitation):
    context = elicitation.get('clarification_context') if isinstance(elicitation, dict) else None
    return isinstance(context, dict) and context.get('reason') == WORKFLOW_SCHEDULE_REASON


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def normalize_known(known):
    """The trigger fields the user already gave, checked against the trigger schema's values.

    Returns a normalized copy. ``days_of_week`` implies weekly and ``day_of_month`` monthly, the
    only frequencies that take them. Raises ``WorkflowScheduleQuestionError`` otherwise.
    """
    if known is None:
        known = {}
    if not isinstance(known, dict) or set(known) - set(KNOWN_FIELDS):
        raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
    clean = {}
    kind = known.get('type')
    if kind is not None:
        if kind not in KNOWN_TYPES:
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean['type'] = kind
    if FIELD_FREQUENCY in known:
        if known[FIELD_FREQUENCY] not in WORKFLOW_SCHEDULE_FREQUENCIES:
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_FREQUENCY] = known[FIELD_FREQUENCY]
    if FIELD_DAYS in known:
        days = known[FIELD_DAYS]
        if (
            not isinstance(days, list) or not days or len(set(days)) != len(days)
            or any(day not in WORKFLOW_SCHEDULE_DAYS for day in days)
        ):
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_DAYS] = [day for day in WORKFLOW_SCHEDULE_DAYS if day in days]
    if FIELD_DAY_OF_MONTH in known:
        day = _int(known[FIELD_DAY_OF_MONTH])
        if day is None or not 1 <= day <= 31:
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_DAY_OF_MONTH] = day
    if FIELD_TIME in known:
        if not isinstance(known[FIELD_TIME], str) or not TIME_PATTERN.match(known[FIELD_TIME]):
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_TIME] = known[FIELD_TIME]
    if FIELD_UNIT in known:
        if known[FIELD_UNIT] not in BLUEPRINT_INTERVAL_UNITS:
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_UNIT] = known[FIELD_UNIT]
    if FIELD_VALUE in known:
        value = _int(known[FIELD_VALUE])
        if value is None or not 1 <= value <= 59:
            raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
        clean[FIELD_VALUE] = value
    implied = {FIELD_DAYS: 'weekly', FIELD_DAY_OF_MONTH: 'monthly'}
    for field, frequency in implied.items():
        if field in clean:
            if clean.get(FIELD_FREQUENCY, frequency) != frequency:
                raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
            clean[FIELD_FREQUENCY] = frequency
    calendar = any(field in clean for field in CALENDAR_FIELDS)
    interval = any(field in clean for field in INTERVAL_FIELDS)
    if calendar and interval:
        raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
    if (kind == 'calendar' and interval) or (kind == 'interval' and calendar) or (
        kind == 'manual' and (calendar or interval)
    ):
        raise WorkflowScheduleQuestionError('workflow_schedule_known_invalid')
    return clean


def _schedule_kind(known):
    """``calendar``, ``interval``, ``manual`` or None when the user has not said."""
    kind = known.get('type')
    if kind in ('calendar', 'interval', 'manual'):
        return kind
    if any(field in known for field in CALENDAR_FIELDS):
        return 'calendar'
    if any(field in known for field in INTERVAL_FIELDS):
        return 'interval'
    return None


def allowed_units(min_interval_seconds):
    """The interval units with at least one value that meets the administrator's minimum."""
    minimum = int(min_interval_seconds or 0)
    return [
        unit for unit in BLUEPRINT_INTERVAL_UNITS
        if UNIT_SECONDS[unit] * UNIT_MAXIMUM[unit] >= minimum
    ]


def _choices(values, labels):
    choices = []
    for value in values:
        label = labels.get(value)
        if isinstance(label, tuple):
            label, description = label
        else:
            description = ''
        choice = {'value': value, 'label': label or value}
        if description:
            choice['description'] = description
        choices.append(choice)
    return choices


def _closed_choices(name, values, labels, *, title, array=False):
    """A field whose answer is one (or several) of ``values``, shown with labels."""
    if array:
        rules = {
            'type': 'array', 'title': title, 'minItems': 1, 'maxItems': len(values),
            'items': {'type': 'string', 'enum': list(values)},
        }
    else:
        rules = {'type': 'string', 'title': title, 'enum': list(values)}
    hint = {'input': 'choices', 'allow_custom': False, 'choices': _choices(values, labels)}
    return name, rules, hint


def _fields_for(name, *, units, applies_when=None):
    """``(name, rules, hint)`` for one trigger field. ``hint`` may be None."""
    if name == FIELD_DAYS:
        field = _closed_choices(
            FIELD_DAYS, WORKFLOW_SCHEDULE_DAYS, {day: day.capitalize() for day in WORKFLOW_SCHEDULE_DAYS},
            title='On which days should it run?', array=True,
        )
    elif name == FIELD_DAY_OF_MONTH:
        field = (FIELD_DAY_OF_MONTH, {
            'type': 'integer', 'title': 'On which day of the month should it run?',
            'description': 'A day from 1 to 31. In a shorter month it runs on the last day.',
            'minimum': 1, 'maximum': 31,
        }, None)
    elif name == FIELD_TIME:
        field = (FIELD_TIME, {
            'type': 'string', 'format': 'time', 'title': 'At what time should it run?',
        }, None)
    elif name == FIELD_UNIT:
        field = _closed_choices(FIELD_UNIT, units, UNIT_LABELS, title='Every how many minutes or hours?')
    else:
        field = (FIELD_VALUE, {
            'type': 'integer', 'title': 'How many?',
            'minimum': 1, 'maximum': max(UNIT_MAXIMUM[unit] for unit in units),
        }, None)
    name, rules, hint = field
    if applies_when is not None:
        hint = {**(hint or {}), 'applies_when': {'field': FIELD_FREQUENCY, 'in': list(applies_when)}}
    return name, rules, hint


def workflow_schedule_question(elicitation, *, workflow_planning, answered_questions=()):
    """Return ``(elicitation, spec)``: the planner's schedule question with server-written fields.

    ``elicitation`` is the planner's reply with ``clarification_context.reason`` of
    ``workflow_schedule``. ``workflow_planning`` is the turn's ready planning context, or None when
    a workflow cannot be proposed for this request. ``answered_questions`` are this turn's answered
    questions. ``spec`` is stored on the question as ``workflow_schedule``; the answer is checked
    against it. Raises ``WorkflowScheduleQuestionError``.
    """
    if not isinstance(workflow_planning, dict):
        raise WorkflowScheduleQuestionError('workflow_schedule_unavailable')
    if any(isinstance(answer, dict) and answer.get(SCHEDULE_QUESTION_MARKER) for answer in answered_questions or ()):
        raise WorkflowScheduleQuestionError('workflow_schedule_already_asked')
    context = elicitation.get('clarification_context') or {}
    finding = workflow_create_finding(workflow_planning)
    if finding is not None and revised_proposal_record(context.get('relation'), workflow_planning) is None:
        # The schedule of a workflow that cannot be created is never asked for (from 1.0.423).
        raise WorkflowScheduleQuestionError(finding['code'], workflow_create_refusal(finding))
    known = normalize_known(context.get('known'))
    target = TARGET_FILE_SYNC_SCHEDULE if known.get('type') == 'file_sync' else TARGET_TRIGGER
    limits = workflow_planning.get('limits') if isinstance(workflow_planning.get('limits'), dict) else {}
    minimum = int(limits.get('min_interval_seconds') or 0)
    if FIELD_UNIT in known and FIELD_VALUE in known and UNIT_SECONDS[known[FIELD_UNIT]] * known[FIELD_VALUE] < minimum:
        # An interval below the administrator's minimum is asked again, with the allowed values.
        known = {key: value for key, value in known.items() if key not in INTERVAL_FIELDS}
        known['type'] = 'interval' if known.get('type') != 'file_sync' else 'file_sync'
    kind = _schedule_kind(known)
    if kind == 'manual':
        raise WorkflowScheduleQuestionError('workflow_schedule_complete')
    units = allowed_units(minimum)
    if kind == 'interval' and not units:
        raise WorkflowScheduleQuestionError('workflow_schedule_interval_unavailable')

    fields = []
    if kind is None or (kind == 'calendar' and FIELD_FREQUENCY not in known):
        options = list(WORKFLOW_SCHEDULE_FREQUENCIES)
        if kind is None:
            if units:
                options.append(CHOICE_INTERVAL)
            if target == TARGET_TRIGGER:
                options.append(CHOICE_MANUAL)
        fields.append(_closed_choices(
            FIELD_FREQUENCY, options, FREQUENCY_LABELS, title='How often should it run?',
        ))
        for name in (FIELD_DAYS, FIELD_DAY_OF_MONTH, FIELD_TIME):
            if name in known:
                continue
            frequencies = [value for value in WORKFLOW_SCHEDULE_FREQUENCIES if name in FREQUENCY_FIELDS[value]]
            fields.append(_fields_for(name, units=units, applies_when=frequencies))
        if kind is None and units:
            for name in INTERVAL_FIELDS:
                fields.append(_fields_for(name, units=units, applies_when=[CHOICE_INTERVAL]))
    elif kind == 'calendar':
        for name in FREQUENCY_FIELDS[known[FIELD_FREQUENCY]]:
            if name not in known:
                fields.append(_fields_for(name, units=units))
    else:
        for name in INTERVAL_FIELDS:
            if name not in known:
                fields.append(_fields_for(name, units=units))
    if not fields:
        raise WorkflowScheduleQuestionError('workflow_schedule_complete')

    properties, hints, required = {}, {}, []
    for name, rules, hint in fields:
        properties[name] = rules
        if hint:
            hints[name] = hint
        if not (hint or {}).get('applies_when'):
            required.append(name)
    question = copy.deepcopy(elicitation)
    question['requested_schema'] = {'type': 'object', 'properties': properties, 'required': required}
    # The frequency and the fields it opens read as one question, so they share a page.
    question['ui_hints'] = {'pages': [list(properties)], 'fields': hints}
    spec = {
        'version': WORKFLOW_SCHEDULE_SPEC_VERSION,
        'target': target,
        'known': known,
        'time_zone': workflow_planning.get('time_zone'),
    }
    return question, spec


def _trigger_from(merged, time_zone):
    choice = merged.get(FIELD_FREQUENCY)
    if choice == CHOICE_MANUAL:
        return {'type': 'manual'}
    if choice == CHOICE_INTERVAL or merged.get('type') == 'interval' or any(
        field in merged for field in INTERVAL_FIELDS
    ):
        return {'type': 'interval', FIELD_UNIT: merged.get(FIELD_UNIT), FIELD_VALUE: merged.get(FIELD_VALUE)}
    trigger = {'type': 'calendar', FIELD_FREQUENCY: choice}
    for field in FREQUENCY_FIELDS.get(choice, ()):
        trigger[field] = merged.get(field)
    if FIELD_DAYS in trigger and isinstance(trigger[FIELD_DAYS], list):
        trigger[FIELD_DAYS] = [day for day in WORKFLOW_SCHEDULE_DAYS if day in trigger[FIELD_DAYS]]
    trigger['timezone'] = time_zone
    return trigger


_CHECK_TASK = {'title': 'Schedule check', 'instructions': 'Schedule check.', 'runner': {'type': 'model'}, 'inputs': []}


def _field_for_error(error):
    path = str(error.get('path') or '')
    for field in (*FREQUENCY_FIELDS['monthly'], FIELD_DAYS, *INTERVAL_FIELDS):
        if path.endswith('/' + field):
            return field
    return None


def workflow_schedule_answer(spec, content, *, settings):
    """The trigger (or File Sync schedule) an accepted answer makes. Raises ``WorkflowScheduleAnswerError``.

    ``content`` is the validated answer, which holds only the fields that applied. The result is
    checked with ``check_workflow_blueprint``, the rules every proposed trigger meets, including
    the administrator's minimum interval.
    """
    if not isinstance(spec, dict) or spec.get('version') != WORKFLOW_SCHEDULE_SPEC_VERSION:
        raise WorkflowScheduleAnswerError('This schedule question changed. Send the request again.')
    merged = {**(spec.get('known') or {}), **(content or {})}
    trigger = _trigger_from(merged, spec.get('time_zone'))
    missing = [field for field, value in trigger.items() if value is None]
    if missing:
        raise WorkflowScheduleAnswerError('Answer every part of the schedule.', field=missing[0])
    _prepared, errors = check_workflow_blueprint(
        {'name': 'Schedule check', 'trigger': trigger, 'tasks': [dict(_CHECK_TASK)]}, settings=settings,
    )
    if errors:
        error = errors[0]
        raise WorkflowScheduleAnswerError(
            str(error.get('message') or 'This schedule is not one a workflow can use.'),
            field=_field_for_error(error),
        )
    if spec.get('target') == TARGET_FILE_SYNC_SCHEDULE:
        if trigger['type'] == 'manual':
            raise WorkflowScheduleAnswerError('File Sync needs a schedule to check for changes.', field=FIELD_FREQUENCY)
        schedule = {key: value for key, value in trigger.items() if key != 'type'}
        return {'kind': trigger['type'], **schedule}
    return trigger


def _canonical(value):
    """A trigger or schedule with its days in week order, so two equal schedules compare equal."""
    value = copy.deepcopy(value) if isinstance(value, dict) else value
    if isinstance(value, dict):
        if isinstance(value.get(FIELD_DAYS), list):
            value[FIELD_DAYS] = [day for day in WORKFLOW_SCHEDULE_DAYS if day in value[FIELD_DAYS]]
        if isinstance(value.get('schedule'), dict):
            value['schedule'] = _canonical(value['schedule'])
    return value


def schedule_answer_from(answered_questions):
    """``{'target', 'value'}`` from the turn's accepted schedule answer, or None."""
    for answer in reversed(list(answered_questions or ())):
        if isinstance(answer, dict) and isinstance(answer.get(SCHEDULE_SPEC_FIELD), dict):
            return copy.deepcopy(answer[SCHEDULE_SPEC_FIELD])
    return None


def schedule_answer_mismatch(trigger, schedule_answer):
    """The trigger the plan must use instead, or None when ``trigger`` keeps the user's answer."""
    if not isinstance(schedule_answer, dict) or not isinstance(trigger, dict):
        return None
    expected = schedule_answer.get('value')
    if schedule_answer.get('target') == TARGET_FILE_SYNC_SCHEDULE:
        actual = trigger.get('schedule') if trigger.get('type') == 'file_sync' else None
        if _canonical(actual) != _canonical(expected):
            return {'type': 'file_sync', 'source_ids': trigger.get('source_ids') or ['<source handles>'],
                    'schedule': expected}
        return None
    if _canonical(trigger) != _canonical(expected):
        return expected
    return None


__all__ = [
    'SCHEDULE_QUESTION_MARKER',
    'SCHEDULE_SPEC_FIELD',
    'WORKFLOW_SCHEDULE_REASON',
    'WorkflowScheduleAnswerError',
    'WorkflowScheduleQuestionError',
    'allowed_units',
    'is_workflow_schedule_question',
    'normalize_known',
    'schedule_answer_from',
    'schedule_answer_mismatch',
    'workflow_schedule_answer',
    'workflow_schedule_question',
]
