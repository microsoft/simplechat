# functions_workflow_alert_records.py
"""
Record value alert conditions: the records a task's calculation retained, read for alert rules.

Version: 1.0.333
Implemented in: 1.0.333

A `record_value` rule compares one named column of a task's retained records with a number or a
boolean. A task result carries references to its records, never their values. This module holds the
typed rules both sides share; `functions_workflow_chat_execution` opens the records.
"""

import re
from decimal import Decimal

from functions_orchestration_result_contracts import TaskResult, holds_value


WORKFLOW_ALERT_RECORD_CAPABILITY = 'tabular_analyze'
WORKFLOW_ALERT_RECORD_OUTPUT = 'records'
WORKFLOW_ALERT_RECORD_KIND = 'records-v1'
# A whole decimal number as JSON writes one: no units, separators, leading zeros or other text.
_DECIMAL_TEXT = re.compile(r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?')


class RecordValueNotComparable(ValueError):
    """The column's values cannot be compared with the rule's value."""


def retained_record_sets(record):
    """References to every record set a finished chat execution's calculations retained."""
    record_sets = []
    for step_id, saved in (record.get('task_results') or {}).items():
        task = TaskResult.from_dict(saved)
        if task.producer.capability_id != WORKFLOW_ALERT_RECORD_CAPABILITY:
            continue
        for reference in task.outputs:
            if reference.output_name == WORKFLOW_ALERT_RECORD_OUTPUT and reference.kind == WORKFLOW_ALERT_RECORD_KIND:
                record_sets.append({'step_id': step_id, 'reference': reference.to_dict()})
    return record_sets


def comparable_record_values(values, value_type, threshold):
    """Return the filled values of one column, ready to compare with a rule's value.

    The column's declared type decides how it is read. A text column is read as decimal numbers
    only when every filled value is one, because the calculation writes its sums as decimal text.
    """
    filled = [value for value in values if holds_value(value)]
    if type(threshold) is bool:
        if value_type != 'boolean':
            raise RecordValueNotComparable('column_type')
        return filled
    if value_type in ('integer', 'number'):
        return [Decimal(str(value)) for value in filled]
    if value_type == 'string' and all(_DECIMAL_TEXT.fullmatch(value) for value in filled):
        return [Decimal(value) for value in filled]
    raise RecordValueNotComparable('column_type')
