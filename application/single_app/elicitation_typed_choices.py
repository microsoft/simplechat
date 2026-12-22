# elicitation_typed_choices.py
"""Questions whose options name an object or a course of action, each option with a typed value (from 1.0.231).

Before 1.0.231 a question such as "use your saved workflow, or create a new one?" was written by
the planner as a string enum of labels. The accepted answer reached the next plan as the label
text, supplemental to the request, and nothing held the plan to it: in run 24, ARMY-10 turn 1,
the person chose "Use <their saved workflow>" and the plan proposed a new workflow anyway, with an
assumption that the request overrode the answer, and read none of the ten selected sources.

Now each such question is one row of ``TYPED_CHOICES``. For its reason the server writes the field
and the options, and every option carries a typed value (``saved_workflow`` with its catalog
handle, ``create_workflow``, ``merge_layout`` with its layout, ``selected_source`` with its
document id). The stored question keeps the server-set spec (``typed_choice``); the answer route
turns an accepted answer into ``accepted_choices`` on the answered record; and the plan is checked
against them (``accepted_choice_findings``, the plan rule ``accepted_choice_contradicted``). The
finding names the accepted value, the question field and the condition that failed, by step id,
and goes back to the planner like any refusal.

The planner's words are never read: not its question text, not its assumptions. The plan's steps
and its stated delivery are what is held to the answer.

``functional_tests/test_orchestration_typed_choices.py`` checks that every reason the server
writes options for has a row here, and every row a plan check, so a new kind of choice cannot be
added without the rule that holds a plan to it.
"""

import copy

from elicitation_choices import MAX_CHOICE_DESCRIPTION_LENGTH, MAX_CHOICE_LABEL_LENGTH, MAX_CHOICES
from elicitation_shapes import shape_of
from functions_orchestration_registry import (
    CAPABILITY_COMPOSE,
    CAPABILITY_DOCUMENT_MERGE,
    CAPABILITY_TABULAR_MERGE,
)
from functions_orchestration_capability_allowlist import CAPABILITY_WORKFLOW_PROPOSE
from functions_orchestration_workflow_availability import workflow_create_finding, workflow_create_refusal

TYPED_CHOICE_SPEC_VERSION = 1

# What the stored question and the answered record carry.
TYPED_CHOICE_SPEC_FIELD = 'typed_choice'
ACCEPTED_CHOICES_FIELD = 'accepted_choices'

# The reasons (``clarification_context.reason``) whose options the server types.
REASON_WORKFLOW_CHOICE = 'workflow_choice'
REASON_MERGE_LAYOUT = 'merge_layout'
REASON_SOURCE_SELECTION = 'source_selection'

# The kinds of a typed option value.
KIND_SAVED_WORKFLOW = 'saved_workflow'
KIND_CREATE_WORKFLOW = 'create_workflow'
KIND_MERGE_LAYOUT = 'merge_layout'
KIND_SELECTED_SOURCE = 'selected_source'

LAYOUT_ONE_SHEET = 'one_sheet'
LAYOUT_SHEET_PER_FILE = 'sheet_per_file'
MERGE_LAYOUTS = (LAYOUT_ONE_SHEET, LAYOUT_SHEET_PER_FILE)
# The labels the person sees: the same words the planner was told before 1.0.231.
MERGE_LAYOUT_LABELS = {
    LAYOUT_ONE_SHEET: 'All rows on one sheet',
    LAYOUT_SHEET_PER_FILE: 'Each file on its own sheet',
}
# A blueprint merge task's kind for each layout; a task with no kind appends rows.
MERGE_TASK_KINDS = {LAYOUT_ONE_SHEET: 'tabular', LAYOUT_SHEET_PER_FILE: 'workbook'}
MERGE_TASK_DEFAULT_KIND = 'tabular'

