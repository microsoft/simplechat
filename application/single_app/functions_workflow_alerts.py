# functions_workflow_alerts.py

"""
Workflow alert rule evaluation.

Version: 1.0.412
Implemented in: 0.250.213

Workflow alerts used to fire on every run because a workflow carried a single
``alert_priority`` value. This module adds a rule engine so a workflow only
notifies when a declared condition is actually met, and so the severity of the
resulting notification reflects which condition matched.

The module deliberately avoids importing the workflow runner or the workflow
CRUD helpers so it can be shared by the personal save path, the group save path
and the runner without creating an import cycle. Model-evaluated conditions are
resolved through a caller-supplied callable rather than a direct model client
for the same reason.
"""

import json
import logging
import math
import operator
import re
import uuid
from decimal import Decimal

from functions_appinsights import log_event
from functions_orchestration_result_contracts import ResultRef
from functions_workflow_alert_records import RecordValueNotComparable, comparable_record_values
from functions_workflow_alert_safety import (
    WORKFLOW_ALERT_EVALUATION_ERROR_CODE,
    WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE,
    WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE,
    WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_MESSAGE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE,
    WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
    WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_CODE,
    WORKFLOW_ALERT_RECORD_FIELD_MISSING_CODE,
    WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_CODE,
    WORKFLOW_ALERT_RECORDS_INCOMPLETE_CODE,
    WORKFLOW_ALERT_RECORDS_NONE_CODE,
    WORKFLOW_ALERT_RECORDS_UNAVAILABLE_CODE,
    WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE,
    WORKFLOW_ALERT_UNEVALUATED_MESSAGES,
)
from functions_workflow_definitions import WorkflowAlertValidationError


# Severity ladder, ordered from quietest to loudest.
WORKFLOW_ALERT_SEVERITY_ORDER = ('info', 'low', 'medium', 'high', 'critical')
WORKFLOW_ALERT_SEVERITIES = set(WORKFLOW_ALERT_SEVERITY_ORDER)
WORKFLOW_ALERT_DEFAULT_SEVERITY = 'medium'

WORKFLOW_ALERT_MODES = {'off', 'every_run', 'rules'}
WORKFLOW_ALERT_CATEGORIES = {'alert', 'failure'}
WORKFLOW_ALERT_DELIVERIES = {'default', 'notify_only', 'popup'}
WORKFLOW_ALERT_RESOLVED_DELIVERIES = {'notify_only', 'popup'}
WORKFLOW_ALERT_LEGACY_PRIORITIES = {'none', 'low', 'medium', 'high'}

# Pop-up options a rule can ask for, each ordered from the default to the strongest. When
# several rules match one run, every option takes the strongest value any of them asked for.
WORKFLOW_ALERT_SOUND_ORDER = ('off', 'once', 'repeat')
WORKFLOW_ALERT_SIZE_ORDER = ('small', 'medium', 'large')
WORKFLOW_ALERT_AUDIENCE_ORDER = ('owner', 'group')
WORKFLOW_ALERT_DEFAULT_SOUND = WORKFLOW_ALERT_SOUND_ORDER[0]
WORKFLOW_ALERT_DEFAULT_SIZE = WORKFLOW_ALERT_SIZE_ORDER[0]
WORKFLOW_ALERT_DEFAULT_AUDIENCE = WORKFLOW_ALERT_AUDIENCE_ORDER[0]
WORKFLOW_ALERT_WORKFLOW_SCOPES = {'personal', 'group'}

# Quiet severities land in the notification bell; louder ones interrupt with the modal.
WORKFLOW_ALERT_SEVERITY_DELIVERY = {
    'info': 'notify_only',
    'low': 'notify_only',
    'medium': 'popup',
    'high': 'popup',
    'critical': 'popup',
}

WORKFLOW_ALERT_CONDITION_TYPES = {
    'run_status',
    'task_status',
    'text_match',
    'record_value',
    'file_sync',
    'no_output',
    'model_evaluation',
    'agent_signal',
}
WORKFLOW_ALERT_RUN_STATUSES = {'completed', 'failed', 'cancelled', 'completed_with_task_errors'}
WORKFLOW_ALERT_TASK_STATUSES = {'succeeded', 'failed'}
WORKFLOW_ALERT_TEXT_MATCH_MODES = {'contains_any', 'contains_all', 'not_contains', 'regex'}
# How a record value condition compares a record's field with the rule's value (from 1.0.412).
WORKFLOW_ALERT_RECORD_OPERATORS = {
    'gt': 'greater than',
    'gte': 'greater than or equal to',
    'lt': 'less than',
    'lte': 'less than or equal to',
    'eq': 'equal to',
    'ne': 'not equal to',
}
WORKFLOW_ALERT_BOOLEAN_RECORD_OPERATORS = {'eq', 'ne'}
WORKFLOW_ALERT_FILE_SYNC_OUTCOMES = {'changes_found', 'no_changes', 'sync_failed'}
WORKFLOW_ALERT_SCOPE_TYPES = {'final', 'task', 'any_task'}
WORKFLOW_ALERT_EVALUATION_ERROR_MODES = {'skip', 'alert'}

# Conditions whose match means the run itself went wrong rather than the run
# finding something noteworthy.
WORKFLOW_ALERT_FAILURE_RUN_STATUSES = {'failed', 'completed_with_task_errors'}

WORKFLOW_ALERT_MAX_RULES = 20
WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH = 120
WORKFLOW_ALERT_MAX_TEXT_VALUES = 25
WORKFLOW_ALERT_TEXT_VALUE_MAX_LENGTH = 400
WORKFLOW_ALERT_REGEX_MAX_LENGTH = 200
WORKFLOW_ALERT_EVALUATION_PROMPT_MAX_LENGTH = 2000
# The same bound a retained record set puts on its column names.
WORKFLOW_ALERT_RECORD_FIELD_MAX_LENGTH = 256
# Fixed server text for a task whose records an alert rule compares (from 1.0.412).
WORKFLOW_ALERT_REQUIRED_RECORD_FIELDS_NOTE = (
    'The records calculated for this task must have each column below, named exactly as written and '
    'holding the kind of value shown. State these column names in the request for the spreadsheet '
    'calculation, and leave a value empty when it cannot be calculated.'
)
# Model judged and contains conditions read the whole scoped output; the evaluator's model
# budget, not a character count, decides whether a model judged condition can be read
# (from 1.0.307). Only a regex search keeps a length bound, as a safety limit on matching
# time: a longer text is not searched at all, never in part.
WORKFLOW_ALERT_REGEX_TEXT_LIMIT = 200000
WORKFLOW_ALERT_REASON_MAX_LENGTH = 240

# Rejects the classic catastrophic-backtracking shape, a quantified group that
# itself contains a quantifier, such as ``(a+)+`` or ``(\d*)*``.
_NESTED_QUANTIFIER_PATTERN = re.compile(r'\([^)]*[*+][^)]*\)\s*[*+]')

WORKFLOW_ALERT_CONDITION_LABELS = {
    'run_status': 'Run status',
    'task_status': 'Task status',
    'text_match': 'Output text',
    'record_value': 'Record value',
    'file_sync': 'File Sync result',
    'no_output': 'No output produced',
    'model_evaluation': 'Model evaluated condition',
    'agent_signal': 'Agent raised alert',
}


def normalize_alert_severity(value, default=WORKFLOW_ALERT_DEFAULT_SEVERITY):
    """Return a supported severity, falling back to the supplied default."""
    normalized = str(value or '').strip().lower()
    if normalized in WORKFLOW_ALERT_SEVERITIES:
        return normalized
    return default


def get_alert_severity_rank(severity):
    """Return the ordinal position of a severity so severities can be compared."""
    normalized = normalize_alert_severity(severity)
    return WORKFLOW_ALERT_SEVERITY_ORDER.index(normalized)


def get_default_alert_delivery(severity):
    """Return the delivery style a severity uses when the rule does not override it."""
    return WORKFLOW_ALERT_SEVERITY_DELIVERY.get(
        normalize_alert_severity(severity),
        'popup',
    )


