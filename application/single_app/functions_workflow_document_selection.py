# functions_workflow_document_selection.py
"""Strict, metadata-only task document selectors shared by preview and execution."""

import copy
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import time
from zoneinfo import ZoneInfo

import regex

from functions_document_action_defaults import MERGE_KIND_EXTENSIONS
from functions_document_status import is_document_processing_failure
from functions_workflow_tagging_policy import is_tagging_action


MAX_RECENT_WINDOW_MINUTES = 365 * 24 * 60
MAX_FILTER_DEPTH = 4
MAX_FILTER_CONDITIONS = 32
MAX_SELECTION_CANDIDATES = 10000
SELECTION_DEADLINE_SECONDS = 30
REGEX_TIMEOUT_SECONDS = 0.02
# Past the limit, matches are only counted for this long, so a refusal can say how many there are.
OVER_LIMIT_COUNT_SECONDS = 3
WINDOW_ROLLING = 'rolling'
WINDOW_SINCE_LAST_RUN = 'since_last_run'
WINDOW_NONE = 'none'
WINDOW_BETWEEN = 'between'
# A since-last-run window whose first run starts with the oldest document in the workspace.
FIRST_RUN_ALL = 'all'
ON_EMPTY_SKIP_RUN = 'skip_run'
DEFAULT_FIRST_RUN_MINUTES = 24 * 60
# An action always stores a window length. A window with no length of its own keeps this one.
DEFAULT_WINDOW_MINUTES = 60
# A document is stamped just before it is written, so the newest seconds are left to the next run.
SINCE_LAST_RUN_SETTLE_SECONDS = 10
# An unfinished document holds the window back for this long, then it is passed over and reported.
UNFINISHED_HOLD_SECONDS = 24 * 60 * 60
# Reading candidates stops here so that opening the chosen documents still fits the deadline.
SINCE_LAST_RUN_SCAN_SECONDS = SELECTION_DEADLINE_SECONDS / 2
FILE_TYPES = (
    'pdf', 'csv', 'xlsx', 'xls', 'xlsm', 'docx', 'doc', 'pptx', 'ppt',
    'txt', 'md', 'json', 'xml', 'html', 'htm', 'tsv', 'png', 'jpg', 'jpeg', 'tiff',
)
TEXT_OPERATORS = ('equals', 'starts_with', 'contains', 'regex')
TAG_VALUE_OPERATORS = ('has_any', 'has_all', 'has_none')
TAG_EMPTY_OPERATOR = 'is_empty'
FILTER_FIELDS = ('filename', 'tags', 'file_type', 'classification', 'author', 'keywords')
_selected_sources = ContextVar('workflow_selected_document_sources', default=None)


@contextmanager
def selected_document_sources(entries, actor, *, restrict_ids=False):
    scopes = {}
    for entry in entries:
        document = entry['document']
        identity = document['document_id']
        scope = (document['scope_type'], document['scope_id'])
        if identity in scopes and scopes[identity] != scope:
            raise DocumentSelectionError(
                'document_selection_identity_conflict',
                'Selected documents share an identifier across workspaces. Choose one of those workspaces for this task.',
            )
        scopes[identity] = scope
    token = _selected_sources.set((actor, scopes, restrict_ids, None))
    try:
        yield
    finally:
        _selected_sources.reset(token)


@contextmanager
def selected_workspace_sources(scopes, actor):
    allowed = {(source['scope_type'], source.get('scope_id') or actor) for source in scopes}
    token = _selected_sources.set((actor, {}, False, allowed))
    try:
        yield
    finally:
        _selected_sources.reset(token)


def selected_source_matches(actor, document_id, scope, scope_id=None):
    """Bind native ID-based readers to the exact selected workspace, never cached permission."""
    active = _selected_sources.get()
    if active is None or active[0] != actor:
        return True
    if active[3] is not None:
        return (scope, actor if scope == 'personal' else scope_id) in active[3]
    if document_id not in active[1]:
        return not active[2]
    expected_scope, expected_id = active[1][document_id]
    return scope == expected_scope and (scope == 'personal' or scope_id == expected_id)


def selected_document_context_validator(actor, validator=None):
    active = _selected_sources.get()
    if active is None or active[0] != actor:
        return validator

    def validate(context, identity):
        scope = context.get('scope')
        scope_id = context.get('group_id') if scope == 'group' else context.get('public_workspace_id')
        return selected_source_matches(actor, identity, scope, scope_id) and (
            validator is None or validator(context, identity)
        )
    return validate