# The field names the server writes.
WORKFLOW_CHOICE_FIELD = 'workflow_choice'
MERGE_LAYOUT_FIELD = 'merge_layout'
# Option values as the page submits them. A saved workflow's value is its catalog handle.
CREATE_WORKFLOW_VALUE = 'create_workflow'
SAVED_WORKFLOW_VALUE_PREFIX = 'saved_workflow:'

# The plan rule, and the conditions its findings name.
RULE_ACCEPTED_CHOICE_CONTRADICTED = 'accepted_choice_contradicted'
CONDITION_WORKFLOW_NOT_NAMED = 'chosen_workflow_not_named'
CONDITION_WORK_RUN_LATER = 'work_run_later_or_unattended'
CONDITION_DELIVERY_LATER = 'delivery_later_or_unattended'
CONDITION_NEW_WORKFLOW_NOT_PROPOSED = 'new_workflow_not_proposed'
CONDITION_MERGED_OTHER_LAYOUT = 'merged_other_layout'
CONDITION_CHOSEN_SOURCE_UNREAD = 'chosen_source_unread'
CONDITION_UNCHOSEN_SOURCE_READ = 'unchosen_source_read'

# What each condition tells the planner to change.
CONDITION_CORRECTIONS = {
    CONDITION_WORKFLOW_NOT_NAMED: (
        'The person chose to use this saved workflow. Answer now, in chat: name its handle in '
        '"workflows" of the compose step that answers, which is given the workflow\'s tasks and '
        'schedule, with the source-reading steps those tasks need.'
    ),
    CONDITION_WORK_RUN_LATER: (
        'The person chose to use this saved workflow in this chat turn. Do not propose a workflow, '
        'start a run of one or hand work off: remove these steps.'
    ),
    CONDITION_DELIVERY_LATER: (
        'The person chose to use this saved workflow in this chat turn, so the work is delivered '
        'now: set intent.delivery to "now".'
    ),
    CONDITION_NEW_WORKFLOW_NOT_PROPOSED: (
        'The person chose to create a new workflow. Propose it with a workflow_propose step, '
        'beside the steps that answer the current period now.'
    ),
    CONDITION_MERGED_OTHER_LAYOUT: (
        'The person chose this layout for the merged spreadsheet. Merge that way: every row on one '
        'sheet is tabular_merge, then render_file with xlsx (a merge task of kind tabular); each '
        'file on its own sheet is document_merge with kind workbook (a merge task of kind workbook).'
    ),
    CONDITION_CHOSEN_SOURCE_UNREAD: (
        'The person chose these selected sources. Read each of them, naming it in the document_ids '
        'of the step that reads it.'
    ),
    CONDITION_UNCHOSEN_SOURCE_READ: (
        'The person was offered these selected sources and did not choose them. Do not read them: '
        'name only the chosen sources in each step\'s document_ids.'
    ),
}

# What the planner is told when it asks a typed question the server cannot write, by reason.
QUESTION_CORRECTIONS = {
    'workflow_choice_unavailable': (
        'A workflow_choice question can be asked only while a workflow may be proposed for this '
        'request. Plan without it.'
    ),
    'workflow_choice_workflows_invalid': (
        'clarification_context.workflows lists the handles of the workflow_planning.catalog.workflows '
        f'entries that already do what the user asks: at least one, at most {MAX_CHOICES - 1}, each '
        'once. The server writes the question from them; write no requested_schema for it.'
    ),
    'merge_layout_unavailable': (
        'A merge_layout question can be asked only when this request can merge spreadsheets either '
        'way (tabular_merge and document_merge are both available, or a workflow may be proposed). '
        'Plan without it.'
    ),
}


class TypedChoiceQuestionError(ValueError):
    """A typed question the planner can correct. ``reason`` is a key of QUESTION_CORRECTIONS."""

    def __init__(self, reason, guidance=None):
        super().__init__(reason)
        self.reason = reason
        self.guidance = guidance or QUESTION_CORRECTIONS[reason]


