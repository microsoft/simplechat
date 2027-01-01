# functions_workflow_run_steps.py
"""One status per step for a workflow run, for drawing the run on the task builder's canvas.

A structured run (definition version 3) keeps one journal record per execution: a step inside a
For each runs once per item, a skipped path records its steps as skipped, and a step the run never
reached has no record. ``summarize_execution_steps`` folds those records into one row per step
box. A plain list keeps one task item per task, and ``summarize_task_items`` reads those the same
way. Both read only the public projections the run history already serves: the execution entries
of ``workflow_execution_history``, which checks the reader's access to every record, and the task
items of the run item route.

The definition drawn is the one that ran: a structured run's frozen snapshot, or a plain run's
task items in order, followed by the workflow's tasks the run never reached. ``changed_since``
says whether the workflow has been revised since.

A structured run's summary carries a ``marker``: a caller that sends it back while nothing has
changed is answered ``unchanged`` without the journal being read again.
"""

import hashlib
import json

from functions_workflow_answer_check import delivered_with_points_to_confirm
from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_runtime_contract import GATE_KIND_BY_STATE, WorkflowRuntimeConflict


# A run can admit at most this many executions by default; past it the summary says it is partial.
MAX_SUMMARY_EXECUTIONS = 5000
MAX_STEP_EXECUTIONS = 20
_TASK_FIELDS = ('id', 'type', 'name', 'order', 'output_contract')

# Every state the runtime contract defines, and the one task-item word it does not ('succeeded').
# A state missing here is shown as unrecognized, never as running (test_workflow_run_steps).
STEP_STATE_BY_RAW = {
    'queued': 'running', 'running': 'running', 'cancelling': 'running',
    **{state: 'waiting' for state in GATE_KIND_BY_STATE},
    'completed': 'done', 'completed_partial': 'done', 'succeeded': 'done',
    'failed': 'failed', 'cancelled': 'failed', 'invalid': 'failed', 'incomplete': 'failed',
    'skipped': 'skipped',
}
# A step that ended without an error message of its own says what ended it.
_ENDED_WITHOUT_MESSAGE = {
    'cancelled': 'The run was cancelled at this step.',
    'invalid': 'Its result did not match what this step must return.',
    'incomplete': 'It ended without everything this step had to cover.',
}


def step_state(raw):
    """One word for an execution or task item state: 'unknown' for a state this view doesn't know."""
    state = str(raw or '').strip().lower()
    if not state:
        return 'not_reached'
    return STEP_STATE_BY_RAW.get(state, 'unknown')


def points_to_confirm(result):
    """Whether a task's answer was delivered with points still to confirm (#2281)."""
    return delivered_with_points_to_confirm(result)


def _tagging_numbers(result):
    """What a step that tags documents counted. No other step has these."""
    selection = result.get('document_selection') if isinstance(result, dict) else None
    numbers = selection.get('tagging') if isinstance(selection, dict) else None
    return numbers if isinstance(numbers, dict) else None


def _failure(entry, raw):
    message = entry.get('error') or entry.get('error_message')
    if not isinstance(message, str) or not message.strip():
        message = _ENDED_WITHOUT_MESSAGE.get(raw)
        return {'message': message} if message else None
    return {'message': message.strip()[:500], **({'code': entry['error_code']} if isinstance(entry.get('error_code'), str) else {})}


def _new_row(step_id):
    return {
        'id': step_id, 'state': 'not_reached', 'total': 0, 'done': 0, 'failed': 0, 'skipped': 0,
        'running': 0, 'waiting': 0, 'unknown': 0, 'gate_kind': None, 'points_to_confirm': 0, 'yes': 0, 'no': 0, 'skipped_ahead': 0,
        'skip_reasons': {}, 'started_at': None, 'completed_at': None, 'error': None, 'executions': [],
    }


def _overall(row):
    if row['failed']:
        return 'failed'
    if row['waiting']:
        return 'waiting'
    if row['running']:
        return 'running'
    if row['unknown']:
        return 'unknown'
    if row['done']:
        return 'done'
    if row['skipped']:
        return 'skipped'
    return 'not_reached'