class DocumentSelectionError(ValueError):
    """An application-owned code and safe message, never regex/provider input."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.public_message = message


class DocumentSelectionLimitError(DocumentSelectionError):
    def __init__(self, count, limit, *, count_exact=False, window_kind=None):
        advice = {
            WINDOW_NONE: 'Choose a time period instead of any time, or add tags or other filters.',
            WINDOW_BETWEEN: 'Choose dates that are closer together, or add tags or other filters.',
            WINDOW_ROLLING: 'Choose a shorter time, or add tags or other filters.',
        }.get(window_kind, 'Add tags or other filters.')
        super().__init__(
            'document_selection_limit_exceeded',
            f"{'' if count_exact else 'At least '}{count:,} documents match, and this task can read up to {limit:,}. {advice}",
        )
        self.count, self.limit, self.count_exact = count, limit, count_exact


def validate_recent_window(value):
    if type(value) is not int or not 1 <= value <= MAX_RECENT_WINDOW_MINUTES:
        raise DocumentSelectionError(
            'document_selection_window_invalid', 'Choose a whole-number window from 1 minute to 365 days.',
        )
    return value


def _between_bounds(window):
    """The first second of the first day and of the day after the last one, in the window's time zone."""
    zone = ZoneInfo(window['timezone'])
    first, last = (date.fromisoformat(window[name]) for name in ('from', 'to'))
    return tuple(
        datetime(day.year, day.month, day.day, tzinfo=zone).timestamp() for day in (first, last + timedelta(days=1))
    )


def _normalize_between_window(value):
    if value.keys() != {'kind', 'from', 'to', 'timezone'} or not all(
        isinstance(value[name], str) for name in ('from', 'to', 'timezone')
    ):
        raise DocumentSelectionError('document_selection_window_invalid', 'Choose a start date and an end date.')
    window = {name: value[name] for name in ('kind', 'from', 'to', 'timezone')}
    try:
        for name in ('from', 'to'):
            if date.fromisoformat(window[name]).isoformat() != window[name]:
                raise ValueError(name)
        start, end = _between_bounds(window)
    # An unknown zone is a KeyError, and a malformed zone name can reach the file system.
    except (ValueError, KeyError, OverflowError, OSError):
        raise DocumentSelectionError(
            'document_selection_window_invalid', 'Choose a valid start date, end date and time zone.',
        ) from None
    if start >= end:
        raise DocumentSelectionError(
            'document_selection_window_invalid', 'The end date must be the same as or later than the start date.',
        )
    return window


def normalize_selection_window(value):
    """A closed window object. A kind this version doesn't know is refused, never read as rolling."""
    invalid = DocumentSelectionError('document_selection_window_invalid', 'Review the document time window.')
    if not isinstance(value, dict) or not isinstance(value.get('kind'), str):
        raise invalid
    kind = value['kind']
    if kind == WINDOW_ROLLING:
        if value.keys() != {'kind', 'minutes'}:
            raise invalid
        return {'kind': kind, 'minutes': validate_recent_window(value['minutes'])}
    if kind == WINDOW_SINCE_LAST_RUN:
        if value.keys() - {'kind', 'first_run_minutes', 'first_run'}:
            raise invalid
        if 'first_run' in value:
            if value['first_run'] != FIRST_RUN_ALL or 'first_run_minutes' in value:
                raise invalid
            return {'kind': kind, 'first_run': FIRST_RUN_ALL}
        minutes = validate_recent_window(value.get('first_run_minutes', DEFAULT_FIRST_RUN_MINUTES))
        return {'kind': kind, 'first_run_minutes': minutes}
    if kind == WINDOW_NONE:
        if value.keys() != {'kind'}:
            raise invalid
        return {'kind': kind}
    if kind == WINDOW_BETWEEN:
        return _normalize_between_window(value)
    raise DocumentSelectionError(
        'document_selection_window_unsupported', 'This document time window is not supported by this version.',
    )


def is_since_last_run(selection):
    window = selection.get('window') if isinstance(selection, dict) else None
    return isinstance(window, dict) and window.get('kind') == WINDOW_SINCE_LAST_RUN


def selection_window_minutes(selection, recent_window_minutes):
    """The window length an action stores beside its selection, from whichever form it was given in."""
    window = selection.get('window')
    if window is None:
        return validate_recent_window(recent_window_minutes)
    if window['kind'] in (WINDOW_NONE, WINDOW_BETWEEN):
        # Nothing reads this length while the window is set; it is what the field keeps in the record.
        return validate_recent_window(
            DEFAULT_WINDOW_MINUTES if recent_window_minutes is None else recent_window_minutes
        )
    if window.get('first_run') == FIRST_RUN_ALL:
        return MAX_RECENT_WINDOW_MINUTES
    return window['minutes'] if window['kind'] == WINDOW_ROLLING else window['first_run_minutes']