class TypedChoiceAnswerError(ValueError):
    """An answer whose value is not one of the question's typed options."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.message = message
        self.field = field


def _offered_workflow(workflow_planning, handle):
    """The catalog entry for ``handle`` when its server-side record exists, else None.

    The same lookup as ``functions_orchestration_schema.workflow_run_catalog_entry``, which this
    module cannot import (the schema module imports this one for its plan rule).
    """
    if not isinstance(workflow_planning, dict) or not isinstance(handle, str):
        return None
    handles = workflow_planning.get('handles')
    records = handles.get('workflows') if isinstance(handles, dict) else None
    record = records.get(handle) if isinstance(records, dict) else None
    if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not record['id'].strip():
        return None
    catalog = workflow_planning.get('catalog')
    entries = catalog.get('workflows') if isinstance(catalog, dict) else None
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and entry.get('handle') == handle:
            return entry
    return None


def _option(value, label, typed, description=''):
    choice = {'value': value, 'label': label[:MAX_CHOICE_LABEL_LENGTH]}
    if description:
        choice['description'] = description[:MAX_CHOICE_DESCRIPTION_LENGTH]
    return choice, typed


def _single_choice_question(elicitation, reason, field, title, options):
    """``(question, spec)`` for one required single-choice field the server writes."""
    choices = [choice for choice, _typed in options]
    question = copy.deepcopy(elicitation)
    question['requested_schema'] = {
        'type': 'object',
        'properties': {field: {'type': 'string', 'title': title, 'enum': [choice['value'] for choice in choices]}},
        'required': [field],
    }
    question['ui_hints'] = {
        'pages': [[field]],
        'fields': {field: {'input': 'choices', 'allow_custom': False, 'choices': choices}},
    }
    spec = {
        'version': TYPED_CHOICE_SPEC_VERSION,
        'reason': reason,
        'field': field,
        'options': {choice['value']: typed for choice, typed in options},
    }
    return question, spec


def workflow_choice_question(elicitation, *, workflow_planning, propose_available):
    """Write the question "use a saved workflow, or create a new one?" from the planner's handles.

    The planner states which saved workflows already do what the person asks, by catalog handle,
    in ``clarification_context.workflows``. One option per workflow ("Use <its stored name>",
    typed ``saved_workflow``) and "Create a new workflow" (typed ``create_workflow``). Any fields
    the planner wrote are not used. Raises ``TypedChoiceQuestionError``.
    """
    if not propose_available or not isinstance(workflow_planning, dict):
        raise TypedChoiceQuestionError('workflow_choice_unavailable')
    finding = workflow_create_finding(workflow_planning)
    if finding is not None:
        # "Create a new workflow" could not be kept, so there is no choice to offer (from 1.0.423).
        raise TypedChoiceQuestionError(finding['code'], workflow_create_refusal(finding))
    handles = (elicitation.get('clarification_context') or {}).get('workflows')
    if (
        not isinstance(handles, list) or not handles or len(handles) > MAX_CHOICES - 1
        or len(set(map(str, handles))) != len(handles)
        or any(_offered_workflow(workflow_planning, handle) is None for handle in handles)
    ):
        raise TypedChoiceQuestionError('workflow_choice_workflows_invalid')
    options = []
    for handle in handles:
        entry = _offered_workflow(workflow_planning, handle)
        name = str(entry.get('name') or 'saved workflow')
        options.append(_option(
            SAVED_WORKFLOW_VALUE_PREFIX + handle, f'Use {name}',
            {'kind': KIND_SAVED_WORKFLOW, 'workflow': handle},
            str(entry.get('trigger_summary') or ''),
        ))
    options.append(_option(CREATE_WORKFLOW_VALUE, 'Create a new workflow', {'kind': KIND_CREATE_WORKFLOW}))
    return _single_choice_question(
        elicitation, REASON_WORKFLOW_CHOICE, WORKFLOW_CHOICE_FIELD,
        'Use a saved workflow, or create a new one?', options,
    )


def merge_layout_question(elicitation, *, available_capability_ids):
    """Write the question "one sheet or a sheet per file?" for a spreadsheet merge.

    Asked only when the request can merge either way: in chat (tabular_merge and document_merge)
    or in a proposed workflow's merge task. Raises ``TypedChoiceQuestionError``.
    """
    available = set(available_capability_ids or ())
    # Either way in chat, or a proposed workflow's merge task, which takes either kind.
    if not (
        {CAPABILITY_TABULAR_MERGE, CAPABILITY_DOCUMENT_MERGE} <= available
        or CAPABILITY_WORKFLOW_PROPOSE in available
    ):
        raise TypedChoiceQuestionError('merge_layout_unavailable')
    options = [
        _option(layout, MERGE_LAYOUT_LABELS[layout], {'kind': KIND_MERGE_LAYOUT, 'layout': layout})
        for layout in MERGE_LAYOUTS
    ]
    return _single_choice_question(
        elicitation, REASON_MERGE_LAYOUT, MERGE_LAYOUT_FIELD,
        'How should the merged spreadsheet be laid out?', options,
    )


def source_selection_spec(question):
    """The spec of a which-source question whose choices the server wrote, or None.

    ``offer_selection_choices`` writes the field ``clarification_context.field`` names from the
    selected sources the request may mean, each choice's value a document id. Any other
    ``source_selection`` question (about something that is not a selected source) is not typed.
    """
    context = question.get('clarification_context') if isinstance(question, dict) else None
    field = context.get('field') if isinstance(context, dict) else None
    hints = ((question.get('ui_hints') or {}).get('fields') or {}) if isinstance(question, dict) else {}
    hint = hints.get(field) if isinstance(field, str) and isinstance(hints, dict) else None
    identifiers = context.get('document_ids') if isinstance(context, dict) else None
    if not isinstance(hint, dict) or hint.get('allow_custom') is not False or not identifiers:
        return None
    values = [choice.get('value') for choice in hint.get('choices') or () if isinstance(choice, dict)]
    if values != list(identifiers):
        return None
    return {
        'version': TYPED_CHOICE_SPEC_VERSION,
        'reason': REASON_SOURCE_SELECTION,
        'field': field,
        'options': {value: {'kind': KIND_SELECTED_SOURCE, 'document_id': value} for value in values},
    }


def typed_choice_spec_is_admitted(question, spec):
    """Whether the stored question's field is a choice control the page draws (``typed_options``)."""
    schema = question.get('requested_schema') if isinstance(question, dict) else None
    rules = ((schema or {}).get('properties') or {}).get(spec.get('field')) if isinstance(spec, dict) else None
    hint = ((question.get('ui_hints') or {}).get('fields') or {}).get(spec.get('field'))
    row = shape_of(rules, hint)
    return bool(row and row.get('typed_options'))