def resolve_alert_delivery(severity, delivery):
    """Resolve a stored delivery value into ``notify_only`` or ``popup``."""
    normalized = str(delivery or 'default').strip().lower()
    if normalized in WORKFLOW_ALERT_RESOLVED_DELIVERIES:
        return normalized
    return get_default_alert_delivery(severity)


def normalize_alert_flag(value):
    """Read a stored or posted on/off value the way ``enabled`` has always been read."""
    if isinstance(value, str):
        return value.strip().lower() in {'1', 'true', 'yes', 'on'}
    return bool(value)


def resolve_alert_option(value, order):
    """Return a supported option from ``order``, or its default (the first) when unsupported.

    Used when reading rules and alerts that were already saved, so a damaged value falls back
    quietly; the save path rejects it instead.
    """
    normalized = str(value or '').strip().lower()
    return normalized if normalized in order else order[0]


def strongest_alert_option(values, order):
    """Return the strongest supported value in ``values`` by its position in ``order``."""
    strongest = 0
    for value in values:
        normalized = str(value or '').strip().lower()
        if normalized in order:
            strongest = max(strongest, order.index(normalized))
    return order[strongest]


def alert_options_need_popup(require_acknowledgment, sound, size):
    """Return True when an alert's options only make sense as a pop-up."""
    return (
        bool(require_acknowledgment)
        or sound != WORKFLOW_ALERT_DEFAULT_SOUND
        or size != WORKFLOW_ALERT_DEFAULT_SIZE
    )


def _truncate(text, limit):
    normalized = str(text or '')
    if len(normalized) <= limit:
        return normalized
    return normalized[:limit].rstrip() + '…'


def _normalize_reason(text):
    return _truncate(' '.join(str(text or '').split()), WORKFLOW_ALERT_REASON_MAX_LENGTH)


def _normalize_legacy_alert_priority(value):
    normalized = str(value or 'none').strip().lower() or 'none'
    if normalized not in WORKFLOW_ALERT_LEGACY_PRIORITIES:
        raise WorkflowAlertValidationError('Alert priority must be none, low, medium or high.')
    return normalized


def validate_alert_regex(pattern):
    """Compile a user supplied regex, rejecting oversized or backtracking-prone patterns."""
    normalized = str(pattern or '').strip()
    if not normalized:
        raise ValueError('Alert rule regex pattern is required.')
    if len(normalized) > WORKFLOW_ALERT_REGEX_MAX_LENGTH:
        raise ValueError(
            f'Alert rule regex pattern must be {WORKFLOW_ALERT_REGEX_MAX_LENGTH} characters or fewer.'
        )
    if _NESTED_QUANTIFIER_PATTERN.search(normalized):
        raise ValueError('Alert rule regex pattern uses nested quantifiers that are not allowed.')

    try:
        return re.compile(normalized, re.IGNORECASE | re.MULTILINE)
    except re.error as exc:
        raise ValueError(f'Alert rule regex pattern is invalid: {exc}') from exc


# Save-path validation. Every failure below raises a reviewed, data-free
# WorkflowAlertValidationError naming the 1-based rule position, never user text.

def _or_list(values):
    """Render ``('a', 'b', 'c')`` as ``a, b or c`` for a reviewed message."""
    values = list(values)
    return f"{', '.join(values[:-1])} or {values[-1]}" if len(values) > 1 else ''.join(values)


def _validate_rule_regex(pattern, position):
    """Check a saved regex with reviewed messages; the run-time check is ``validate_alert_regex``."""
    if not pattern:
        raise WorkflowAlertValidationError(f'Alert rule {position} needs a regex pattern.')
    if len(pattern) > WORKFLOW_ALERT_REGEX_MAX_LENGTH:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} regex pattern must be {WORKFLOW_ALERT_REGEX_MAX_LENGTH} characters or fewer.'
        )
    if _NESTED_QUANTIFIER_PATTERN.search(pattern):
        raise WorkflowAlertValidationError(
            f'Alert rule {position} regex pattern uses nested quantifiers, which are not allowed.'
        )
    try:
        validate_alert_regex(pattern)
    except ValueError as exc:
        # The compiler's text describes the caller's pattern, so it is never returned.
        raise WorkflowAlertValidationError(
            f'Alert rule {position} regex pattern is not a valid regular expression.'
        ) from exc


def _normalize_match_values(values, position):
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        raise WorkflowAlertValidationError(f'Alert rule {position} match values must be a list of text.')

    normalized_values = []
    for raw_value in values:
        normalized_value = str(raw_value or '').strip()
        if not normalized_value:
            continue
        if len(normalized_value) > WORKFLOW_ALERT_TEXT_VALUE_MAX_LENGTH:
            raise WorkflowAlertValidationError(
                f'Alert rule {position} match values must each be '
                f'{WORKFLOW_ALERT_TEXT_VALUE_MAX_LENGTH} characters or fewer.'
            )
        if normalized_value not in normalized_values:
            normalized_values.append(normalized_value)

    if not normalized_values:
        raise WorkflowAlertValidationError(f'Alert rule {position} needs at least one match value.')
    if len(normalized_values) > WORKFLOW_ALERT_MAX_TEXT_VALUES:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} can match up to {WORKFLOW_ALERT_MAX_TEXT_VALUES} values.'
        )
    return normalized_values


def _normalize_status_list(values, allowed_statuses, position, kind):
    """Normalize ``run`` or ``task`` statuses for the rule at ``position``."""
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        raise WorkflowAlertValidationError(f'Alert rule {position} {kind} statuses must be a list.')

    normalized_values = []
    for raw_value in values:
        normalized_value = str(raw_value or '').strip().lower()
        if not normalized_value:
            continue
        if normalized_value not in allowed_statuses:
            raise WorkflowAlertValidationError(f'Alert rule {position} has an unsupported {kind} status.')
        if normalized_value not in normalized_values:
            normalized_values.append(normalized_value)

    if not normalized_values:
        raise WorkflowAlertValidationError(f'Alert rule {position} needs at least one {kind} status.')
    return normalized_values


def _normalize_alert_rule_scope(raw_scope, task_ids=None, position=1):
    raw_scope = raw_scope if isinstance(raw_scope, dict) else {}
    scope_type = str(raw_scope.get('type') or 'final').strip().lower() or 'final'
    if scope_type not in WORKFLOW_ALERT_SCOPE_TYPES:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} must look at the final output, any task output, or a specific task.'
        )

    task_id = str(raw_scope.get('task_id') or '').strip()
    if scope_type != 'task':
        return {'type': scope_type, 'task_id': ''}

    if not task_id:
        raise WorkflowAlertValidationError(f'Alert rule {position} needs a task to watch.')
    if task_ids is not None and task_id not in set(task_ids):
        raise WorkflowAlertValidationError(
            f'Alert rule {position} watches a task that is no longer in this workflow.'
        )
    return {'type': scope_type, 'task_id': task_id}


def _is_finite_number(value):
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _normalize_record_value_condition(raw_condition, position):
    field = str(raw_condition.get('field') or '').strip()
    if not field:
        raise WorkflowAlertValidationError(f'Alert rule {position} needs the name of the record field to compare.')
    if len(field) > WORKFLOW_ALERT_RECORD_FIELD_MAX_LENGTH:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} record field must be {WORKFLOW_ALERT_RECORD_FIELD_MAX_LENGTH} characters or fewer.'
        )
    comparison = str(raw_condition.get('operator') or '').strip().lower()
    if comparison not in WORKFLOW_ALERT_RECORD_OPERATORS:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} record comparison must be {_or_list(tuple(WORKFLOW_ALERT_RECORD_OPERATORS))}.'
        )
    value = raw_condition.get('value')
    if type(value) is bool:
        if comparison not in WORKFLOW_ALERT_BOOLEAN_RECORD_OPERATORS:
            raise WorkflowAlertValidationError(
                f'Alert rule {position} can only compare true or false with equal to or not equal to.'
            )
    elif not _is_finite_number(value):
        raise WorkflowAlertValidationError(f'Alert rule {position} needs a number, true or false to compare with.')
    return {'type': 'record_value', 'field': field, 'operator': comparison, 'value': value}