def normalize_document_selection(value):
    if not isinstance(value, dict) or value.keys() - {'scopes', 'filters', 'on_empty', 'time_basis', 'window'}:
        raise DocumentSelectionError('document_selection_invalid', 'Review the document selection settings.')
    window = normalize_selection_window(value['window']) if 'window' in value else None
    since_last_run = window is not None and window['kind'] == WINDOW_SINCE_LAST_RUN
    if value.get('time_basis', 'added_or_updated') not in ('added', 'added_or_updated'):
        raise DocumentSelectionError('document_selection_invalid', 'Choose Added or Added or updated.')
    scopes = value.get('scopes')
    if not isinstance(scopes, list) or not 1 <= len(scopes) <= 20:
        raise DocumentSelectionError('document_selection_scope_invalid', 'Choose between 1 and 20 workspaces.')
    seen = set()
    for scope in scopes:
        if not isinstance(scope, dict) or scope.keys() - {'scope_type', 'scope_id'}:
            raise DocumentSelectionError('document_selection_scope_invalid', 'Choose an available workspace.')
        kind = scope.get('scope_type')
        identifier = scope.get('scope_id')
        if kind not in ('personal', 'group', 'public') or (
            kind == 'personal' and identifier not in (None, '')
        ) or (kind != 'personal' and (
            not isinstance(identifier, str) or not identifier.strip() or identifier != identifier.strip() or len(identifier) > 256
        )):
            raise DocumentSelectionError('document_selection_scope_invalid', 'Choose an available workspace.')
        key = (kind, identifier or '')
        if key in seen:
            raise DocumentSelectionError('document_selection_scope_invalid', 'Remove duplicate workspaces.')
        seen.add(key)
    if value.get('on_empty') not in (
        ('report', 'error', ON_EMPTY_SKIP_RUN) if since_last_run else ('report', 'error')
    ):
        raise DocumentSelectionError('document_selection_invalid', 'Choose how to handle no matching documents.')
    filters = value.get('filters', {'operator': 'and', 'conditions': []})
    count = 0

    def visit(node, depth):
        nonlocal count
        count += 1
        if count > MAX_FILTER_CONDITIONS or depth > MAX_FILTER_DEPTH or not isinstance(node, dict):
            raise DocumentSelectionError(
                'document_selection_filter_invalid', 'Use at most 32 conditions or groups and 4 total filter levels.',
            )
        if 'conditions' in node:
            if node.keys() - {'operator', 'conditions'} or node.get('operator') not in ('and', 'or'):
                raise DocumentSelectionError('document_selection_filter_invalid', 'Choose Match all or Match any.')
            children = node['conditions']
            if not isinstance(children, list) or (depth > 1 and not children):
                raise DocumentSelectionError('document_selection_filter_invalid', 'Add a condition or remove the empty group.')
            for child in children:
                visit(child, depth + 1)
            return
        if node.keys() - {'field', 'operator', 'value', 'match_case'}:
            raise DocumentSelectionError('document_selection_filter_invalid', 'The document filter contains unsupported fields.')
        field, operator, operand = node.get('field'), node.get('operator'), node.get('value')
        if field not in FILTER_FIELDS or type(node.get('match_case', False)) is not bool:
            raise DocumentSelectionError('document_selection_filter_invalid', 'Choose a supported document filter.')
        if field == 'tags' and operator == TAG_EMPTY_OPERATOR:
            if 'value' in node or 'match_case' in node:
                raise DocumentSelectionError('document_selection_filter_invalid', 'The "no tags" filter does not take a value.')
        elif field in ('tags', 'file_type'):
            if operator not in (('has_any',) if field == 'file_type' else TAG_VALUE_OPERATORS) or (
                not isinstance(operand, list) or not 1 <= len(operand) <= 100
                or any(not isinstance(item, str) or not item.strip() or len(item) > 256 for item in operand)
                or len(set(operand)) != len(operand)
            ):
                raise DocumentSelectionError('document_selection_filter_invalid', 'Select one or more unique values.')
            if field == 'file_type' and any(item not in FILE_TYPES for item in operand):
                raise DocumentSelectionError('document_selection_filter_invalid', 'Choose a supported file extension.')
        elif operator not in TEXT_OPERATORS or (
            not isinstance(operand, str) or not operand.strip() or len(operand) > 256
        ) or (operator == 'regex' and field != 'filename'):
            raise DocumentSelectionError('document_selection_filter_invalid', 'Enter a supported metadata condition.')
        if operator == 'regex':
            try:
                regex.compile(operand, 0 if node.get('match_case') else regex.IGNORECASE)
            except regex.error as exc:
                raise DocumentSelectionError(
                    'document_selection_regex_invalid', 'The filename regular expression is invalid. Review its syntax.',
                ) from exc

    visit(filters, 1)
    normalized = {**copy.deepcopy(value), 'filters': copy.deepcopy(filters)}
    if window is not None:
        normalized['window'] = window
    if since_last_run:
        # Editing a document changes its update time, so a new window starts from when it was added.
        normalized.setdefault('time_basis', 'added')
    return normalized


