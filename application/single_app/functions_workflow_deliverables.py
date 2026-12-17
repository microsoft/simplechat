# functions_workflow_deliverables.py
"""Files a workflow run delivers: the typed file task, its outcome and the delivered check.

A version 3 durable workflow may hold file tasks (from 1.0.210). A file task has a ``file_output``:
the deliverable it delivers (``{id, description}``), a registry format and profile, and the
render options a chat ``render_file`` step carries (``title``, ``sheet_name``, ``columns``). It
uses no model: the runner renders its one node-output input into a file of the run's own
conversation through the shared generated-file renderer.

When the run ends, each file task has one outcome: ``delivered`` with the file's public card, or
``not_delivered`` with a closed reason. The delivered check is chat's own ``delivery_notes``, called
on a plan view built from those outcomes, so a hand-off run and a chat plan say the same thing
about the same missing file.

A Merge task (``document_action.type == 'merge'``, any definition version) makes a file too, and
from 1.0.213 it has an outcome in the same list. Its deliverable is derived, never stored: id
``merge-<task id>`` and the merged file's name. A third state, ``not_needed``, is a merge that found
nothing to merge: no file was asked of the run, so it adds no "Not delivered" line and does not make
the run partial. A merge checkpointed by an earlier version has no ``file_output``; its outcome is
read from the typed ``merge_summary.status`` it saved.

Everything here is pure: no settings, no storage and no Flask.
"""

from copy import deepcopy
import re

from werkzeug.utils import secure_filename

from functions_workflow_file_output import _registry_entry, WORKFLOW_FILE_INPUT_KINDS


WORKFLOW_FILE_NAME_STEM_MAX_LENGTH = 80

OUTCOME_DELIVERED = 'delivered'
OUTCOME_NOT_DELIVERED = 'not_delivered'
# A Merge task that found nothing to merge (from 1.0.213): no file was due, so nothing is missing.
OUTCOME_NOT_NEEDED = 'not_needed'
# Closed reasons a file was not delivered. A renderer refusal adds its own closed code after a colon.
REASON_RENDER_REFUSED = 'render_refused'
REASON_SOURCE_UNAVAILABLE = 'source_unavailable'
REASON_TASK_FAILED = 'task_failed'
REASON_NOT_RUN = 'not_run'
REASON_NOTHING_TO_MERGE = 'nothing_to_merge'
MERGE_DELIVERABLE_PREFIX = 'merge'
# The task that writes the file's content failed, or its output was not accepted (from 1.0.211).
REASON_SOURCE_NOT_PRODUCED = 'source_not_produced'
# Why each file was not created, in the run's chat message; keyed by the closed reason family.
WORKFLOW_FILE_REASON_SENTENCES = {
    REASON_RENDER_REFUSED: 'Its content could not be made into this format.',
    REASON_SOURCE_UNAVAILABLE: 'The result it is made from could no longer be read.',
    REASON_SOURCE_NOT_PRODUCED: 'The step that writes its content did not finish.',
    REASON_TASK_FAILED: 'Making the file failed.',
    REASON_NOT_RUN: 'The run ended before it was made.',
}
_CAUSE_PATTERN = re.compile(r'[a-z][a-z0-9_]{0,63}\Z')
_STATUS_FOR_OUTCOME = {OUTCOME_DELIVERED: 'completed', OUTCOME_NOT_DELIVERED: 'failed'}


def workflow_file_input_kinds(output_format, profile):
    """The node output kinds a file of this format and profile can be made from, in preference order."""
    entry = _registry_entry(output_format)
    found = next((item for item in entry.profiles if item.profile == profile), None) if entry else None
    if found is None:
        return ()
    return tuple(name for name, kinds in WORKFLOW_FILE_INPUT_KINDS.items() if set(kinds) & set(found.source_kinds))


def workflow_file_name(file_output):
    """The server-derived file name: the title or the deliverable's description, and the format's extension."""
    entry = _registry_entry(file_output['output_format'])
    stem = secure_filename(file_output.get('title') or file_output['deliverable']['description'])
    stem = stem[:WORKFLOW_FILE_NAME_STEM_MAX_LENGTH].strip('._-') or 'workflow-file'
    return f'{stem}.{entry.file_extension}'