def _normalize_alert_condition(raw_condition, task_ids=None, position=1):
    raw_condition = raw_condition if isinstance(raw_condition, dict) else {}
    condition_type = str(raw_condition.get('type') or '').strip().lower()
    if condition_type not in WORKFLOW_ALERT_CONDITION_TYPES:
        raise WorkflowAlertValidationError(f'Alert rule {position} has an unsupported condition type.')

    if condition_type == 'run_status':
        return {
            'type': condition_type,
            'statuses': _normalize_status_list(
                raw_condition.get('statuses'), WORKFLOW_ALERT_RUN_STATUSES, position, 'run',
            ),
        }

    if condition_type == 'task_status':
        return {
            'type': condition_type,
            'statuses': _normalize_status_list(
                raw_condition.get('statuses'), WORKFLOW_ALERT_TASK_STATUSES, position, 'task',
            ),
        }

    if condition_type == 'text_match':
        match_mode = str(raw_condition.get('mode') or 'contains_any').strip().lower() or 'contains_any'
        if match_mode not in WORKFLOW_ALERT_TEXT_MATCH_MODES:
            raise WorkflowAlertValidationError(
                f'Alert rule {position} text match must be contains_any, contains_all, not_contains or regex.'
            )

        if match_mode == 'regex':
            pattern = str(raw_condition.get('pattern') or '').strip()
            _validate_rule_regex(pattern, position)
            return {
                'type': condition_type,
                'mode': match_mode,
                'pattern': pattern,
                'values': [],
                'case_sensitive': False,
            }

        return {
            'type': condition_type,
            'mode': match_mode,
            'pattern': '',
            'values': _normalize_match_values(raw_condition.get('values'), position),
            'case_sensitive': bool(raw_condition.get('case_sensitive')),
        }

    if condition_type == 'record_value':
        return _normalize_record_value_condition(raw_condition, position)

    if condition_type == 'file_sync':
        outcome = str(raw_condition.get('outcome') or '').strip().lower()
        if outcome not in WORKFLOW_ALERT_FILE_SYNC_OUTCOMES:
            raise WorkflowAlertValidationError(
                f'Alert rule {position} File Sync result must be changes_found, no_changes or sync_failed.'
            )
        return {'type': condition_type, 'outcome': outcome}

    if condition_type == 'no_output':
        return {'type': condition_type}

    if condition_type == 'model_evaluation':
        prompt = str(raw_condition.get('prompt') or '').strip()
        if not prompt:
            raise WorkflowAlertValidationError(f'Alert rule {position} needs a condition for the model to judge.')
        if len(prompt) > WORKFLOW_ALERT_EVALUATION_PROMPT_MAX_LENGTH:
            raise WorkflowAlertValidationError(
                f'Alert rule {position} model condition must be '
                f'{WORKFLOW_ALERT_EVALUATION_PROMPT_MAX_LENGTH} characters or fewer.'
            )
        return {'type': condition_type, 'prompt': prompt}

    signal_name = str(raw_condition.get('signal_name') or '').strip()
    if len(signal_name) > WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} signal name must be {WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH} characters or fewer.'
        )
    return {
        'type': condition_type,
        'signal_name': signal_name,
        'min_severity': normalize_alert_severity(raw_condition.get('min_severity'), default='info'),
    }


def _record_value_text(value):
    """Write a rule's number or boolean the way both editors do."""
    if type(value) is bool:
        return 'true' if value else 'false'
    if not value:
        return '0'
    text = format(Decimal(str(value)), 'f')
    return text.rstrip('0').rstrip('.') if '.' in text else text


def _record_comparison_text(condition):
    comparison = WORKFLOW_ALERT_RECORD_OPERATORS.get(condition.get('operator'), 'compared with')
    return f"{comparison} {_record_value_text(condition.get('value'))}"


def describe_alert_condition(condition):
    """Return a short human readable description of a normalized condition."""
    condition = condition if isinstance(condition, dict) else {}
    condition_type = str(condition.get('type') or '').strip().lower()
    label = WORKFLOW_ALERT_CONDITION_LABELS.get(condition_type, 'Condition')

    if condition_type == 'run_status':
        return f"{label} is {', '.join(condition.get('statuses') or [])}"
    if condition_type == 'task_status':
        return f"{label} is {', '.join(condition.get('statuses') or [])}"
    if condition_type == 'text_match':
        if condition.get('mode') == 'regex':
            return f"{label} matches /{condition.get('pattern')}/"
        mode_labels = {
            'contains_any': 'contains any of',
            'contains_all': 'contains all of',
            'not_contains': 'does not contain',
        }
        mode_label = mode_labels.get(condition.get('mode'), 'contains')
        return f"{label} {mode_label} {', '.join(condition.get('values') or [])}"
    if condition_type == 'record_value':
        value = condition.get('value')
        if not condition.get('field') or not (type(value) is bool or _is_finite_number(value)):
            return label
        return f"{label}: {condition['field']} is {_record_comparison_text(condition)}"
    if condition_type == 'file_sync':
        return f"{label} is {condition.get('outcome')}"
    if condition_type == 'model_evaluation':
        return f"{label}: {condition.get('prompt')}"
    if condition_type == 'agent_signal':
        signal_name = condition.get('signal_name')
        if signal_name:
            return f"{label} named {signal_name}"
        return label
    return label


def _normalize_rule_option(raw_rule, key, order, position, label):
    """Read one pop-up option on the save path, rejecting unsupported values by position."""
    value = str(raw_rule.get(key) or order[0]).strip().lower() or order[0]
    if value not in order:
        raise WorkflowAlertValidationError(f'Alert rule {position} {label} must be {_or_list(order)}.')
    return value


def normalize_alert_rule(raw_rule, task_ids=None, index=0, workflow_scope=None):
    """Normalize and validate a single alert rule.

    ``workflow_scope`` is ``'personal'`` or ``'group'`` when the caller knows where the workflow
    lives; ``None`` skips the check that only group workflows can alert the whole group.
    """
    position = index + 1
    if not isinstance(raw_rule, dict):
        raise WorkflowAlertValidationError(f'Alert rule {position} is invalid.')

    condition = _normalize_alert_condition(raw_rule.get('condition'), task_ids=task_ids, position=position)
    scope = _normalize_alert_rule_scope(raw_rule.get('scope'), task_ids=task_ids, position=position)

    if condition['type'] == 'record_value' and scope['type'] != 'task':
        raise WorkflowAlertValidationError(f'Alert rule {position} must look at the task that calculates the records.')

    name = str(raw_rule.get('name') or '').strip()
    if not name:
        name = describe_alert_condition(condition)
    if len(name) > WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} name must be {WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH} characters or fewer.'
        )

    delivery = str(raw_rule.get('delivery') or 'default').strip().lower() or 'default'
    if delivery not in WORKFLOW_ALERT_DELIVERIES:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} delivery must be default, notify_only or popup.'
        )

    severity = str(raw_rule.get('severity') or WORKFLOW_ALERT_DEFAULT_SEVERITY).strip().lower()
    if severity not in WORKFLOW_ALERT_SEVERITIES:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} severity must be {_or_list(WORKFLOW_ALERT_SEVERITY_ORDER)}.'
        )

    enabled = raw_rule.get('enabled', True)
    if isinstance(enabled, str):
        enabled = enabled.strip().lower() in {'1', 'true', 'yes', 'on'}

    require_acknowledgment = normalize_alert_flag(raw_rule.get('require_acknowledgment', False))
    sound = _normalize_rule_option(raw_rule, 'sound', WORKFLOW_ALERT_SOUND_ORDER, position, 'sound')
    size = _normalize_rule_option(raw_rule, 'size', WORKFLOW_ALERT_SIZE_ORDER, position, 'size')
    audience = _normalize_rule_option(raw_rule, 'audience', WORKFLOW_ALERT_AUDIENCE_ORDER, position, 'audience')
    if (
        audience == 'group'
        and workflow_scope in WORKFLOW_ALERT_WORKFLOW_SCOPES
        and workflow_scope != 'group'
    ):
        raise WorkflowAlertValidationError(
            f'Alert rule {position} can alert the whole group only in a group workflow.'
        )
    if (
        resolve_alert_delivery(severity, delivery) == 'notify_only'
        and alert_options_need_popup(require_acknowledgment, sound, size)
    ):
        raise WorkflowAlertValidationError(
            f'Alert rule {position} must pop up to require acknowledgment, play a sound or change its size.'
        )
    if sound == 'repeat' and not require_acknowledgment:
        raise WorkflowAlertValidationError(
            f'Alert rule {position} can repeat its sound only when it requires acknowledgment.'
        )

    normalized_rule = {
        'id': str(raw_rule.get('id') or '').strip() or str(uuid.uuid4()),
        'name': name,
        'enabled': bool(enabled),
        'severity': severity,
        'delivery': delivery,
    }
    # Pop-up options are stored only when they differ from the default, so rules saved before
    # they existed keep exactly the shape they had.
    if require_acknowledgment:
        normalized_rule['require_acknowledgment'] = True
    if sound != WORKFLOW_ALERT_DEFAULT_SOUND:
        normalized_rule['sound'] = sound
    if size != WORKFLOW_ALERT_DEFAULT_SIZE:
        normalized_rule['size'] = size
    if audience != WORKFLOW_ALERT_DEFAULT_AUDIENCE:
        normalized_rule['audience'] = audience
    normalized_rule.update({
        'scope': scope,
        'condition': condition,
        'order': index + 1,
    })
    return normalized_rule