def _earliest(current, value):
    return value if isinstance(value, str) and value and (current is None or value < current) else current


def _latest(current, value):
    return value if isinstance(value, str) and value and (current is None or value > current) else current


def _add(row, raw, entry):
    state = step_state(raw)
    raw = str(raw or '').strip().lower()
    row['total'] += 1
    row[state if state != 'not_reached' else 'running'] += 1
    row['started_at'] = _earliest(row['started_at'], entry.get('started_at'))
    row['completed_at'] = _latest(row['completed_at'], entry.get('completed_at'))
    if state == 'failed' and row['error'] is None:
        row['error'] = _failure(entry, raw)
    if state == 'waiting' and row['gate_kind'] is None:
        row['gate_kind'] = GATE_KIND_BY_STATE.get(raw)
    if points_to_confirm(entry.get('workflow_result')):
        row['points_to_confirm'] += 1
    tagging = _tagging_numbers(entry.get('workflow_result'))
    if tagging is not None:
        row['tagging'] = tagging
        # The documents it read are listed by task, and a structured run's step has an id of its own.
        row['task_id'] = entry.get('task_id')


def _finish(rows):
    for row in rows.values():
        row['state'] = _overall(row)
        reasons = row.pop('skip_reasons')
        row['skip_reason'] = max(sorted(reasons), key=reasons.get) if reasons else None
    return rows


def summarize_execution_steps(entries):
    """One row per step from a structured run's public execution entries."""
    rows = {}
    for entry in entries:
        node_id = entry.get('node_id')
        if not isinstance(node_id, str) or not node_id:
            continue
        row = rows.setdefault(node_id, _new_row(node_id))
        state = step_state(entry.get('state'))
        _add(row, entry.get('state'), entry)
        if state == 'skipped' and isinstance(entry.get('reason_code'), str):
            row['skip_reasons'][entry['reason_code']] = row['skip_reasons'].get(entry['reason_code'], 0) + 1
        decision = entry.get('decision') if isinstance(entry.get('decision'), dict) else {}
        if decision.get('choice') == 'then':
            row['yes'] += 1
        elif decision.get('choice') == 'else':
            row['no'] += 1
        elif entry.get('node_kind') == 'route' and state == 'done':
            # A Skip ahead that took its target skipped ahead; one without a target let the path go on.
            row['skipped_ahead' if decision.get('target') else 'no'] += 1
        if len(row['executions']) < MAX_STEP_EXECUTIONS:
            row['executions'].append({
                'execution_id': entry.get('execution_id'), 'iteration_path': entry.get('iteration_path') or [],
                'state': state, 'attempt': entry.get('attempt'),
            })
    return _finish(rows)


def summarize_task_items(items):
    """One row per task from a plain run's task items."""
    rows = {}
    for item in items:
        task_id = item.get('task_id')
        if not isinstance(task_id, str) or not task_id or item.get('item_type', 'task') != 'task':
            continue
        row = rows.setdefault(task_id, _new_row(task_id))
        _add(row, item.get('status'), item)
    return _finish(rows)


def run_definition_view(definition):
    """The parts of a definition the canvas draws: its steps and each task's name and result."""
    tasks = [
        {name: task[name] for name in _TASK_FIELDS if name in task}
        for task in definition.get('tasks') or [] if isinstance(task, dict)
    ]
    view = {'definition_version': definition.get('definition_version'), 'tasks': tasks}
    if definition.get('definition_version') == 3 and isinstance(definition.get('flow'), dict):
        view['flow'] = definition['flow']
    return view


def plain_definition_view(items, workflow):
    """A plain run's tasks: the ones it reached, named as they ran, and the workflow's others.

    A task keeps its place by its order in the list, so a run that stopped at its second task
    draws the tasks after it as not reached.
    """
    places = {}
    for index, task in enumerate(workflow.get('tasks') or []):
        if isinstance(task, dict) and isinstance(task.get('id'), str):
            order = task.get('order') if isinstance(task.get('order'), int) else index + 1
            places[task['id']] = (order, task.get('name') or '')
    for item in items:
        if isinstance(item.get('task_id'), str) and item.get('item_type', 'task') == 'task':
            order = item.get('task_order') if isinstance(item.get('task_order'), int) else places.get(item['task_id'], (10 ** 6,))[0]
            places[item['task_id']] = (order, item.get('label') or places.get(item['task_id'], (0, ''))[1])
    ordered = sorted(places.items(), key=lambda entry: entry[1][0])
    return {'definition_version': 2, 'tasks': [
        {'id': task_id, 'type': 'instructions', 'name': name, 'order': index + 1}
        for index, (task_id, (_, name)) in enumerate(ordered)
    ]}