def workflow_format_label(output_format):
    """A short, application-owned label for a file format."""
    labels = {
        'docx': 'Word document', 'pdf': 'PDF', 'csv': 'CSV file', 'xlsx': 'Excel workbook',
        'pptx': 'PowerPoint deck', 'md': 'Markdown file', 'txt': 'text file', 'json': 'JSON file',
        'xml': 'XML file', 'yaml': 'YAML file',
    }
    return labels.get(output_format, f'{output_format} file')


def workflow_file_tasks(workflow):
    """The workflow's file tasks, in catalogue order."""
    return [
        task for task in (workflow.get('tasks') or ()) if isinstance(task, dict) and isinstance(task.get('file_output'), dict)
    ]


def is_workflow_merge_task(task):
    """Whether a task's saved document action is a Merge."""
    action = task.get('document_action') if isinstance(task, dict) else None
    return isinstance(action, dict) and action.get('type') == 'merge'


def workflow_produces_files(workflow, task_results=None):
    """Whether a run of this workflow has file outcomes: file tasks, Merge tasks, or a task result with a file."""
    tasks = [task for task in (workflow.get('tasks') or ()) if isinstance(task, dict)]
    return (
        any(isinstance(task.get('file_output'), dict) or is_workflow_merge_task(task) for task in tasks)
        or any(isinstance(item, dict) and isinstance((item.get('result') or {}).get('file_output'), dict)
               for item in task_results or ())
    )


def _outcome(task, state, *, reason=None, card=None, cause=None, source_task_id=None):
    file_output = task['file_output']
    outcome = {
        'task_id': task.get('id'),
        'deliverable': deepcopy(file_output['deliverable']),
        'output_format': file_output['output_format'],
        'state': state,
    }
    if reason:
        outcome['reason'] = reason
    if cause:
        outcome['cause'] = cause
    if source_task_id:
        outcome['source_task_id'] = source_task_id
    if card:
        outcome['card'] = deepcopy(card)
    return outcome


def _merge_file_name(action, card):
    if isinstance(card, dict) and isinstance(card.get('file_name'), str) and card['file_name']:
        return card['file_name']
    # The merge's own naming rule; the merge module loads only for a run that merged files.
    from functions_document_actions import MERGE_KIND_OUTPUT_FORMATS, MERGE_KIND_TABULAR
    from functions_workflow_merge import merge_output_file_name

    action = action if isinstance(action, dict) else {}
    formats = MERGE_KIND_OUTPUT_FORMATS.get(action.get('merge_kind') or MERGE_KIND_TABULAR) or ('csv',)
    return merge_output_file_name(action, action.get('output_format') or formats[0])


def workflow_merge_outcome(task, item):
    """The outcome of one Merge task's file, from its task result (``item``) or ``None`` when it did not run.

    ``task`` is the saved task, or ``{'document_action': ...}`` for a workflow without tasks.
    """
    action = task.get('document_action') if isinstance(task.get('document_action'), dict) else {}
    result = (item or {}).get('result') if isinstance((item or {}).get('result'), dict) else {}
    file_output = result.get('file_output') if isinstance(result.get('file_output'), dict) else None
    if file_output is None and isinstance(result.get('merge_summary'), dict):
        # A merge checkpointed before 1.0.213 saved no file_output; its typed status says what it did.
        # Its file has no run binding, so it is reported but its card is not posted to another chat.
        status = result['merge_summary'].get('status')
        file_output = (
            {'state': OUTCOME_DELIVERED} if status == 'merged'
            else {'state': OUTCOME_NOT_NEEDED, 'reason': REASON_NOTHING_TO_MERGE} if status == REASON_NOTHING_TO_MERGE
            else None
        )
    card = file_output.get('card') if isinstance((file_output or {}).get('card'), dict) else None
    file_name = _merge_file_name(action, card)
    task_id = task.get('id')
    outcome = {
        'task_id': task_id,
        'deliverable': {
            'id': f'{MERGE_DELIVERABLE_PREFIX}-{task_id}' if task_id else MERGE_DELIVERABLE_PREFIX,
            'description': file_name,
        },
        'output_format': (card or {}).get('output_format') or file_name.rsplit('.', 1)[-1],
    }
    if item is None:
        return {**outcome, 'state': OUTCOME_NOT_DELIVERED, 'reason': REASON_NOT_RUN}
    if item.get('status') != 'succeeded' or file_output is None:
        cause = _failure_cause(item)
        return {
            **outcome, 'state': OUTCOME_NOT_DELIVERED, 'reason': REASON_TASK_FAILED,
            **({'cause': cause} if cause else {}),
        }
    if file_output.get('state') == OUTCOME_NOT_NEEDED:
        return {**outcome, 'state': OUTCOME_NOT_NEEDED, 'reason': REASON_NOTHING_TO_MERGE}
    if file_output.get('state') == OUTCOME_DELIVERED:
        return {**outcome, 'state': OUTCOME_DELIVERED, **({'card': deepcopy(card)} if card else {})}
    return {**outcome, 'state': OUTCOME_NOT_DELIVERED, 'reason': str(file_output.get('reason') or REASON_TASK_FAILED)}