def normalize_alert_rules(raw_rules, task_ids=None, workflow_scope=None):
    """Normalize a list of alert rules, enforcing the rule limit and unique ids."""
    if raw_rules is None:
        return []
    if not isinstance(raw_rules, list):
        raise WorkflowAlertValidationError('Alert rules must be a list.')
    if len(raw_rules) > WORKFLOW_ALERT_MAX_RULES:
        raise WorkflowAlertValidationError(f'A workflow can have up to {WORKFLOW_ALERT_MAX_RULES} alert rules.')

    normalized_rules = []
    seen_rule_ids = set()
    for index, raw_rule in enumerate(raw_rules):
        normalized_rule = normalize_alert_rule(
            raw_rule,
            task_ids=task_ids,
            index=index,
            workflow_scope=workflow_scope,
        )
        if normalized_rule['id'] in seen_rule_ids:
            normalized_rule['id'] = str(uuid.uuid4())
        seen_rule_ids.add(normalized_rule['id'])
        normalized_rules.append(normalized_rule)
    return normalized_rules


def _normalize_alert_evaluation(raw_evaluation):
    raw_evaluation = raw_evaluation if isinstance(raw_evaluation, dict) else {}
    on_error = str(raw_evaluation.get('on_error') or 'skip').strip().lower() or 'skip'
    if on_error not in WORKFLOW_ALERT_EVALUATION_ERROR_MODES:
        raise WorkflowAlertValidationError(
            'Choose skip or alert for conditions that cannot be checked.'
        )
    return {'on_error': on_error}


def build_legacy_alert_rules(alert_priority):
    """Build the editable rules that reproduce the legacy alert-on-every-run behavior.

    Legacy alerts always opened the modal regardless of priority, so the migrated
    rules pin ``delivery`` to ``popup`` instead of inheriting the severity default.
    """
    normalized_priority = _normalize_legacy_alert_priority(alert_priority)
    if normalized_priority == 'none':
        return []

    return [
        {
            'id': 'legacy-run-failed',
            'name': 'Run failed',
            'enabled': True,
            'severity': 'high',
            'delivery': 'popup',
            'scope': {'type': 'final', 'task_id': ''},
            'condition': {'type': 'run_status', 'statuses': ['failed']},
            'order': 1,
        },
        {
            'id': 'legacy-run-completed',
            'name': 'Run completed',
            'enabled': True,
            'severity': normalized_priority,
            'delivery': 'popup',
            'scope': {'type': 'final', 'task_id': ''},
            'condition': {'type': 'run_status', 'statuses': ['completed']},
            'order': 2,
        },
    ]


def resolve_workflow_alert_config(workflow):
    """Return the effective alert configuration for a workflow document.

    Workflows saved before alert rules existed only carry ``alert_priority``. They
    are migrated on read so they keep alerting exactly as before without needing a
    stored data migration.
    """
    workflow = workflow if isinstance(workflow, dict) else {}
    stored_rules = workflow.get('alert_rules') if isinstance(workflow.get('alert_rules'), list) else None
    stored_mode = str(workflow.get('alert_mode') or '').strip().lower()
    alert_priority = str(workflow.get('alert_priority') or 'none').strip().lower()
    if alert_priority not in WORKFLOW_ALERT_LEGACY_PRIORITIES:
        alert_priority = 'none'

    if stored_mode in WORKFLOW_ALERT_MODES:
        mode = stored_mode
        rules = stored_rules or []
    elif stored_rules:
        mode = 'rules'
        rules = stored_rules
    elif alert_priority != 'none':
        mode = 'rules'
        rules = build_legacy_alert_rules(alert_priority)
    else:
        mode = 'off'
        rules = []

    evaluation = workflow.get('alert_evaluation') if isinstance(workflow.get('alert_evaluation'), dict) else {}
    return {
        'alert_mode': mode,
        'alert_priority': alert_priority,
        'alert_rules': rules,
        'alert_evaluation': {
            'on_error': str(evaluation.get('on_error') or 'skip').strip().lower() or 'skip',
        },
    }


def enabled_record_value_rules(workflow):
    """The enabled rules that compare a task's calculated records, when alerts run on rules."""
    config = resolve_workflow_alert_config(workflow)
    if config['alert_mode'] != 'rules':
        return []
    return [
        rule for rule in config['alert_rules']
        if isinstance(rule, dict) and rule.get('enabled', True)
        and isinstance(rule.get('condition'), dict) and rule['condition'].get('type') == 'record_value'
    ]


def describe_required_record_fields(workflow, task_id):
    """The columns a task's record value rules compare, as text for its request, or '' for none.

    The calculation names its own columns while the task runs, so the rule's field is stated to it.
    Whether the records have the field is then read from the retained result, never assumed.
    """
    fields = {}
    for rule in enabled_record_value_rules(workflow):
        if (rule.get('scope') or {}).get('task_id') == task_id:
            condition = rule['condition']
            fields[condition.get('field')] = 'true or false' if type(condition.get('value')) is bool else 'number'
    if not fields:
        return ''
    lines = '\n'.join(f'- {json.dumps(field, ensure_ascii=False)} ({kind})' for field, kind in fields.items())
    return f'[Required record fields]\n{WORKFLOW_ALERT_REQUIRED_RECORD_FIELDS_NOTE}\n{lines}'


def normalize_workflow_alert_settings(workflow_data, existing_workflow=None, task_ids=None, workflow_scope=None):
    """Normalize the alert fields for a workflow save request.

    Returns a dict with ``alert_mode``, ``alert_priority``, ``alert_rules`` and
    ``alert_evaluation`` ready to persist on the workflow document. ``workflow_scope``
    (``'personal'`` or ``'group'``) lets the rules sent with the request be checked against
    where the workflow lives; stored rules that were not sent are carried over unchecked,
    as their task references already are.
    """
    workflow_data = workflow_data if isinstance(workflow_data, dict) else {}
    existing_workflow = existing_workflow if isinstance(existing_workflow, dict) else {}
    existing_config = resolve_workflow_alert_config(existing_workflow)
    if workflow_scope not in WORKFLOW_ALERT_WORKFLOW_SCOPES:
        workflow_scope = None

    alert_priority = _normalize_legacy_alert_priority(
        workflow_data.get('alert_priority', existing_config.get('alert_priority', 'none'))
    )

    if 'alert_rules' in workflow_data:
        alert_rules = normalize_alert_rules(
            workflow_data.get('alert_rules'),
            task_ids=task_ids,
            workflow_scope=workflow_scope,
        )
    else:
        alert_rules = normalize_alert_rules(existing_config.get('alert_rules'), task_ids=None)

    if 'alert_mode' in workflow_data:
        alert_mode = str(workflow_data.get('alert_mode') or '').strip().lower()
        if alert_mode not in WORKFLOW_ALERT_MODES:
            raise WorkflowAlertValidationError('Alert mode must be off, every_run or rules.')
    elif 'alert_rules' in workflow_data:
        alert_mode = 'rules' if alert_rules else 'off'
    else:
        alert_mode = existing_config.get('alert_mode') or 'off'
        if alert_mode == 'off' and alert_priority != 'none' and not alert_rules:
            # Clients that predate alert rules only send alert_priority, so keep
            # them alerting by materializing the equivalent editable rules.
            alert_rules = normalize_alert_rules(build_legacy_alert_rules(alert_priority))
            alert_mode = 'rules'

    if alert_mode == 'rules' and not alert_rules:
        raise WorkflowAlertValidationError('Add at least one alert rule, or choose a different alert mode.')
    if alert_mode == 'every_run' and alert_priority == 'none':
        raise WorkflowAlertValidationError(
            'Choose a pop-up priority for alerts on every run, or choose a different alert mode.'
        )

    if 'alert_evaluation' in workflow_data:
        alert_evaluation = _normalize_alert_evaluation(workflow_data.get('alert_evaluation'))
    else:
        alert_evaluation = _normalize_alert_evaluation(existing_config.get('alert_evaluation'))

    return {
        'alert_mode': alert_mode,
        'alert_priority': alert_priority,
        'alert_rules': alert_rules,
        'alert_evaluation': alert_evaluation,
    }