class DocumentSelectionMatcher:
    """Compile once; all matching is exact typed metadata evaluation, not intent routing."""

    def __init__(self, selection, window_minutes, *, now=None):
        self.selection = normalize_document_selection(selection)
        self.captured_at = int(time.time() if now is None else now)
        window = self.selection.get('window') or {}
        minutes = selection_window_minutes(self.selection, window_minutes)
        self.window_kind = window.get('kind', WINDOW_ROLLING)
        self.any_time = self.window_kind == WINDOW_NONE
        self.before = None
        if self.any_time or window.get('first_run') == FIRST_RUN_ALL:
            self.cutoff = 0
        elif self.window_kind == WINDOW_BETWEEN:
            self.cutoff, self.before = (int(bound) for bound in _between_bounds(window))
        else:
            self.cutoff = self.captured_at - minutes * 60
        self.patterns = {}

        def compile_patterns(node):
            if 'conditions' in node:
                for child in node['conditions']:
                    compile_patterns(child)
            elif node['operator'] == 'regex':
                self.patterns[id(node)] = regex.compile(
                    node['value'], 0 if node.get('match_case') else regex.IGNORECASE,
                )
        compile_patterns(self.selection['filters'])

    def timestamp(self, document):
        timestamp = document.get('_ts')
        if self.selection.get('time_basis') == 'added':
            raw = document.get('upload_date')
            if not isinstance(raw, str):
                return None
            try:
                uploaded = datetime.fromisoformat(raw.replace('Z', '+00:00'))
                # Historical naive upload metadata was written in UTC, never browser local time.
                timestamp = uploaded.replace(tzinfo=timezone.utc).timestamp() if uploaded.tzinfo is None else uploaded.timestamp()
            except (ValueError, OverflowError, OSError):
                return None
        return timestamp

    def matches(self, document):
        if self.any_time:
            # A document with no readable date still belongs to "any time".
            return self.matches_filters(document)
        timestamp = self.timestamp(document)
        if type(timestamp) not in (int, float) or not self.cutoff <= timestamp <= self.captured_at:
            return False
        if self.before is not None and timestamp >= self.before:
            return False
        return self.matches_filters(document)

    def matches_filters(self, document):
        def evaluate(node):
            if 'conditions' in node:
                children = node['conditions']
                return (all if node['operator'] == 'and' else any)(evaluate(child) for child in children) if children else True
            field, operator, value = node['field'], node['operator'], node.get('value')
            if field == 'tags' and operator in ('has_none', TAG_EMPTY_OPERATOR) and document.get('tags') is None:
                return True  # A document that was never tagged has no tags field.
            raw = {
                'filename': document.get('file_name'), 'tags': document.get('tags'),
                'file_type': [os.path.splitext(str(document.get('file_name') or ''))[1].lower().lstrip('.')],
                'classification': document.get('document_classification'),
                'author': document.get('authors'), 'keywords': document.get('keywords'),
            }[field]
            if field in ('filename', 'classification') and not isinstance(raw, str):
                return False
            if field == 'tags' and not isinstance(raw, list):
                return False
            values = raw if isinstance(raw, list) else [raw]
            values = [item for item in values if isinstance(item, str)]
            if operator == TAG_EMPTY_OPERATOR:
                return not any(item.strip() for item in values)
            if operator == 'regex':
                try:
                    return any(self.patterns[id(node)].search(item, timeout=REGEX_TIMEOUT_SECONDS) is not None for item in values)
                except TimeoutError as exc:
                    raise DocumentSelectionError(
                        'document_selection_regex_timeout', 'The filename expression took too long. Use a simpler pattern.',
                    ) from exc
            fold = (lambda item: item) if node.get('match_case') else str.casefold
            actual = [fold(item) for item in values]
            if isinstance(value, list):
                wanted = [fold(item) for item in value]
                if operator == 'has_none':
                    return not any(item in actual for item in wanted)
                return (all if operator == 'has_all' else any)(item in actual for item in wanted)
            wanted = fold(value)
            return any(
                item == wanted if operator == 'equals' else item.startswith(wanted) if operator == 'starts_with'
                else wanted in item for item in actual
            )
        return evaluate(self.selection['filters'])