def _flow_task_ids(flow):
    """Node id -> task id for every task node of a version 3 flow."""
    found = {}

    def walk(value):
        if isinstance(value, dict):
            if value.get('kind') == 'task' and isinstance(value.get('id'), str) and isinstance(value.get('task_id'), str):
                found[value['id']] = value['task_id']
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(flow)
    return found


def _failure_cause(item):
    """The closed code of why a task did not produce its output: its error code or validation status."""
    code = item.get('error_code')
    if isinstance(code, str) and _CAUSE_PATTERN.match(code):
        return code
    status = item.get('status')
    if status in {'invalid', 'incomplete'}:
        return f'output_{status}'
    validation = ((item.get('result') or {}).get('workflow_validation') or {}) if isinstance(item.get('result'), dict) else {}
    if validation.get('status') in {'invalid', 'incomplete'}:
        return f"output_{validation['status']}"
    return None


def _unproduced_source(task, catalogue, node_tasks, by_task, seen=frozenset()):
    """The task result upstream of a file task that did not produce what it reads, if any.

    Follows the task's node-output bindings to their producer tasks, through producers that were
    skipped without running, to the first that failed or whose output was not accepted. Only
    bindings and saved task results are read.
    """
    for binding in task.get('inputs') or ():
        source = (binding or {}).get('source') or {}
        if source.get('kind', 'node_output') != 'node_output':
            continue
        producer_id = node_tasks.get(source.get('node_id'))
        if not producer_id or producer_id in seen or producer_id not in catalogue:
            continue
        item = by_task.get(producer_id)
        if item is None:
            upstream = _unproduced_source(catalogue[producer_id], catalogue, node_tasks, by_task, seen | {producer_id})
            if upstream is not None:
                return upstream
            continue
        result = item.get('result') if isinstance(item.get('result'), dict) else {}
        validation = result.get('workflow_validation') if isinstance(result.get('workflow_validation'), dict) else {}
        if item.get('status') != 'succeeded' or validation.get('eligible') is False:
            return item
    return None


def workflow_deliverable_outcomes(workflow, task_results=None):
    """One outcome per file-producing task: delivered with its card, or not delivered with a closed reason.

    ``task_results`` are the run's task results (``task``, ``status``, ``result``); a task with none
    did not run. A file whose content task failed, or whose content was not accepted, is
    ``source_not_produced`` with that task's closed ``cause`` and its ``source_task_id`` (from
    1.0.211). File tasks come first, in catalogue order, then Merge tasks and any other task whose
    result carries a ``file_output`` (a runtime choice that resolved to Merge; from 1.0.213).
    Returns ``[]`` for a workflow that makes no files.
    """
    by_task = {}
    for item in task_results or ():
        task = item.get('task') if isinstance(item, dict) else None
        if isinstance(task, dict) and task.get('id'):
            by_task[task['id']] = item
    catalogue = {task['id']: task for task in workflow.get('tasks') or () if isinstance(task, dict) and task.get('id')}
    node_tasks = _flow_task_ids(workflow.get('flow'))
    outcomes = []
    file_task_ids = set()
    for task in workflow_file_tasks(workflow):
        file_task_ids.add(task.get('id'))
        item = by_task.get(task.get('id'))
        if item is None or item.get('status') != 'succeeded':
            # A file whose content was never produced names the task that did not produce it.
            source = _unproduced_source(task, catalogue, node_tasks, by_task, frozenset({task.get('id')}))
            if source is not None:
                outcomes.append(_outcome(
                    task, OUTCOME_NOT_DELIVERED, reason=REASON_SOURCE_NOT_PRODUCED,
                    cause=_failure_cause(source), source_task_id=source['task'].get('id'),
                ))
            elif item is None:
                outcomes.append(_outcome(task, OUTCOME_NOT_DELIVERED, reason=REASON_NOT_RUN))
            else:
                outcomes.append(_outcome(task, OUTCOME_NOT_DELIVERED, reason=REASON_TASK_FAILED,
                                         cause=_failure_cause(item)))
            continue
        result = item.get('result') if isinstance(item.get('result'), dict) else {}
        delivered = result.get('file_output') if isinstance(result.get('file_output'), dict) else {}
        if delivered.get('state') == OUTCOME_DELIVERED and isinstance(delivered.get('card'), dict):
            outcomes.append(_outcome(task, OUTCOME_DELIVERED, card=delivered['card']))
        else:
            outcomes.append(_outcome(
                task, OUTCOME_NOT_DELIVERED, reason=str(delivered.get('reason') or REASON_TASK_FAILED),
            ))
    for task in workflow.get('tasks') or ():
        if not isinstance(task, dict) or task.get('id') in file_task_ids:
            continue
        item = by_task.get(task.get('id'))
        result = (item or {}).get('result') if isinstance((item or {}).get('result'), dict) else {}
        if is_workflow_merge_task(task) or isinstance(result.get('file_output'), dict):
            outcomes.append(workflow_merge_outcome(task, item))
    return outcomes