def accepted_choices(spec, validated):
    """The record an accepted answer adds: ``{'reason', 'field', 'values', 'not_chosen'}``, or None.

    ``values`` are the typed values of the options the person chose, in the question's order;
    ``not_chosen`` those of the options offered and not chosen. A declined or cancelled answer has
    none. Raises ``TypedChoiceAnswerError`` for a value that is not one of the options.
    """
    if (validated or {}).get('action') != 'accept':
        return None
    if not isinstance(spec, dict) or spec.get('version') != TYPED_CHOICE_SPEC_VERSION:
        raise TypedChoiceAnswerError('This question changed. Send the request again.')
    field = spec['field']
    answer = (validated.get('content') or {}).get(field)
    chosen = answer if isinstance(answer, list) else [answer] if answer is not None else []
    options = spec.get('options') or {}
    if any(value not in options for value in chosen):
        raise TypedChoiceAnswerError('Choose one of the options offered.', field=field)
    if not chosen:
        return None
    return {
        'reason': spec['reason'],
        'field': field,
        'values': [copy.deepcopy(typed) for value, typed in options.items() if value in chosen],
        'not_chosen': [copy.deepcopy(typed) for value, typed in options.items() if value not in chosen],
    }


def accepted_choices_from(answered_questions):
    """The turn's accepted typed choices, each with the question it answered, latest last."""
    found = []
    for answer in answered_questions or ():
        record = answer.get(ACCEPTED_CHOICES_FIELD) if isinstance(answer, dict) else None
        if isinstance(record, dict) and record.get('values'):
            found.append({'elicitation_id': answer.get('elicitation_id'), **copy.deepcopy(record)})
    return found