def filter_schema(depth=MAX_FILTER_DEPTH):
    untagged = {
        'type': 'object', 'additionalProperties': False, 'required': ['field', 'operator'],
        'properties': {'field': {'enum': ['tags']}, 'operator': {'enum': [TAG_EMPTY_OPERATOR]}},
    }
    predicate = {
        'type': 'object', 'additionalProperties': False, 'required': ['field', 'operator', 'value'],
        'properties': {
            'field': {'enum': list(FILTER_FIELDS)},
            'operator': {'enum': [*TEXT_OPERATORS, *TAG_VALUE_OPERATORS]},
            'value': {'oneOf': [
                {'type': 'string', 'minLength': 1, 'maxLength': 256},
                {'type': 'array', 'minItems': 1, 'maxItems': 100, 'uniqueItems': True,
                 'items': {'type': 'string', 'minLength': 1, 'maxLength': 256}},
            ]},
            'match_case': {'type': 'boolean'},
        },
    }
    if depth == 1:
        return {'oneOf': [predicate, untagged]}
    return {'oneOf': [predicate, untagged, {
        'type': 'object', 'additionalProperties': False, 'required': ['operator', 'conditions'],
        'properties': {
            'operator': {'enum': ['and', 'or']},
            'conditions': {'type': 'array', 'maxItems': MAX_FILTER_CONDITIONS, 'items': filter_schema(depth - 1)},
        },
    }]}