def normalize_agent_alert_signal(raw_signal):
    """Normalize an alert signal raised by an agent during a workflow run."""
    raw_signal = raw_signal if isinstance(raw_signal, dict) else {}
    title = _truncate(' '.join(str(raw_signal.get('title') or '').split()), WORKFLOW_ALERT_RULE_NAME_MAX_LENGTH)
    return {
        'severity': normalize_alert_severity(raw_signal.get('severity'), default='medium'),
        'signal_name': str(raw_signal.get('signal_name') or '').strip(),
        'title': title,
        'reason': _normalize_reason(raw_signal.get('reason')),
    }


def build_workflow_alert_facts(workflow, run_record, execution_result=None, records_reader=None):
    """Collect everything the rule engine needs from a finished run.

    ``records_reader`` is an optional ``read(reference, field) -> values`` callable, injected as
    ``model_evaluator`` is, that opens the records a record value rule compares.
    """
    workflow = workflow if isinstance(workflow, dict) else {}
    run_record = run_record if isinstance(run_record, dict) else {}
    execution_result = execution_result if isinstance(execution_result, dict) else {}

    run_status = str(run_record.get('status') or '').strip().lower() or 'completed'
    # Each task's whole output, as the runner hands it to the rules for this run only
    # (`alert_task_outputs`, from 1.0.307). The run record's saved task results hold a
    # short preview, never the output, so they are not a source for rules.
    alert_task_outputs = execution_result.get('alert_task_outputs')
    if not isinstance(alert_task_outputs, list):
        alert_task_outputs = []

    task_outputs = []
    for index, task_output in enumerate(alert_task_outputs):
        if not isinstance(task_output, dict):
            continue
        task_outputs.append({
            'task_id': str(task_output.get('task_id') or '').strip(),
            'task_name': str(task_output.get('task_name') or '').strip() or f'Task {index + 1}',
            'status': str(task_output.get('status') or '').strip().lower(),
            'output': str(task_output.get('output') or '').strip(),
            'error': str(task_output.get('error') or '').strip(),
            # References to the records the task's calculation retained, never their values.
            'record_sets': list(task_output.get('record_sets') or []),
        })

    try:
        task_error_count = int(execution_result.get('task_error_count') or run_record.get('task_error_count') or 0)
    except (TypeError, ValueError):
        task_error_count = 0
    if not task_error_count:
        task_error_count = sum(1 for item in task_outputs if item.get('status') == 'failed')

    effective_statuses = {run_status}
    if run_status == 'completed' and task_error_count:
        effective_statuses.add('completed_with_task_errors')

    file_sync = run_record.get('file_sync') if isinstance(run_record.get('file_sync'), dict) else {}
    if not file_sync and isinstance(execution_result.get('file_sync'), dict):
        file_sync = execution_result.get('file_sync')

    raw_signals = execution_result.get('agent_alert_signals')
    if not isinstance(raw_signals, list):
        raw_signals = []

    # The run's whole final reply; the saved 220-character preview is never judged in its place.
    final_output = str(execution_result.get('reply') or '').strip()

    return {
        'workflow_id': str(workflow.get('id') or '').strip(),
        'workflow_name': str(workflow.get('name') or 'Workflow').strip() or 'Workflow',
        'run_id': str(run_record.get('id') or '').strip(),
        'run_status': run_status,
        'effective_run_statuses': effective_statuses,
        'success': bool(run_record.get('success')),
        'error': str(run_record.get('error') or '').strip(),
        'final_output': final_output,
        'task_outputs': task_outputs,
        'task_error_count': task_error_count,
        'records_reader': records_reader,
        'file_sync': file_sync,
        'file_sync_outcome': _resolve_file_sync_outcome(file_sync),
        'agent_signals': [normalize_agent_alert_signal(signal) for signal in raw_signals],
        'trigger_source': str(run_record.get('trigger_source') or 'manual').strip() or 'manual',
    }


def _resolve_file_sync_outcome(file_sync):
    file_sync = file_sync if isinstance(file_sync, dict) else {}
    if not file_sync:
        return ''
    if file_sync.get('error') or str(file_sync.get('status') or '').strip().lower() == 'failed':
        return 'sync_failed'

    changed_documents = file_sync.get('changed_documents')
    changed_count = len(changed_documents) if isinstance(changed_documents, list) else 0
    if not changed_count:
        try:
            changed_count = int(file_sync.get('changed_document_count') or 0)
        except (TypeError, ValueError):
            changed_count = 0
    return 'changes_found' if changed_count else 'no_changes'


def _collect_scoped_texts(facts, scope):
    scope = scope if isinstance(scope, dict) else {}
    scope_type = str(scope.get('type') or 'final').strip().lower()
    task_outputs = facts.get('task_outputs') or []

    if scope_type == 'task':
        task_id = str(scope.get('task_id') or '').strip()
        return [
            (item.get('task_name') or 'Task', item.get('output') or '')
            for item in task_outputs
            if item.get('task_id') == task_id
        ]

    if scope_type == 'any_task':
        return [(item.get('task_name') or 'Task', item.get('output') or '') for item in task_outputs]

    return [('Final output', facts.get('final_output') or '')]


def _collect_scoped_tasks(facts, scope):
    scope = scope if isinstance(scope, dict) else {}
    scope_type = str(scope.get('type') or 'final').strip().lower()
    task_outputs = facts.get('task_outputs') or []
    if scope_type == 'task':
        task_id = str(scope.get('task_id') or '').strip()
        return [item for item in task_outputs if item.get('task_id') == task_id]
    return list(task_outputs)


def _evaluate_run_status_condition(condition, facts):
    statuses = set(condition.get('statuses') or [])
    matched_statuses = sorted(statuses & set(facts.get('effective_run_statuses') or set()))
    if not matched_statuses:
        return None

    category = 'failure' if set(matched_statuses) & WORKFLOW_ALERT_FAILURE_RUN_STATUSES else 'alert'
    return {
        'reason': f"Run status is {', '.join(matched_statuses)}",
        'category': category,
    }


def _evaluate_task_status_condition(condition, facts, scope):
    statuses = set(condition.get('statuses') or [])
    matched_tasks = [
        item for item in _collect_scoped_tasks(facts, scope)
        if item.get('status') in statuses
    ]
    if not matched_tasks:
        return None

    task_names = ', '.join(item.get('task_name') or 'Task' for item in matched_tasks[:3])
    matched_statuses = {item.get('status') for item in matched_tasks}
    return {
        'reason': f"Task status {', '.join(sorted(matched_statuses))} for {task_names}",
        'category': 'failure' if 'failed' in matched_statuses else 'alert',
    }


class WorkflowAlertRuleNotEvaluated(Exception):
    """A rule whose condition could not be checked on its whole input, with a reviewed reason code."""

    def __init__(self, reason_code):
        super().__init__(reason_code)
        self.reason_code = reason_code