def unchosen_source_ids(choices):
    """Selected sources the person was offered and did not choose: the plan need not read them."""
    return [
        typed['document_id'] for choice in choices or () if choice.get('reason') == REASON_SOURCE_SELECTION
        for typed in choice.get('not_chosen') or () if typed.get('kind') == KIND_SELECTED_SOURCE
    ]


# --------------------------------------------------------------------------------------
# The plan checks, one per kind of typed value
# --------------------------------------------------------------------------------------

def _step_ids(steps):
    return [step['step_id'] for step in steps]


def _proposed_merge_kinds(step):
    """The merge kinds of a proposed workflow's merge tasks."""
    blueprint = (step.get('arguments') or {}).get('blueprint')
    tasks = blueprint.get('tasks') if isinstance(blueprint, dict) else None
    tasks = tasks if isinstance(tasks, list) else []
    return [
        task['merge'].get('kind') or MERGE_TASK_DEFAULT_KIND
        for task in tasks if isinstance(task, dict) and isinstance(task.get('merge'), dict)
    ]


def _check_saved_workflow(value, facts, workflow_planning):
    handle = value.get('workflow')
    problems = []
    later = [step for step in facts['steps'] if step.get('capability_id') in facts['later_capabilities']]
    if later:
        problems.append((CONDITION_WORK_RUN_LATER, _step_ids(later)))
    if facts['delivery_later']:
        problems.append((CONDITION_DELIVERY_LATER, []))
    # Held only while the workflow is still offered: one deleted since the answer cannot be named.
    if _offered_workflow(workflow_planning, handle) is not None and not any(
        step.get('capability_id') == CAPABILITY_COMPOSE
        and handle in ((step.get('arguments') or {}).get('workflows') or ())
        for step in facts['steps']
    ):
        problems.append((CONDITION_WORKFLOW_NOT_NAMED, []))
    return problems


def _check_create_workflow(_value, facts, workflow_planning):
    # The person chose a new workflow, and the limit was reached since: no plan can propose one.
    if workflow_create_finding(workflow_planning) is not None:
        return []
    if any(step.get('capability_id') == CAPABILITY_WORKFLOW_PROPOSE for step in facts['steps']):
        return []
    return [(CONDITION_NEW_WORKFLOW_NOT_PROPOSED, [])]


def _check_merge_layout(value, facts, _workflow_planning):
    layout = value.get('layout')
    other = [
        step for step in facts['steps']
        if (layout == LAYOUT_ONE_SHEET and step.get('capability_id') == CAPABILITY_DOCUMENT_MERGE
            and (step.get('arguments') or {}).get('kind') == 'workbook')
        or (layout == LAYOUT_SHEET_PER_FILE and step.get('capability_id') == CAPABILITY_TABULAR_MERGE)
        or (step.get('capability_id') == CAPABILITY_WORKFLOW_PROPOSE and any(
            kind in MERGE_TASK_KINDS.values() and kind != MERGE_TASK_KINDS.get(layout)
            for kind in _proposed_merge_kinds(step)
        ))
    ]
    return [(CONDITION_MERGED_OTHER_LAYOUT, _step_ids(other))] if other else []


def _check_selected_source(value, facts, _workflow_planning):
    if value.get('document_id') in facts['read_document_ids']:
        return []
    return [(CONDITION_CHOSEN_SOURCE_UNREAD, [])]


def _check_unchosen_sources(choice, facts):
    read = [
        typed['document_id'] for typed in choice.get('not_chosen') or ()
        if typed.get('kind') == KIND_SELECTED_SOURCE and typed.get('document_id') in facts['read_document_ids']
    ]
    return [(CONDITION_UNCHOSEN_SOURCE_READ, [], read)] if read else []


