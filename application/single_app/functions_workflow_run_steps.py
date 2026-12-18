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
task items in order. ``changed_since`` says whether the workflow has been revised since.
"""

from functions_workflow_definitions import workflow_definition_revision
from functions_workflow_runtime_contract import WorkflowRuntimeConflict


# A run can admit at most this many executions by default; past it the summary says it is partial.
MAX_SUMMARY_EXECUTIONS = 5000
EXECUTION_PAGE = 100
MAX_STEP_EXECUTIONS = 20
_TASK_FIELDS = ('id', 'type', 'name', 'order', 'output_contract')
_WAITING = {'waiting_approval', 'waiting_recovery', 'paused', 'waiting'}
_DONE = {'completed', 'succeeded', 'success', 'complete'}
_FAILED = {'failed', 'error', 'cancelled', 'canceled', 'stopped', 'timed_out'}
_RUNNING = {'running', 'pending', 'queued', 'started', 'admitted', 'ready'}


def step_state(raw):
    """One word for an execution or task item state."""
    state = str(raw or '').strip().lower()
    if state in _DONE:
        return 'done'
    if state in _WAITING:
        return 'waiting'
    if state in _FAILED:
        return 'failed'
    if state == 'skipped':
        return 'skipped'
    if state in _RUNNING:
        return 'running'
    return 'running' if state else 'not_reached'


def points_to_confirm(result):
    """Whether a task's answer was delivered with points still to confirm (#2281)."""
    report = (result or {}).get('task_completeness') if isinstance(result, dict) else None
    return isinstance(report, dict) and report.get('status') == 'incomplete' and report.get('delivered_with_gaps') is True


def _failure(entry):
    message = entry.get('error') or entry.get('error_message')
    if not isinstance(message, str) or not message.strip():
        return None
    return {'message': message.strip()[:500], **({'code': entry['error_code']} if isinstance(entry.get('error_code'), str) else {})}


def _new_row(step_id):
    return {
        'id': step_id, 'state': 'not_reached', 'total': 0, 'done': 0, 'failed': 0, 'skipped': 0,
        'running': 0, 'waiting': 0, 'points_to_confirm': 0, 'yes': 0, 'no': 0, 'skipped_ahead': 0,
        'skip_reasons': {}, 'started_at': None, 'completed_at': None, 'error': None, 'executions': [],
    }


def _overall(row):
    if row['failed']:
        return 'failed'
    if row['waiting']:
        return 'waiting'
    if row['running']:
        return 'running'
    if row['done']:
        return 'done'
    if row['skipped']:
        return 'skipped'
    return 'not_reached'


def _earliest(current, value):
    return value if isinstance(value, str) and value and (current is None or value < current) else current


def _latest(current, value):
    return value if isinstance(value, str) and value and (current is None or value > current) else current


def _add(row, state, entry):
    row['total'] += 1
    row[state if state != 'not_reached' else 'running'] += 1
    row['started_at'] = _earliest(row['started_at'], entry.get('started_at'))
    row['completed_at'] = _latest(row['completed_at'], entry.get('completed_at'))
    if state == 'failed' and row['error'] is None:
        row['error'] = _failure(entry)
    if points_to_confirm(entry.get('workflow_result')):
        row['points_to_confirm'] += 1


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
        _add(row, state, entry)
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
        _add(row, step_state(item.get('status')), item)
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
    """A plain run's tasks in the order they ran; tasks it never reached follow from the workflow."""
    tasks = {}
    for item in sorted(
        (item for item in items if isinstance(item.get('task_id'), str) and item.get('item_type', 'task') == 'task'),
        key=lambda item: (item.get('task_order') if isinstance(item.get('task_order'), int) else 10 ** 6),
    ):
        tasks.setdefault(item['task_id'], {'id': item['task_id'], 'type': 'instructions',
                                           'name': item.get('label') or '', 'order': len(tasks) + 1})
    if not tasks:
        for task in workflow.get('tasks') or []:
            if isinstance(task, dict) and isinstance(task.get('id'), str):
                tasks[task['id']] = {'id': task['id'], 'type': 'instructions', 'name': task.get('name') or '',
                                     'order': len(tasks) + 1}
    return {'definition_version': 2, 'tasks': list(tasks.values())}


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


def workflow_run_steps(workflow, run, *, reader_user_id, read_executions, read_runtime, read_definition, read_items):
    """The run drawn step by step. The readers are the run history's own, so access is checked as there.

    ``read_executions(cursor)`` returns one page of public execution entries; ``read_runtime()``
    the runtime projection or None; ``read_definition()`` the run's frozen snapshot;
    ``read_items()`` the run's public task items.
    """
    structured = run.get('definition_version') == 3 and run.get('durable_execution') is True
    response = {'run': _run_view(run), 'structured': structured, 'partial': False}
    if structured:
        entries, cursor = [], None
        try:
            while True:
                page = read_executions(cursor)
                entries.extend(page.get('executions') or [])
                cursor = page.get('next_cursor')
                if not cursor:
                    break
                if len(entries) >= MAX_SUMMARY_EXECUTIONS:
                    response['partial'] = True
                    break
            definition = read_definition()
        except WorkflowRuntimeConflict as exc:
            if not _not_started(exc):
                raise
            # Queued, not started: the run has no runtime yet, so nothing has run. The workflow it
            # was queued with is the saved one unless it has been revised since.
            definition = workflow
            entries = []
        response['definition'] = run_definition_view(definition)
        response['steps'] = list(summarize_execution_steps(entries).values())
        revision = run.get('definition_revision') or definition.get('definition_revision')
    else:
        items = read_items()
        response['definition'] = plain_definition_view(items, workflow)
        response['steps'] = list(summarize_task_items(items).values())
        revision = run.get('definition_revision')
    runtime = None
    if run.get('durable_execution') is True:
        try:
            runtime = read_runtime()
        except WorkflowRuntimeConflict as exc:
            if not _not_started(exc):
                raise
    response['runtime'] = _runtime_view(runtime)
    response['changed_since'] = _changed_since(workflow, revision)
    return response