def workflow_undelivered_outcomes(workflow):
    """Every file task of a run that ended before its files were made, as not delivered.

    Merge tasks are left out: a run record without outcomes is a failed or cancelled run, or one
    saved before 1.0.213, and what its merge did is not known here, so nothing is claimed about it.
    """
    file_task_ids = {task.get('id') for task in workflow_file_tasks(workflow)}
    return [outcome for outcome in workflow_deliverable_outcomes(workflow, []) if outcome['task_id'] in file_task_ids]


def workflow_delivery_notes(outcomes):
    """Chat's delivered check for a run's outcomes: the same "Not delivered" lines a chat plan gets."""
    # The orchestration package is large; it is imported only when a run has files to report.
    from functions_orchestration_deliverables import KIND_FILE, REQUESTED_EXPLICIT, STATUS_PLANNED, delivery_notes
    from functions_orchestration_registry import CAPABILITY_RENDER_FILE

    deliverables, steps, statuses, made, reasons = {}, [], {}, [], {}
    for index, outcome in enumerate(outcomes or ()):
        deliverable = outcome.get('deliverable') if isinstance(outcome, dict) else None
        if not isinstance(deliverable, dict) or not deliverable.get('id') or outcome.get('state') == OUTCOME_NOT_NEEDED:
            # A merge with nothing to merge owed no file, so nothing is missing.
            continue
        deliverables.setdefault(deliverable['id'], {
            'id': deliverable['id'], 'kind': KIND_FILE, 'requested': REQUESTED_EXPLICIT,
            'status': STATUS_PLANNED, 'format': outcome.get('output_format'),
            'description': deliverable.get('description') or '',
        })
        step_id = f'file-{index + 1}'
        steps.append({
            'step_id': step_id, 'capability_id': CAPABILITY_RENDER_FILE, 'enabled': True,
            'delivers': [deliverable['id']],
        })
        statuses[step_id] = _STATUS_FOR_OUTCOME.get(outcome.get('state'), 'failed')
        if outcome.get('state') == OUTCOME_DELIVERED:
            made.append(step_id)
        elif outcome.get('state') == OUTCOME_NOT_DELIVERED:
            family = str(outcome.get('reason') or '').split(':', 1)[0]
            if family in WORKFLOW_FILE_REASON_SENTENCES:
                reasons.setdefault(deliverable['id'], WORKFLOW_FILE_REASON_SENTENCES[family])
    if not steps:
        return ''
    return delivery_notes(
        {'deliverables': list(deliverables.values()), 'steps': steps}, statuses, file_steps_with_outputs=made,
        file_reasons=reasons,
    )


def workflow_delivered_cards(outcomes):
    """The public cards of the files a run delivered, in outcome order."""
    return [
        deepcopy(outcome['card']) for outcome in outcomes or ()
        if isinstance(outcome, dict) and outcome.get('state') == OUTCOME_DELIVERED and isinstance(outcome.get('card'), dict)
    ]