# One row per reason the server types: the builder of its field, and the check of each kind of
# value its options carry. A planner-written requested_schema for these reasons is never used.
TYPED_CHOICES = {
    REASON_WORKFLOW_CHOICE: {
        'builder': 'workflow_choice_question',
        'checks': {KIND_SAVED_WORKFLOW: _check_saved_workflow, KIND_CREATE_WORKFLOW: _check_create_workflow},
    },
    REASON_MERGE_LAYOUT: {
        'builder': 'merge_layout_question',
        'checks': {KIND_MERGE_LAYOUT: _check_merge_layout},
    },
    REASON_SOURCE_SELECTION: {
        # The choices are written by offer_selection_choices (functions_orchestration_source_context).
        'builder': 'source_selection_spec',
        'checks': {KIND_SELECTED_SOURCE: _check_selected_source},
    },
}
# The reasons whose question the server writes whole from the planner's typed statement.
SERVER_WRITTEN_REASONS = (REASON_WORKFLOW_CHOICE, REASON_MERGE_LAYOUT)


def accepted_choice_findings(choices, facts, workflow_planning=None):
    """Where a plan contradicts the person's accepted typed choices, as typed findings.

    ``choices`` are from ``accepted_choices_from``. ``facts`` describe the plan as the schema
    module reads it: ``steps`` (enabled, with ids), ``read_document_ids`` (a set),
    ``delivery_later`` (bool) and ``later_capabilities``. Returns
    ``[{'elicitation_id', 'field', 'accepted', 'condition', 'steps', ...}]``; empty when the plan
    keeps every answer.
    """
    findings = []
    for choice in choices or ():
        row = TYPED_CHOICES.get(choice.get('reason'))
        if row is None:
            continue
        base = {'elicitation_id': choice.get('elicitation_id'), 'field': choice.get('field')}
        for value in choice.get('values') or ():
            check = row['checks'].get(value.get('kind'))
            for condition, steps in (check(value, facts, workflow_planning) if check else ()):
                findings.append({**base, 'accepted': copy.deepcopy(value), 'condition': condition, 'steps': steps})
        if choice.get('reason') == REASON_SOURCE_SELECTION:
            for condition, steps, read in _check_unchosen_sources(choice, facts):
                findings.append({
                    **base, 'accepted': copy.deepcopy(choice.get('values')), 'condition': condition,
                    'steps': steps, 'unchosen_document_ids': read,
                })
    return findings


def accepted_choice_feedback(findings, limit):
    """The typed feedback of an ``accepted_choice_contradicted`` refusal."""
    return {
        'accepted_choices_contradicted': [
            {**finding, 'correction': CONDITION_CORRECTIONS[finding['condition']]}
            for finding in findings[:limit]
        ],
    }


__all__ = [
    'ACCEPTED_CHOICES_FIELD',
    'CONDITION_CORRECTIONS',
    'KIND_CREATE_WORKFLOW',
    'KIND_MERGE_LAYOUT',
    'KIND_SAVED_WORKFLOW',
    'KIND_SELECTED_SOURCE',
    'MERGE_LAYOUT_LABELS',
    'REASON_MERGE_LAYOUT',
    'REASON_SOURCE_SELECTION',
    'REASON_WORKFLOW_CHOICE',
    'RULE_ACCEPTED_CHOICE_CONTRADICTED',
    'SERVER_WRITTEN_REASONS',
    'TYPED_CHOICES',
    'TYPED_CHOICE_SPEC_FIELD',
    'TypedChoiceAnswerError',
    'TypedChoiceQuestionError',
    'accepted_choice_feedback',
    'accepted_choice_findings',
    'accepted_choices',
    'accepted_choices_from',
    'merge_layout_question',
    'source_selection_spec',
    'typed_choice_spec_is_admitted',
    'unchosen_source_ids',
    'workflow_choice_question',
]