class WorkflowAlertInputExceedsModel(Exception):
    """Raised by a model evaluator when the whole judging request does not fit its model's budget.

    ``audit`` is the context budget audit of the refused request: counts and closed codes only.
    """

    def __init__(self, audit=None):
        super().__init__(WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE)
        self.audit = audit if isinstance(audit, dict) else {}


def _evaluate_text_match_condition(condition, facts, scope):
    candidates = [(label, text) for label, text in _collect_scoped_texts(facts, scope) if text]
    match_mode = str(condition.get('mode') or 'contains_any').strip().lower()

    if match_mode == 'regex':
        if any(len(text) > WORKFLOW_ALERT_REGEX_TEXT_LIMIT for _label, text in candidates):
            raise WorkflowAlertRuleNotEvaluated(WORKFLOW_ALERT_REGEX_TEXT_LIMIT_CODE)
        compiled_pattern = validate_alert_regex(condition.get('pattern'))
        for label, text in candidates:
            match = compiled_pattern.search(text)
            if match:
                return {
                    'reason': f"{label} matched pattern /{condition.get('pattern')}/",
                    'category': 'alert',
                }
        return None

    case_sensitive = bool(condition.get('case_sensitive'))
    values = list(condition.get('values') or [])
    comparison_values = values if case_sensitive else [value.lower() for value in values]

    if match_mode == 'not_contains':
        if not candidates:
            return {
                'reason': 'No output contained the configured text',
                'category': 'alert',
            }
        for _label, text in candidates:
            haystack = text if case_sensitive else text.lower()
            if any(value in haystack for value in comparison_values):
                return None
        return {
            'reason': f"No output contained {', '.join(values[:3])}",
            'category': 'alert',
        }

    for label, text in candidates:
        haystack = text if case_sensitive else text.lower()
        matched_values = [
            values[index] for index, value in enumerate(comparison_values) if value in haystack
        ]
        if match_mode == 'contains_all' and len(matched_values) != len(comparison_values):
            continue
        if not matched_values:
            continue
        return {
            'reason': f"{label} contains {', '.join(matched_values[:3])}",
            'category': 'alert',
        }
    return None


def _record_value_not_checked(facts, reason_code, error=None):
    log_event(
        '[WORKFLOW_ALERTS] A record value condition was not checked.',
        extra={
            'workflow_id': facts.get('workflow_id'), 'run_id': facts.get('run_id'), 'reason_code': reason_code,
            **({'error_type': type(error).__name__} if error is not None else {}),
        },
        level=logging.WARNING,
    )
    return WorkflowAlertRuleNotEvaluated(reason_code)


def _evaluate_record_value_condition(condition, facts, scope):
    """Compare one field of every record the task's calculation retained with the rule's value.

    The records are checked whole or not at all. A record without a value in the field does not
    match, and a complete table with no records matches nothing.
    """
    try:
        references = [
            ResultRef.from_dict(record_set.get('reference'))
            for task in _collect_scoped_tasks(facts, scope)
            for record_set in task.get('record_sets') or []
        ]
    except Exception as exc:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORDS_UNAVAILABLE_CODE, exc) from exc
    if not references:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORDS_NONE_CODE)

    field = condition.get('field')
    columns = [
        (reference, column) for reference in references for column in reference.columns if column.name == field
    ]
    if not columns:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORD_FIELD_MISSING_CODE)
    if len(columns) > 1:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORD_FIELD_AMBIGUOUS_CODE)
    reference, column = columns[0]
    if reference.completeness.status != 'complete':
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORDS_INCOMPLETE_CODE)

    threshold = condition.get('value')
    try:
        values = facts['records_reader'](reference, field)
    except Exception as exc:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORDS_UNAVAILABLE_CODE, exc) from exc
    try:
        comparable = comparable_record_values(values, column.value_type, threshold)
    except RecordValueNotComparable as exc:
        raise _record_value_not_checked(facts, WORKFLOW_ALERT_RECORD_VALUE_NOT_COMPARABLE_CODE) from exc

    compare = getattr(operator, {'gte': 'ge', 'lte': 'le'}.get(condition['operator'], condition['operator']))
    limit = threshold if type(threshold) is bool else Decimal(str(threshold))
    matched_count = sum(1 for value in comparable if compare(value, limit))
    if not matched_count:
        return None
    verb = 'has' if matched_count == 1 else 'have'
    noun = 'record' if len(values) == 1 else 'records'
    return {
        'reason': f"{matched_count} of {len(values)} {noun} {verb} {field} {_record_comparison_text(condition)}",
        'category': 'alert',
    }


def _evaluate_file_sync_condition(condition, facts):
    outcome = str(condition.get('outcome') or '').strip().lower()
    if not outcome or outcome != facts.get('file_sync_outcome'):
        return None

    outcome_labels = {
        'changes_found': 'File Sync found changed documents',
        'no_changes': 'File Sync found no changed documents',
        'sync_failed': 'File Sync failed',
    }
    return {
        'reason': outcome_labels.get(outcome, 'File Sync condition met'),
        'category': 'failure' if outcome == 'sync_failed' else 'alert',
    }


def _evaluate_no_output_condition(facts, scope):
    candidates = _collect_scoped_texts(facts, scope)
    if any(str(text or '').strip() for _label, text in candidates):
        return None
    return {
        'reason': 'The run produced no output',
        'category': 'failure',
    }


def _evaluate_agent_signal_condition(condition, facts):
    signal_name = str(condition.get('signal_name') or '').strip().lower()
    min_rank = get_alert_severity_rank(condition.get('min_severity') or 'info')

    for signal in facts.get('agent_signals') or []:
        if signal_name and str(signal.get('signal_name') or '').strip().lower() != signal_name:
            continue
        if get_alert_severity_rank(signal.get('severity')) < min_rank:
            continue
        reason = signal.get('reason') or signal.get('title') or 'The agent raised an alert'
        return {
            'reason': reason,
            'category': 'alert',
            'severity_floor': signal.get('severity'),
        }
    return None


def _evaluate_deterministic_rule(rule, facts):
    condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
    condition_type = str(condition.get('type') or '').strip().lower()
    scope = rule.get('scope') if isinstance(rule.get('scope'), dict) else {}

    if condition_type == 'run_status':
        return _evaluate_run_status_condition(condition, facts)
    if condition_type == 'task_status':
        return _evaluate_task_status_condition(condition, facts, scope)
    if condition_type == 'text_match':
        return _evaluate_text_match_condition(condition, facts, scope)
    if condition_type == 'record_value':
        return _evaluate_record_value_condition(condition, facts, scope)
    if condition_type == 'file_sync':
        return _evaluate_file_sync_condition(condition, facts)
    if condition_type == 'no_output':
        return _evaluate_no_output_condition(facts, scope)
    if condition_type == 'agent_signal':
        return _evaluate_agent_signal_condition(condition, facts)
    return None


def build_model_evaluation_sections(rules, facts):
    """Return the output sections the model judged rules read, and each rule's own section ids.

    A section is one scoped text (the final output, or one task's output), whole. A text two
    rules share is sent once. A rule lists only the sections of its own scope.
    """
    sections = []
    section_ids = {}
    rule_section_ids = {}
    for rule in rules:
        ids = []
        for label, text in _collect_scoped_texts(facts, rule.get('scope')):
            key = (label, text)
            if key not in section_ids:
                section_ids[key] = f'S{len(sections) + 1}'
                sections.append({'id': section_ids[key], 'label': label, 'text': text})
            if section_ids[key] not in ids:
                ids.append(section_ids[key])
        rule_section_ids[rule.get('id')] = ids
    return sections, rule_section_ids