def _runtime_view(runtime):
    if not isinstance(runtime, dict):
        return None
    gate = runtime.get('gate') if isinstance(runtime.get('gate'), dict) else None
    view = {'state': runtime.get('state'), 'version': runtime.get('version')}
    if gate:
        view['gate'] = {name: gate[name] for name in ('kind', 'node_id', 'iteration_path', 'gate_id') if name in gate}
    if isinstance(runtime.get('loop_progress'), dict):
        view['loop_progress'] = runtime['loop_progress']
    if isinstance(runtime.get('repeat_counts'), dict):
        view['repeat_counts'] = runtime['repeat_counts']
    return view


def _changed_since(workflow, revision):
    if not isinstance(revision, str) or not revision:
        return False
    try:
        return workflow_definition_revision(workflow) != revision
    except (ValueError, TypeError, KeyError):
        return False


def _run_view(run):
    return {name: run.get(name) for name in ('id', 'status', 'started_at', 'completed_at', 'trigger_source')}


def _not_started(exc):
    return isinstance(exc, WorkflowRuntimeConflict) and getattr(exc, "code", None) == "not_found"


def run_marker(run, workflow, control):
    """What a structured run's summary was read from: the run's status and the control row's version."""
    try:
        revision = workflow_definition_revision(workflow)
    except (ValueError, TypeError, KeyError):
        revision = None
    parts = [run.get('status'), run.get('completed_at'), revision, control.get('version'), control.get('state')]
    return hashlib.sha256(json.dumps(parts, default=str).encode('utf-8')).hexdigest()[:24]


def workflow_run_steps(workflow, run, *, read_journal, read_runtime, read_items, since=None):
    """The run drawn step by step. The readers are the run history's own, so access is checked as there.

    ``read_runtime()`` returns the runtime projection or None. ``read_journal(since, marker_of)``
    returns ``workflow_execution_summary_entries``: the run's public execution entries, its frozen
    snapshot and its marker, or ``unchanged`` when ``since`` is still the marker.
    ``read_items()`` returns a plain run's public task items.
    """
    structured = run.get('definition_version') == 3 and run.get('durable_execution') is True
    response = {'run': _run_view(run), 'structured': structured, 'partial': False}
    runtime = None
    if run.get('durable_execution') is True:
        # Read first: a run waiting on a publication checks the reader's access to it here.
        try:
            runtime = read_runtime()
        except WorkflowRuntimeConflict as exc:
            if not _not_started(exc):
                raise
    if structured:
        try:
            journal = read_journal(since, lambda control: run_marker(run, workflow, control))
        except WorkflowRuntimeConflict as exc:
            if not _not_started(exc):
                raise
            # Queued, not started: the run has no runtime yet, so nothing has run. The workflow it
            # was queued with is the saved one unless it has been revised since.
            journal = {'executions': [], 'partial': False, 'definition': workflow, 'marker': None}
        if journal.get('unchanged'):
            return {'run': response['run'], 'unchanged': True, 'marker': journal['marker']}
        definition = journal['definition']
        response['definition'] = run_definition_view(definition)
        response['steps'] = list(summarize_execution_steps(journal['executions']).values())
        response['partial'] = bool(journal.get('partial'))
        response['marker'] = journal.get('marker')
        revision = run.get('definition_revision') or definition.get('definition_revision')
    else:
        items = read_items()
        response['definition'] = plain_definition_view(items, workflow)
        response['steps'] = list(summarize_task_items(items).values())
        revision = run.get('definition_revision')
    response['runtime'] = _runtime_view(runtime)
    response['changed_since'] = _changed_since(workflow, revision)
    return response