def selection_digest(selection, action=None):
    """What a mark was made for. A change to the workspaces, filters or time basis starts again."""
    subject = {
        'scopes': sorted([scope['scope_type'], scope.get('scope_id') or ''] for scope in selection['scopes']),
        'filters': selection['filters'],
        'time_basis': selection.get('time_basis', 'added_or_updated'),
    }
    if (action or {}).get('type') == 'merge':
        subject['merge_kind'] = action.get('merge_kind')
    if is_tagging_action(action):
        # A tagging task goes through its documents once, so another period, or being asked to look again,
        # is a new pass. New rules or tags are not: they apply to the documents that are still to come.
        subject['window'] = selection.get('window') or {'minutes': action.get('recent_window_minutes')}
        subject['check_again'] = (action.get('tagging') or {}).get('check_again', 0)
    encoded = json.dumps(subject, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(encoded.encode('ascii')).hexdigest()


def selection_mark_key(task_id=None):
    """The key a task's mark is kept under. A workflow with no task list has one key either way it runs."""
    return str(task_id) if task_id and task_id != 'legacy-task' else 'workflow'


def merge_selection_marks(current, updates):
    """Marks from one run laid over the stored ones, so a run never clears another task's mark."""
    return {**(current if isinstance(current, dict) else {}), **updates}


def collect_selection_marks(execution_result):
    """The marks a finished run may move, read from its saved task results.

    They come from the results and not from memory because a durable run can finish in a
    different process from the one that chose its documents.
    """
    execution_result = execution_result if isinstance(execution_result, dict) else {}
    summaries = [execution_result.get('selection_summary')]
    for task in execution_result.get('task_results') or []:
        if isinstance(task, dict) and task.get('status') == 'succeeded':
            summaries.append((task.get('workflow_result') or {}).get('document_selection'))
    marks = {}
    for summary in summaries:
        mark = summary.get('mark') if isinstance(summary, dict) else None
        if isinstance(mark, dict) and mark.get('key'):
            marks[mark['key']] = {name: value for name, value in mark.items() if name != 'key'}
    return marks


def selection_marks_to_save(run, marks):
    """A run's marks move only when it ended well and delivered everything that was asked of it."""
    run = run if isinstance(run, dict) else {}
    delivered = not (run.get('file_counts') or {}).get('not_delivered')
    ended_well = run.get('success') is True and run.get('status') in ('completed', 'completed_partial', 'skipped')
    return {'selection_watermarks': marks} if marks and ended_well and delivered else {}


def _stored_position(mark, digest, time_basis):
    if not isinstance(mark, dict) or mark.get('selection_digest') != digest or mark.get('time_basis') != time_basis:
        return None
    timestamp, document_id = mark.get('timestamp'), mark.get('document_id')
    if type(timestamp) not in (int, float) or not isinstance(document_id, str):
        return None
    return timestamp, document_id


def _is_unfinished(document):
    progress = document.get('percentage_complete')
    return type(progress) in (int, float) and progress < 100


class _WindowCut(DocumentSelectionError):
    """Reading stopped at this whole second; every candidate before it was examined."""

    def __init__(self, second, *, more):
        super().__init__('document_selection_window_cut', 'The document window was cut.')
        self.second = second
        self.more = more


def _select_since_last_run(
    workflow, matcher, action, settings, *, actor_user_id, limit, iter_documents, check, readers, merge_extensions,
    mark, mark_key, run_id, stats, describe,
):
    """Choose the oldest documents that are new since the mark, then open only those.

    A position is ``(time, document id)``, and the window holds every document after the mark's
    position and before the window's end. The end is never later than a document that is still
    being processed, so that document is not passed by while it can't be read yet. The first pass
    reads candidates only; the second opens the chosen ones with full access checks.
    """
    selection = matcher.selection
    time_basis = selection['time_basis']
    digest = selection_digest(selection, action)
    stored = _stored_position(mark, digest, time_basis)
    start = stored or (matcher.cutoff, '')
    end = (matcher.captured_at - SINCE_LAST_RUN_SETTLE_SECONDS, '')
    if not is_since_last_run(selection):
        # A tagging task also works through a fixed or rolling period oldest first, within its bounds.
        start = max(start, (matcher.cutoff, ''))
        if matcher.before is not None:
            end = min(end, (matcher.before, ''))
    # Only the added time is in the catalog, so only it can bound and order the read.
    ordered = time_basis == 'added'
    scopes = [
        {'scope_type': kind, **({'scope_id': identifier} if identifier else {})}
        for kind, identifier in sorted((scope['scope_type'], scope.get('scope_id') or '') for scope in selection['scopes'])
    ]
    found, passed_over = {}, {}
    cut = False
    started = time.monotonic()

    for index, scope in enumerate(scopes, 1):
        scan_until = started + SINCE_LAST_RUN_SCAN_SECONDS * index / len(scopes)
        candidate_limit = MAX_SELECTION_CANDIDATES * index // len(scopes)
        progress = {'second': None, 'matches': 0}

        def examine(document, _filters):
            nonlocal end
            stats['candidates'] += 1
            timestamp = matcher.timestamp(document)
            if type(timestamp) not in (int, float):
                return False
            second = int(timestamp)
            if ordered and progress['second'] is not None and second > progress['second']:
                # Cut only between two seconds, so no document that shares one is left behind.
                if second >= end[0]:
                    raise _WindowCut(second, more=False)
                if progress['matches'] > limit or stats['candidates'] > candidate_limit or time.monotonic() > scan_until:
                    raise _WindowCut(second, more=True)
            if stats['candidates'] > MAX_SELECTION_CANDIDATES * 2 or (
                not ordered and stats['candidates'] > MAX_SELECTION_CANDIDATES
            ):
                raise DocumentSelectionError(
                    'document_selection_incomplete', 'Too many candidate documents. Narrow the window or filters.',
                )
            progress['second'] = second
            position = (timestamp, str(document.get('id') or ''))
            if not start < position < end:
                return False
            failed = is_document_processing_failure(document.get('status'))
            if failed or _is_unfinished(document):
                if not failed and matcher.captured_at - timestamp <= UNFINISHED_HOLD_SECONDS:
                    # Its tags and other details may still change, so the filters can't rule it out.
                    end = min(end, (timestamp, ''))
                elif matcher.matches_filters(document):
                    passed_over[position[1]] = position
                return False
            if (
                merge_extensions is not None
                and os.path.splitext(str(document.get('file_name') or ''))[1].lower() not in merge_extensions
            ) or not matcher.matches_filters(document):
                return False
            if position[1] not in found:
                found[position[1]] = (position, scope)
                describe(document, timestamp)
                progress['matches'] += 1
            return False

        capture = {}
        bounds = {'uploaded_after': (
            datetime.fromtimestamp(int(start[0]), timezone.utc)
        ).strftime('%Y-%m-%dT%H:%M:%S')} if ordered else {}
        try:
            for _entry in iter_documents(
                workflow, {
                    'kind': 'workspace_query', 'scopes': [scope], 'filters': {}, 'selection': {'mode': 'all_matches'},
                },
                actor_user_id=actor_user_id, max_items=limit, settings=settings, match_filters=examine,
                check=check, capture_metadata=capture, **bounds, **readers,
            ):
                pass  # The first pass keeps no documents: ``examine`` records what it needs.
            if not capture.get('complete'):
                raise DocumentSelectionError(
                    'document_selection_incomplete', 'The complete document selection could not be confirmed.',
                )
        except _WindowCut as window_cut:
            cut = cut or window_cut.more
            end = min(end, (window_cut.second, ''))

    ready = sorted((value for value in found.values() if value[0] < end), key=lambda value: value[0])
    batch = ready[:limit]
    remaining = len(ready) - len(batch)
    position = batch[-1][0] if remaining else max(start, end)
    entries = []
    if batch:
        capture = {}
        entries = list(iter_documents(
            workflow, {'kind': 'documents', 'documents': [
                {**scope, 'document_id': chosen[1]} for chosen, scope in batch
            ]},
            actor_user_id=actor_user_id, max_items=limit, settings=settings, check=check, capture_metadata=capture,
            **readers,
        ))
        if not capture.get('complete') or len(entries) != len(batch):
            raise DocumentSelectionError(
                'document_selection_incomplete', 'The complete document selection could not be confirmed.',
            )
    entries.reverse()  # Newest first, as every selection is returned.
    return {
        'entries': entries, 'count': len(entries), 'count_exact': True, 'cutoff_ts': int(start[0]), 'limit': limit,
        'window': {
            'kind': WINDOW_SINCE_LAST_RUN, 'from_ts': start[0], 'to_ts': position[0],
            # Reading that stopped early counts only what it reached.
            'remaining': remaining, 'remaining_exact': not cut, 'more': bool(remaining or cut),
            'passed_over': sum(1 for passed in passed_over.values() if passed <= position),
            'first_run': stored is None,
        },
        'mark': {
            'key': mark_key, 'timestamp': position[0], 'document_id': position[1], 'time_basis': time_basis,
            'selection_digest': digest, 'captured_at': matcher.captured_at,
            **({'run_id': str(run_id)} if run_id else {}),
        },
    }


def resolve_document_selection(
    workflow, action, settings, *, actor_user_id, limit, iter_documents, check=None, readers=None, run_id=None,
    mark_key=None, details=None,
):
    """Reuse the authorized, current-version catalog boundary for preview and runtime.

    ``iter_documents`` is the cloud-backed document reader. It sits above this pure contract, so
    the caller passes it in (``functions_workflow_loop_inputs.iter_workflow_loop_documents``).

    A since-last-run window reads its mark from the workflow's ``selection_watermarks`` under
    ``mark_key``, or the running task's key. It returns the position a run may move the mark to
    and moves nothing itself.

    ``details`` is an optional dict a preview passes in to learn the time and tags of the matching
    documents, by document ID. They stay out of the result, which a run stores.
    """
    from functions_appinsights import log_event
    from functions_workflow_limits import WorkflowLoopLimitError

    task_id = (workflow.get('active_task') or {}).get('id')
    correlation = {
        'step_id_hash': hashlib.sha256(str(task_id).encode('utf-8')).hexdigest() if task_id else None,
        'run_id_hash': hashlib.sha256(str(run_id).encode('utf-8')).hexdigest() if run_id else None,
    }
    try:
        matcher = DocumentSelectionMatcher(action['document_selection'], action.get('recent_window_minutes'))
    except DocumentSelectionError as exc:
        log_event('[WORKFLOW_DOCUMENT_SELECTION] Validation refused', extra={**correlation, 'validation_code': exc.code})
        raise
    merge_extensions = None
    if action.get('type') == 'merge':
        # File-type constraints precede the matching limit.
        merge_extensions = MERGE_KIND_EXTENSIONS[action['merge_kind']]
    started = time.monotonic()
    candidates = 0
    timestamps = {}
    # A tagging task goes on where it stopped whatever period it reads, so it never has too many documents.
    since_last_run = is_since_last_run(matcher.selection) or is_tagging_action(action)
    matched_documents = set()
    over_limit_at = None

    def over_limit(*, count_exact=False):
        return DocumentSelectionLimitError(
            len(matched_documents), limit, count_exact=count_exact, window_kind=matcher.window_kind,
        )

    def describe(document, timestamp):
        if details is not None:
            tags = document.get('tags')
            details[document.get('id')] = {
                'time': timestamp if type(timestamp) in (int, float) else None,
                'tags': [tag for tag in tags if isinstance(tag, str)] if isinstance(tags, list) else [],
            }

    def check_budget():
        if check is not None:
            check()
        now = time.monotonic()
        if over_limit_at is not None and now - over_limit_at > OVER_LIMIT_COUNT_SECONDS:
            raise over_limit()
        if now - started > SELECTION_DEADLINE_SECONDS:
            if over_limit_at is not None:
                raise over_limit()
            raise DocumentSelectionError('document_selection_incomplete', 'Selection took too long. Narrow the window or filters.')

    def matches(document, _filters):
        nonlocal candidates, over_limit_at
        candidates += 1
        if candidates > MAX_SELECTION_CANDIDATES:
            if over_limit_at is not None:
                raise over_limit()
            raise DocumentSelectionError('document_selection_incomplete', 'Too many candidate documents. Narrow the window or filters.')
        matched = matcher.matches(document) and (
            merge_extensions is None or os.path.splitext(str(document.get('file_name') or ''))[1].lower() in merge_extensions
        )
        if matched:
            matched_documents.add((document.get('group_id'), document.get('public_workspace_id'), document.get('id')))
            if len(matched_documents) > limit:
                # The selection is refused. The rest are counted and not kept.
                over_limit_at = over_limit_at or time.monotonic()
                return False
            timestamp = matcher.timestamp(document)
            timestamps[document.get('id')] = timestamp if type(timestamp) in (int, float) else 0
            describe(document, timestamp)
        return matched

    capture = {}
    iterable = {
        'kind': 'workspace_query', 'scopes': matcher.selection['scopes'],
        'filters': {}, 'selection': {'mode': 'all_matches'},
    }
    stats = {'candidates': 0}
    selected = None
    try:
        if since_last_run:
            key = mark_key or selection_mark_key(task_id)
            selected = _select_since_last_run(
                workflow, matcher, action, settings, actor_user_id=actor_user_id, limit=limit,
                iter_documents=iter_documents, check=check_budget, readers=readers or {},
                merge_extensions=merge_extensions, mark=(workflow.get('selection_watermarks') or {}).get(key),
                mark_key=key, run_id=run_id, stats=stats, describe=describe,
            )
        entries = selected['entries'] if selected is not None else list(iter_documents(
            workflow, iterable, actor_user_id=actor_user_id, max_items=limit, settings=settings,
            match_filters=matches, check=check_budget, capture_metadata=capture, **(readers or {}),
        ))
        if selected is None and (not capture.get('complete') or not capture.get('count_exact')):
            raise DocumentSelectionError('document_selection_incomplete', 'The complete document selection could not be confirmed.')
        if over_limit_at is not None:
            raise over_limit(count_exact=True)
    except (WorkflowLoopLimitError, DocumentSelectionLimitError) as exc:
        if exc.count is None or exc.limit is None:
            raise  # The limit itself could not be read, so there is no count to report.
        error = exc if isinstance(exc, DocumentSelectionLimitError) else DocumentSelectionLimitError(
            exc.count, exc.limit, window_kind=matcher.window_kind,
        )
        log_event('[WORKFLOW_DOCUMENT_SELECTION] Matching limit exceeded', extra={
            **correlation, 'failure_code': error.code, 'matched_count': error.count,
            'count_exact': error.count_exact, 'limit': error.limit,
        })
        if error is exc:
            raise
        raise error from exc
    except (DocumentSelectionError, ValueError, PermissionError) as exc:
        log_event('[WORKFLOW_DOCUMENT_SELECTION] Selection refused', extra={
            **correlation, 'failure_code': getattr(exc, 'code', 'document_selection_failed'),
            'candidate_count': candidates + stats['candidates'],
            'duration_ms': int((time.monotonic() - started) * 1000),
        })
        raise
    if selected is not None:
        log_event('[WORKFLOW_DOCUMENT_SELECTION] Selection completed', extra={
            **correlation, 'output_code': 'matched' if entries else 'no_matches',
            'candidate_count': stats['candidates'], 'matched_count': len(entries),
            'window_kind': WINDOW_SINCE_LAST_RUN, 'remaining_count': selected['window']['remaining'],
            'more_to_read': selected['window']['more'], 'passed_over_count': selected['window']['passed_over'],
            'duration_ms': int((time.monotonic() - started) * 1000),
        })
        return selected
    entries.sort(key=lambda entry: (
        -timestamps.get(entry['document']['document_id'], 0),
        entry['document']['scope_type'], entry['document']['scope_id'], entry['document']['document_id'],
    ))
    log_event('[WORKFLOW_DOCUMENT_SELECTION] Selection completed', extra={
        **correlation, 'output_code': 'matched' if entries else 'no_matches', 'candidate_count': candidates,
        'matched_count': len(entries), 'window_kind': matcher.window_kind,
        'window_minutes': (matcher.captured_at - matcher.cutoff) // 60 if matcher.window_kind == WINDOW_ROLLING else None,
        'duration_ms': int((time.monotonic() - started) * 1000),
    })
    return {'entries': entries, 'count': len(entries), 'count_exact': True, 'cutoff_ts': matcher.cutoff, 'limit': limit}