def build_model_evaluation_prompt(rules, facts):
    """Build the single batched prompt used to judge all model-evaluated rules.

    Every section is sent whole: nothing is cut. Whether the request fits is the evaluator's
    model budget to decide (``WorkflowAlertInputExceedsModel``), never a character count here.
    """
    sections, rule_section_ids = build_model_evaluation_sections(rules, facts)

    condition_lines = []
    for rule in rules:
        condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
        ids = rule_section_ids.get(rule.get('id')) or []
        condition_lines.append(
            f"- rule_id: {rule.get('id')}\n"
            f"  sections: {', '.join(ids) if ids else '(none: no output in this scope)'}\n"
            f"  condition: {condition.get('prompt')}"
        )

    section_blocks = [
        f"[{section['id']}] {section['label']}:\n{section['text'] or '(no output was produced)'}"
        for section in sections
    ] or ['(no output was produced)']

    return (
        'You are evaluating the output of an automated workflow run against alert conditions.\n'
        'Decide, for each condition, whether it is met by the workflow output sections that condition lists.\n'
        'Judge each condition only on its own listed sections. A condition that lists no sections had no output.\n'
        'Respond with ONLY a JSON object and no markdown, using exactly this shape:\n'
        '{"results": [{"rule_id": "<id>", "matched": true, "reason": "<one short sentence>"}]}\n\n'
        f"Workflow: {facts.get('workflow_name')}\n"
        f"Run status: {facts.get('run_status')}\n\n"
        '--- WORKFLOW OUTPUT ---\n'
        f"{chr(10).join(section_blocks)}\n"
        '--- END WORKFLOW OUTPUT ---\n\n'
        'Conditions:\n'
        f"{chr(10).join(condition_lines)}\n"
    )


def _model_evaluation_input(rules, facts, audit=None):
    """Counts that say what the model judged rules read: never content."""
    sections, _ids = build_model_evaluation_sections(rules, facts)
    described = {
        'sections': len(sections),
        'characters': sum(len(section['text']) for section in sections),
    }
    audit = audit if isinstance(audit, dict) else {}
    for key in ('input_tokens', 'input_budget_tokens'):
        if type(audit.get(key)) is int:
            described[key] = audit[key]
    if isinstance(audit.get('limit_status'), str):
        described['limit_status'] = audit['limit_status']
    return described


def parse_model_evaluation_response(response_text):
    """Parse the JSON verdict payload returned for model-evaluated conditions."""
    normalized_text = str(response_text or '').strip()
    if not normalized_text:
        raise ValueError('Model evaluation returned an empty response.')

    try:
        payload = json.loads(normalized_text)
    except (TypeError, ValueError):
        start_index = normalized_text.find('{')
        end_index = normalized_text.rfind('}')
        if start_index == -1 or end_index <= start_index:
            raise ValueError('Model evaluation response was not valid JSON.')
        try:
            payload = json.loads(normalized_text[start_index:end_index + 1])
        except (TypeError, ValueError) as exc:
            raise ValueError('Model evaluation response was not valid JSON.') from exc

    if not isinstance(payload, dict):
        raise ValueError('Model evaluation response was not a JSON object.')

    raw_results = payload.get('results')
    if not isinstance(raw_results, list):
        raise ValueError('Model evaluation response did not include a results list.')

    verdicts = {}
    for raw_result in raw_results:
        if not isinstance(raw_result, dict):
            continue
        rule_id = str(raw_result.get('rule_id') or '').strip()
        if not rule_id:
            continue
        matched = raw_result.get('matched')
        if isinstance(matched, str):
            matched = matched.strip().lower() in {'1', 'true', 'yes'}
        verdicts[rule_id] = {
            'matched': bool(matched),
            'reason': _normalize_reason(raw_result.get('reason')),
        }
    return verdicts


def _build_match(rule, evaluation, source='rule'):
    severity = normalize_alert_severity(rule.get('severity'))
    severity_floor = evaluation.get('severity_floor')
    if severity_floor and get_alert_severity_rank(severity_floor) > get_alert_severity_rank(severity):
        severity = normalize_alert_severity(severity_floor)

    condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
    match = {
        'rule_id': rule.get('id'),
        'rule_name': rule.get('name'),
        'severity': severity,
        'delivery': rule.get('delivery') or 'default',
        'require_acknowledgment': normalize_alert_flag(rule.get('require_acknowledgment', False)),
        'sound': resolve_alert_option(rule.get('sound'), WORKFLOW_ALERT_SOUND_ORDER),
        'size': resolve_alert_option(rule.get('size'), WORKFLOW_ALERT_SIZE_ORDER),
        'audience': resolve_alert_option(rule.get('audience'), WORKFLOW_ALERT_AUDIENCE_ORDER),
        'condition_type': str(condition.get('type') or '').strip().lower(),
        'reason': _normalize_reason(evaluation.get('reason')),
        'category': evaluation.get('category') or 'alert',
        'order': rule.get('order') or 0,
        'source': source,
    }
    if evaluation.get('reason_code') in WORKFLOW_ALERT_UNEVALUATED_MESSAGES:
        match['reason_code'] = evaluation['reason_code']
    return match


def _unevaluated_rule(rule, reason_code):
    condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
    return {
        'rule_id': rule.get('id'),
        'rule_name': rule.get('name'),
        'condition_type': str(condition.get('type') or '').strip().lower(),
        'reason_code': reason_code,
    }


def _build_decision(
    should_alert, mode, matches=None, model_evaluation=None, evaluated_rule_count=0, unevaluated_rules=None,
):
    matches = list(matches or [])
    model_evaluation = model_evaluation or {'used': False, 'state': 'not_needed', 'error': '', 'rule_ids': []}
    unevaluated_rules = list(unevaluated_rules or [])

    if not should_alert or not matches:
        return {
            'should_alert': False,
            'severity': '',
            'category': 'alert',
            'delivery': '',
            'require_acknowledgment': False,
            'sound': WORKFLOW_ALERT_DEFAULT_SOUND,
            'size': WORKFLOW_ALERT_DEFAULT_SIZE,
            'audience': WORKFLOW_ALERT_DEFAULT_AUDIENCE,
            'mode': mode,
            'matched_rules': matches,
            'reasons': [match.get('reason') for match in matches if match.get('reason')],
            'evaluated_rule_count': evaluated_rule_count,
            'model_evaluation': model_evaluation,
            'unevaluated_rules': unevaluated_rules,
        }

    matches.sort(key=lambda match: (-get_alert_severity_rank(match.get('severity')), match.get('order') or 0))
    winning_match = matches[0]
    severity = normalize_alert_severity(winning_match.get('severity'))

    # Severity and category follow the winning rule, but a pop-up option any matched rule asked
    # for is never quietened by a louder rule that did not ask for it.
    require_acknowledgment = any(normalize_alert_flag(match.get('require_acknowledgment')) for match in matches)
    sound = strongest_alert_option((match.get('sound') for match in matches), WORKFLOW_ALERT_SOUND_ORDER)
    size = strongest_alert_option((match.get('size') for match in matches), WORKFLOW_ALERT_SIZE_ORDER)
    audience = strongest_alert_option((match.get('audience') for match in matches), WORKFLOW_ALERT_AUDIENCE_ORDER)
    delivery = resolve_alert_delivery(severity, winning_match.get('delivery'))
    if alert_options_need_popup(require_acknowledgment, sound, size):
        delivery = 'popup'

    return {
        'should_alert': True,
        'severity': severity,
        'category': winning_match.get('category') or 'alert',
        'delivery': delivery,
        'require_acknowledgment': require_acknowledgment,
        'sound': sound,
        'size': size,
        'audience': audience,
        'mode': mode,
        'winning_rule_id': winning_match.get('rule_id'),
        'winning_rule_name': winning_match.get('rule_name'),
        'matched_rules': matches,
        'reasons': [match.get('reason') for match in matches if match.get('reason')],
        'evaluated_rule_count': evaluated_rule_count,
        'model_evaluation': model_evaluation,
        'unevaluated_rules': unevaluated_rules,
    }


def _rule_strengthens_alert_options(rule, matches):
    """Return True when ``rule`` asks for a pop-up option stronger than ``matches`` already give."""
    if (
        normalize_alert_flag(rule.get('require_acknowledgment', False))
        and not any(normalize_alert_flag(match.get('require_acknowledgment')) for match in matches)
    ):
        return True
    for key, order in (
        ('sound', WORKFLOW_ALERT_SOUND_ORDER),
        ('size', WORKFLOW_ALERT_SIZE_ORDER),
        ('audience', WORKFLOW_ALERT_AUDIENCE_ORDER),
    ):
        current = strongest_alert_option((match.get(key) for match in matches), order)
        if order.index(resolve_alert_option(rule.get(key), order)) > order.index(current):
            return True
    return False


def evaluate_workflow_alert_rules(workflow, facts, model_evaluator=None):
    """Decide whether a finished workflow run should raise an alert, and how loudly.

    ``model_evaluator`` is an optional callable taking the batched prompt text and
    returning the raw model response. It is injected so this module stays free of
    model client imports.
    """
    facts = facts if isinstance(facts, dict) else {}
    config = resolve_workflow_alert_config(workflow)
    mode = config.get('alert_mode')

    if mode == 'off':
        return _build_decision(False, mode)

    if mode == 'every_run':
        alert_priority = config.get('alert_priority')
        if alert_priority == 'none' or facts.get('run_status') == 'cancelled':
            return _build_decision(False, mode)

        severity = normalize_alert_severity(alert_priority)
        legacy_match = {
            'rule_id': 'every-run',
            'rule_name': 'Every run',
            'severity': severity,
            'delivery': 'popup',
            'condition_type': 'run_status',
            'reason': f"Workflow run {facts.get('run_status') or 'completed'}",
            'category': 'alert' if facts.get('success') else 'failure',
            'order': 1,
            'source': 'legacy',
        }
        return _build_decision(True, mode, matches=[legacy_match], evaluated_rule_count=1)

    enabled_rules = [
        rule for rule in (config.get('alert_rules') or [])
        if isinstance(rule, dict) and rule.get('enabled', True)
    ]
    if not enabled_rules:
        return _build_decision(False, mode)

    matches = []
    model_rules = []
    unevaluated_rules = []
    unchecked_record_rules = []
    for rule in enabled_rules:
        condition = rule.get('condition') if isinstance(rule.get('condition'), dict) else {}
        if str(condition.get('type') or '').strip().lower() == 'model_evaluation':
            model_rules.append(rule)
            continue
        try:
            evaluation = _evaluate_deterministic_rule(rule, facts)
        except WorkflowAlertRuleNotEvaluated as exc:
            unevaluated_rules.append(_unevaluated_rule(rule, exc.reason_code))
            if str(condition.get('type') or '').strip().lower() == 'record_value':
                unchecked_record_rules.append((rule, exc.reason_code))
            continue
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ALERTS] Alert rule evaluation failed: {exc}',
                extra={
                    'workflow_id': facts.get('workflow_id'),
                    'rule_id': rule.get('id'),
                },
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            continue
        if evaluation:
            matches.append(_build_match(rule, evaluation))

    best_rank = max(
        (get_alert_severity_rank(match.get('severity')) for match in matches),
        default=-1,
    )
    # A model call cannot change the outcome when a deterministic rule already matched at or
    # above a model-evaluated rule's severity and the matches already carry every pop-up
    # option that rule asks for. Options merge across every matched rule, so a lower-severity
    # rule asking for acknowledgment, a louder sound, a larger size or the group still counts.
    pending_model_rules = [
        rule for rule in model_rules
        if get_alert_severity_rank(rule.get('severity')) > best_rank
        or _rule_strengthens_alert_options(rule, matches)
    ]

    model_evaluation_state = {
        'used': False,
        # judged | not_judged | not_needed: whether the model judged rules were read whole.
        'state': 'not_needed',
        'error': '',
        'rule_ids': [rule.get('id') for rule in pending_model_rules],
        'skipped_rule_ids': [
            rule.get('id') for rule in model_rules if rule not in pending_model_rules
        ],
    }
    on_error_alerts = config.get('alert_evaluation', {}).get('on_error') == 'alert'

    def _not_judged(reason_code, message, *, raise_alert):
        model_evaluation_state['state'] = 'not_judged'
        model_evaluation_state['error'] = message
        model_evaluation_state['error_code'] = reason_code
        unevaluated_rules.extend(_unevaluated_rule(rule, reason_code) for rule in pending_model_rules)
        if not raise_alert:
            return
        for rule in pending_model_rules:
            matches.append(_build_match(
                rule,
                {'reason': message, 'reason_code': reason_code, 'category': 'failure'},
                source=(
                    'model_evaluation_error' if reason_code == WORKFLOW_ALERT_EVALUATION_ERROR_CODE
                    else 'model_evaluation_not_judged'
                ),
            ))

    if pending_model_rules and callable(model_evaluator):
        model_evaluation_state['used'] = True
        model_evaluation_state['input'] = _model_evaluation_input(pending_model_rules, facts)
        try:
            prompt = build_model_evaluation_prompt(pending_model_rules, facts)
            verdicts = parse_model_evaluation_response(model_evaluator(prompt))
            model_evaluation_state['state'] = 'judged'
            for rule in pending_model_rules:
                verdict = verdicts.get(rule.get('id')) or {}
                if verdict.get('matched'):
                    matches.append(_build_match(
                        rule,
                        {
                            'reason': verdict.get('reason') or rule.get('name'),
                            'category': 'alert',
                        },
                        source='model_evaluation',
                    ))
        except WorkflowAlertInputExceedsModel as exc:
            # The whole request does not fit the evaluator's model. The rules are not judged on
            # part of the output: they are recorded as not judged, and on_error decides the alert.
            described = _model_evaluation_input(pending_model_rules, facts, exc.audit)
            model_evaluation_state['input'] = described
            log_event(
                '[WORKFLOW_ALERTS] Model evaluated alert conditions were not judged: the output does not fit the model.',
                extra={
                    'workflow_id': facts.get('workflow_id'), 'run_id': facts.get('run_id'),
                    'sections': described['sections'], 'characters': described['characters'],
                    # Telemetry redacts names that mention tokens, so the sizes use the budget log names.
                    'input_size': described.get('input_tokens'), 'input_budget': described.get('input_budget_tokens'),
                    'limit_status': described.get('limit_status'),
                },
                level=logging.WARNING,
            )
            _not_judged(
                WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_CODE, WORKFLOW_ALERT_INPUT_EXCEEDS_MODEL_MESSAGE,
                raise_alert=on_error_alerts,
            )
        except Exception as exc:
            log_event(
                f'[WORKFLOW_ALERTS] Model evaluated alert conditions could not be judged: {exc}',
                extra={'workflow_id': facts.get('workflow_id'), 'run_id': facts.get('run_id')},
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            _not_judged(
                WORKFLOW_ALERT_EVALUATION_ERROR_CODE, WORKFLOW_ALERT_EVALUATION_ERROR_MESSAGE,
                raise_alert=on_error_alerts,
            )
    elif pending_model_rules:
        _not_judged(
            WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_CODE, WORKFLOW_ALERT_EVALUATOR_UNAVAILABLE_MESSAGE,
            raise_alert=False,
        )

    # Added after the model judged rules, so a threshold that was not checked never stands in for
    # a condition a model could still judge (from 1.0.412).
    if on_error_alerts:
        for rule, reason_code in unchecked_record_rules:
            matches.append(_build_match(
                rule,
                {
                    'reason': WORKFLOW_ALERT_UNEVALUATED_MESSAGES[reason_code], 'reason_code': reason_code,
                    'category': 'failure',
                },
                source='record_value_not_checked',
            ))

    return _build_decision(
        bool(matches),
        mode,
        matches=matches,
        model_evaluation=model_evaluation_state,
        evaluated_rule_count=len(enabled_rules),
        unevaluated_rules=unevaluated_rules,
    )


def summarize_alert_decision(decision):
    """Return a short one line summary of an alert decision for logs and activity views."""
    decision = decision if isinstance(decision, dict) else {}
    unevaluated_count = len(decision.get('unevaluated_rules') or [])
    if not decision.get('should_alert'):
        if decision.get('mode') == 'off':
            return 'Alerts are turned off for this workflow.'
        if unevaluated_count:
            noun = 'rule was' if unevaluated_count == 1 else 'rules were'
            return f'No alert rule matched this run; {unevaluated_count} {noun} not checked.'
        return 'No alert rule matched this run.'

    matched_names = [
        match.get('rule_name') for match in decision.get('matched_rules') or []
        if match.get('rule_name')
    ]
    severity = str(decision.get('severity') or '').upper()
    if matched_names:
        return f"{severity} alert triggered by: {', '.join(matched_names)}"
    return f'{severity} alert triggered.'
