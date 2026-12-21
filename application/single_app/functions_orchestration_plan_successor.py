# functions_orchestration_plan_successor.py
"""The plan that follows a failed attempt, and the one check every such plan passes.

Version: 1.0.189
Implemented in: 0.261.552

A failed attempt has one kind of successor: a plan, and the completed steps it keeps. The
plan has one of three writers.

- The approved plan itself, run again from the step that failed.
- The server, where it can write the plan from the failed attempt alone: an answer from
  partial results, or a file's content written as the reply.
- The planner, given how every step of the attempt ended. This is the general case, and
  the only one that costs a model call.

Whoever wrote it, a successor that is not the approved plan passes ``check_successor_plan``:

- A step that completed is kept exactly as it ran. Its saved definition is the server's:
  the planner names it and never rewrites it.
- Any other step is replaced or left out. A step that is to run now takes a step ID no
  step of the approved plan has, which the server sees to.
- A new step uses a capability the approved plan uses, or writes from results. It never
  acts outside the conversation and never needs the person's approval to run.
- No step names a source outside the approved plan's sources and the person's selection.
- Every deliverable of the approved plan is still planned, or is stated as not delivered.
  The reply then says so.
- Every document the approved plan required a calculation for (a ``tabular_requirement`` in
  mode ``calculation`` or ``calculation_answer``) is still required in one of those modes
  (``calculation_requirement_dropped``; from 1.0.176). A calculation step that failed may be
  written again, with another question; it is not left out. Until 1.0.176 a revision could
  answer from the prepared rows instead: in run 21 (TRE-14) and run 22 (TRE-10 t1) a
  calculation that ended ``calculation_rule_undefined`` was followed by a plan with no
  calculation step and the requirement lowered to ``overview``, and the answer's figures were
  the composing model's own.

A revision is also refused when a new preparation asks a document, read the same way, for a
column a failed preparation of the attempt was told the table does not have
(``failed_request_repeated``; from 1.0.189). The failed step's observation holds the columns
that do exist, and the planner is shown them. In run 23 (NASA-09 t2) a revision asked for the
same missing column under new step names and was run twice more.

A revision is refused, too, when a step that is to run asks for what a step of this turn asked
for and failed with twice the same way (``failed_request_repeated``, feedback
``steps_that_repeat_a_failed_request``; from 1.0.221). The request is the step's capability,
arguments and inputs, with each step it reads compared by what that step asks, never by its ID:
the server names every step that runs again ``<id>_v<attempt>``, so a name says nothing. Any
failure counts, except one that only waited on a failed step, a provider's passing condition, an
answer's check and a calculation's program (``counted_failure_signature``). The second failure
of one signature in a turn makes it a repeating failure by that fact, and the planner is shown
it on the failed step (``failed_the_same_way``) beside the step's observation. In run 24
(ARMY-10 t2) one table read stopped on the same engine error four times: the revisions asked for
it again, unchanged, under the names ``_v3`` and ``_v3_v4``.

An answer step refused for what its inputs are (observation ``answer_preparation_refused``) is
compared by that condition and not by its request (``step_condition``; from 1.0.248): what its
inputs were checked against and what each reads, without its instruction and without the names
it gives its inputs. When the failure states that the same inputs fail the same way
(``repeats_on_retry``), a step that would meet the same condition is refused after one failure
(``same_condition_as``); other failures are still counted twice. In run 25 (OAGT-04) one answer
step was refused for the same condition four times: each revision reworded its instruction, and
two renamed its inputs, so no request was equal to another.

A plan that breaks one of these is refused with what broke it, by name. The planner is told
through the same bounded correction as for a first plan.

A revision asked for at an answer that states a gap in what was gathered (``gap``; from 1.0.145,
functions_gap_loop) is the planner's decision about that gap, made while the answer waits. The
planner is given the gap and what each completed step read and returned, and replies with a
plan that gathers again or with ``cannot_be_filled``. A plan here runs a step of role gather
that is not a completed step again (``no_new_gather_step``): its capability, arguments and
inputs are not those of any completed step. Another query, another source, or a deeper read of
a source already read is new. A plan without one is refused with what the attempt gathered, as
any other finding is, within the planner's correction allowance.

Before 1.0.145 this rule was applied after the attempt ended, outside the correction: a plan
without a new gather step was final, and from 1.0.132 so was one whose new steps read no source
the server counted as unread. In run 21 three such refusals delivered answers the attempt
already had, 96 to 275 seconds later.

Nothing here reads storage or calls a model. Design: section 7.5 of
docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md.
"""

import json
from copy import deepcopy

from functions_gap_loop import CANNOT_BE_FILLED_REASONS, gap_statements, input_reading, step_definition
from functions_orchestration_registry import (
    CAPABILITY_COMPOSE, ROLE_GATHER, approval_floor_capability_ids, external_effect_capability_ids,
)
from functions_orchestration_failures import (
    ANSWER_PREPARATION_ARGUMENTS, ANSWER_PREPARATION_REFUSED, REQUEST_NAMES_NOT_FOUND, counted_failure_signature,
)
from functions_orchestration_schema import (
    ANSWER_STATES_GAP_CODE, PLAN_DELIVERY_NOW, PlanValidationError, plan_document_ids, preparation_columns_not_found,
    safe_failure, validate_generated_plan_tabular_admission,
)

PLAN_REVISION_CODE = 'plan_revision_invalid'
PLAN_REVISION_ACCEPTED = 'accepted'
PLAN_REVISION_NOT_ACCEPTED = 'not_accepted'
WRITTEN_BY_PLANNER = 'planner'
# The observation a planner is given when it is asked to revise: how the attempt ended.
ATTEMPT_OUTCOME_OBSERVATION = 'attempt_outcome'
# One failed step's finding is shown whole or not at all, so it is never cut mid-value.
FINDING_DETAIL_MAX_CHARS = 6000
# The most statements of what was not found one gap lists for the planner (from 1.0.253). Their
# count is always exact.
GAP_STATEMENTS_SHOWN = 60
_RETAINED = ('completed', 'partial')
_PLANNER_PLAN_FIELDS = (
    'planner_contract_version', 'intent', 'assumptions', 'deliverables', 'steps', 'final_response',
)
_FAILURE_FIELDS = (
    'code', 'message', 'calculation_cause', 'provider_status', 'repeats_on_retry', 'execution_code',
)
# A failed request asked again by a successor plan (from 1.0.189).
FAILED_REQUEST_REPEATED = 'failed_request_repeated'
# A failure of one signature this many times in a turn is a repeating failure (from 1.0.221).
REPEATED_FAILURE_TIMES = 2
# How deep a request's inputs are followed to the steps they read.
_REQUEST_DEPTH_MAX = 32
# How a dataset of a preparation request reads its table: the same values read the same header.
_DATASET_READ_FIELDS = ('sheet', 'header_row', 'cell_range', 'table_id')


def _steps(plan):
    return [step for step in (plan or {}).get('steps') or [] if isinstance(step, dict)]


def _dataset_read(dataset):
    read = {**{name: dataset.get(name) for name in _DATASET_READ_FIELDS}, 'header_row': dataset.get('header_row', 1)}
    return tuple(json.dumps(read[name], sort_keys=True, default=str) for name in _DATASET_READ_FIELDS)


def step_request(step, steps_by_id, _depth=0):
    """What a step asks, whatever it and the steps it reads are called (from 1.0.221).

    Its capability, arguments and inputs (``step_definition``), with each input bound to a step
    of the same plan replaced by what that step asks. Two steps with one request read the same
    thing the same way. The server names a step that runs again ``<id>_v<attempt>``, and the
    steps that read it follow, so step IDs are never compared.
    """
    step = step if isinstance(step, dict) else {}
    inputs = step.get('inputs')
    if isinstance(inputs, dict) and _depth < _REQUEST_DEPTH_MAX:
        resolved = {}
        for name, value in inputs.items():
            binding = value.get('binding') if isinstance(value, dict) else None
            bound = steps_by_id.get(binding.get('step_id')) if isinstance(binding, dict) else None
            if isinstance(bound, dict) and bound is not step:
                value = {
                    **value, 'binding': {
                        **{key: item for key, item in binding.items() if key != 'step_id'},
                        'reads': json.loads(step_request(bound, steps_by_id, _depth + 1)),
                    },
                }
            resolved[name] = value
        step = {**step, 'inputs': resolved}
    return step_definition(step)


def step_condition(step, steps_by_id):
    """What an answer step's inputs are checked against before it writes (from 1.0.248).

    The arguments that check reads (``ANSWER_PREPARATION_ARGUMENTS``) and what each input reads:
    what the bound step asks (``step_request``) or the earlier result, the output, and whether a
    partial or missing one is accepted. Not the instruction, and not what the step calls itself
    or its inputs: none of them changes whether the inputs meet the condition.
    """
    step = step if isinstance(step, dict) else {}
    arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
    reads = []
    for value in (step.get('inputs') or {}).values() if isinstance(step.get('inputs'), dict) else ():
        value = value if isinstance(value, dict) else {}
        binding = value.get('binding') if isinstance(value.get('binding'), dict) else {}
        bound = steps_by_id.get(binding.get('step_id'))
        reads.append(json.dumps({
            'reads': step_request(bound, steps_by_id) if isinstance(bound, dict) and bound is not step else None,
            'existing_result': binding.get('existing_result'), 'output_name': binding.get('output_name'),
            'allow_partial': value.get('allow_partial') is True, 'optional': value.get('optional') is True,
        }, sort_keys=True, ensure_ascii=False, default=str))
    return json.dumps({
        'capability_id': step.get('capability_id'),
        'arguments': {name: arguments.get(name) for name in ANSWER_PREPARATION_ARGUMENTS},
        'reads': sorted(reads),
    }, sort_keys=True, ensure_ascii=False, default=str)


def _refused_condition(row, step, steps_by_id):
    """The condition a failed step was refused for, or None when it was not refused for one."""
    observation = row.get('observation') if isinstance(row.get('observation'), dict) else {}
    if not step or observation.get('code') != ANSWER_PREPARATION_REFUSED:
        return None
    return step_condition(step, steps_by_id)


def _returned(row, output_names):
    """What a completed step returned, by output name: its item count and completeness (1.0.145).

    Read from the step's saved task result. An output the result does not hold is left as it
    was declared. Counts and server codes only.
    """
    task = row.get('task_result') if isinstance(row, dict) else None
    saved = {
        output.get('output_name'): output for output in (task or {}).get('outputs') or ()
        if isinstance(output, dict)
    } if isinstance(task, dict) else {}
    returned = {}
    for name in output_names:
        output = saved.get(name)
        if not isinstance(output, dict):
            continue
        completeness = output.get('completeness') if isinstance(output.get('completeness'), dict) else {}
        returned[name] = {
            **({'items': output['item_count']} if type(output.get('item_count')) is int else {}),
            **({'completeness': completeness['status']} if isinstance(completeness.get('status'), str) else {}),
        }
    return returned


def _same_step(left, right):
    # Imported here, not at the top: the checkpoint module loads the planner, which loads
    # this module for its refusal code, so a top-level import would be circular.
    from functions_orchestration_checkpoints import effective_plan

    return effective_plan({'steps': [left]}) == effective_plan({'steps': [right]})


def _refused(rule, message, **feedback):
    return PlanValidationError(
        message, code=PLAN_REVISION_CODE, rule=rule,
        feedback={'rule': rule, **{name: value for name, value in feedback.items() if value not in (None, [], {})}},
        diagnostics={'successor_rule': rule},
    )


def _planned_deliverables(plan):
    """The deliverables a plan undertook, by ID. The answer the server assumes is not one."""
    return {
        item['id']: item for item in (plan or {}).get('deliverables') or ()
        if isinstance(item, dict) and isinstance(item.get('id'), str)
        and item.get('status') == 'planned' and item.get('implicit') is not True
    }


# The tabular requirement modes the plan validation binds to a calculation step's results.
CALCULATION_REQUIREMENT_MODES = ('calculation', 'calculation_answer')


def calculation_requirements(plan):
    """The documents a plan's enabled steps require a calculation for, each with its mode (1.0.176)."""
    found = {}
    for step in _steps(plan):
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        requirement = arguments.get('tabular_requirement')
        if (
            not step.get('enabled', True) or not isinstance(requirement, dict)
            or requirement.get('mode') not in CALCULATION_REQUIREMENT_MODES
        ):
            continue
        for document_id in requirement.get('document_ids') or ():
            if isinstance(document_id, str):
                found.setdefault(document_id, requirement['mode'])
    return found


def _by_mode(requirements):
    """``{document: mode}`` as the planner reads it: each mode with its documents, sorted."""
    return [
        {'mode': mode, 'document_ids': sorted(doc for doc, held in requirements.items() if held == mode)}
        for mode in CALCULATION_REQUIREMENT_MODES if mode in requirements.values()
    ]


def stated_not_delivered(plan):
    """The IDs a successor plan states it does not deliver, however it was written."""
    return {
        item['id'] for name in ('not_delivered', 'undelivered_files')
        for item in (plan or {}).get(name) or () if isinstance(item, dict) and isinstance(item.get('id'), str)
    }


# What a plan the person must approve adds to the approved one.
WIDER_SCOPE_FIELDS = ('capabilities', 'sources')

# A file refused for the content it was given: the finding's code, as the planner reads it.
RENDER_CONTENT_REFUSED = 'file_content_refused'
CAPABILITY_RENDER_FILE = 'render_file'


def _read_step_ids(step):
    """The steps one step reads a result from, by its input bindings."""
    inputs = step.get('inputs') if isinstance(step, dict) and type(step.get('inputs')) is dict else {}
    return sorted({
        value['binding']['step_id'] for value in inputs.values()
        if type(value) is dict and type(value.get('binding')) is dict
        and isinstance(value['binding'].get('step_id'), str)
    })


def refused_content_producers(plan, render_step_id):
    """The steps that wrote the content a file step was given."""
    return next(
        (_read_step_ids(step) for step in _steps(plan) if step.get('step_id') == render_step_id), [],
    )


def refused_renders(plan, rows):
    """Each file of a failed attempt that was refused for its content.

    Returns ``[(step_id, output_format, producer_step_ids, rule)]`` from the saved step rows.
    """
    found = []
    for step in _steps(plan):
        row = (rows or {}).get(step.get('step_id')) or {}
        refusal = (row.get('failure') or {}).get('render_refusal') if isinstance(row.get('failure'), dict) else None
        if (
            step.get('capability_id') == CAPABILITY_RENDER_FILE and row.get('status') == 'failed'
            and isinstance(refusal, dict) and isinstance(refusal.get('rule'), str)
        ):
            found.append((
                step.get('step_id'), (step.get('arguments') or {}).get('output_format'),
                _read_step_ids(step), refusal['rule'],
            ))
    return found


def wider_scope(wider):
    """What a plan adds to the approved one, as it is saved and compared: sorted names only."""
    wider = wider if isinstance(wider, dict) else {}
    kept = {
        name: sorted({value for value in wider.get(name) or () if isinstance(value, str)})
        for name in WIDER_SCOPE_FIELDS
    }
    return {name: values for name, values in kept.items() if values}


def check_successor_plan(approved, plan, kept, *, selected_document_ids=(), wider=None):
    """Refuse a plan that may not follow a failed attempt of ``approved``.

    ``kept`` are the steps whose saved results the next attempt reuses. A step that
    completed and runs again in a new attempt, such as a file that is rendered anew, is
    not one of them: it is a step to run. Raises ``PlanValidationError`` with the rule and
    the names.

    ``wider`` is a dict to fill, given only for a plan the person will be asked to approve
    (from 1.0.3). A capability the approved plan does not use and a source outside the
    approved plan and the person's selection are then recorded in it and not refused: the
    plan may run once the person says so, and never before. A step that acts outside the
    conversation is refused either way.
    """
    kept = set(kept)
    earlier = {step.get('step_id'): step for step in _steps(approved)}
    written = {step.get('step_id'): step for step in _steps(plan)}
    missing = sorted(kept - set(written))
    if missing:
        raise _refused(
            'completed_step_missing', 'A step that completed is not in the plan.',
            completed_steps_not_in_the_plan=missing,
        )
    changed = sorted(
        step_id for step_id, step in written.items()
        if step_id in kept and not _same_step(step, earlier[step_id])
    )
    if changed:
        raise _refused(
            'completed_step_changed', 'A step that completed was changed.',
            completed_steps_that_were_changed=changed,
        )
    new = {step_id: step for step_id, step in written.items() if step_id not in kept}
    approved_capabilities = {
        step.get('capability_id') for step in earlier.values() if step.get('enabled', True)
    }
    acting = external_effect_capability_ids() | approval_floor_capability_ids()
    outside = sorted({
        step.get('capability_id') for step in new.values()
        if step.get('enabled', True) and step.get('capability_id') in acting
    })
    if outside:
        raise _refused(
            'step_needs_approval',
            'A step that is to run now acts outside the conversation or runs only when the person starts it.',
            capabilities_a_new_step_may_not_use=outside,
        )
    added = sorted({
        step.get('capability_id') for step in new.values()
        if step.get('enabled', True)
        and step.get('capability_id') not in approved_capabilities | {CAPABILITY_COMPOSE}
    })
    if added and wider is not None:
        wider['capabilities'] = added
    elif added:
        raise _refused(
            'capability_outside_approved_plan',
            'A step that is to run now uses a capability the plan as approved does not use.',
            capabilities_not_in_the_approved_plan=added,
            capabilities_the_approved_plan_uses=sorted(
                value for value in approved_capabilities | {CAPABILITY_COMPOSE} if isinstance(value, str)
            ),
        )
    sources = set(plan_document_ids(approved, include_disabled=True)) | {
        value for value in selected_document_ids or () if isinstance(value, str)
    }
    unknown = sorted(set(plan_document_ids(plan, include_disabled=True)) - sources)
    if unknown and wider is not None:
        wider['sources'] = unknown
    elif unknown:
        raise _refused(
            'source_outside_approved_plan',
            'A step names a source that is neither in the plan as approved nor selected for this request.',
            sources_outside_the_approved_plan=unknown,
        )
    before, now = _planned_deliverables(approved), _planned_deliverables(plan)
    stated = stated_not_delivered(plan)
    both = sorted(stated & set(now))
    if both:
        raise _refused(
            'not_delivered_is_planned', 'A deliverable is both planned and listed in not_delivered.',
            deliverables_listed_both_ways=both,
        )
    dropped = sorted(set(before) - set(now) - stated)
    if dropped:
        raise _refused(
            'deliverable_dropped',
            'A deliverable of the plan as approved is neither planned nor listed in not_delivered.',
            deliverables_left_out=dropped,
        )
    altered = sorted(
        identifier for identifier in set(before) & set(now)
        if any(before[identifier].get(name) != now[identifier].get(name) for name in ('kind', 'format'))
    )
    if altered:
        raise _refused(
            'deliverable_changed', 'A deliverable kept its id and changed its kind or format.',
            deliverables_whose_kind_or_format_changed=altered,
        )
    required = calculation_requirements(approved)
    dropped = sorted(set(required) - set(calculation_requirements(plan)))
    if dropped:
        raise _refused(
            'calculation_requirement_dropped',
            'A document the plan as approved required a calculation for is no longer required in one. '
            'Keep a tabular_requirement of that mode for it, read from a calculation step. A '
            'calculation step that failed may be written again with another question; it is not '
            'left out.',
            documents_no_longer_calculated=_by_mode({doc: required[doc] for doc in dropped}),
            calculation_required_for=_by_mode(required),
        )


def _same_way(failures, entry, failure):
    """What the planner is told about a step whose failure repeated in the turn (from 1.0.221).

    How many times, in which attempts and under which step IDs, and the signature's parts: the
    capability, the failure code and the engine's code. The step's observation says what the
    engine or service said about the request.
    """
    return {
        'times': len(failures),
        'attempts': [item['attempt'] for item in failures],
        'step_ids': [item['step_id'] for item in failures],
        'capability_id': entry.get('capability_id'), 'code': failure.get('code'),
        **({'execution_code': failure['execution_code']} if failure.get('execution_code') else {}),
        'same_request_fails_the_same_way': True,
    }


def _finding_shown(finding):
    """A failed step's finding as its planner is shown it, or None when it cannot be shown whole."""
    if not isinstance(finding, dict) or not finding:
        return None
    try:
        size = len(json.dumps(finding, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return None
    if size <= FINDING_DETAIL_MAX_CHARS:
        return deepcopy(finding)
    shown = {name: deepcopy(finding[name]) for name in ('author', 'code', 'rule') if name in finding}
    return {**shown, 'detail_not_shown': 'larger_than_this_request_carries'} if shown else None


class PlanRevision:
    """One revision of a failed attempt's plan: what the planner is given, and what is checked.

    ``steps`` are the attempt's saved step rows, ``kept`` the steps whose results the next
    attempt reuses, and ``findings`` what each failed step's author was last told, by step ID.
    ``reusable`` answers, for a candidate plan, which saved results a next attempt of it
    would reuse; a plan for which that is not exactly ``kept`` cannot be prepared.

    ``gap`` makes it the planner's decision about a gap an answer states (from 1.0.145;
    functions_gap_loop), asked while the attempt is still running: ``step_id``, the answer step;
    ``gaps``, the requirements its check says it met only by stating the gap; ``gathered``, what
    each gather step returned, by step ID. The answer step is then the one held.
    """

    def __init__(
        self, record, steps, kept, *, findings=None, round_number=None, round_limit=None, reusable=None,
        gap=None, earlier=None,
    ):
        self.approved = record['plan']
        self.rows = {row.get('step_id'): row for row in steps or () if isinstance(row, dict)}
        self.completed = {
            step_id for step_id, row in self.rows.items() if row.get('status') in _RETAINED
        }
        self.kept = set(kept) & self.completed
        self.findings = findings if isinstance(findings, dict) else {}
        self.selected = [
            value for value in ((record.get('seeds') or {}).get('document_ids') or ()) if isinstance(value, str)
        ]
        self.attempt = int(record.get('attempt_index') or 1)
        self.round_number, self.round_limit = round_number, round_limit
        self.reusable = reusable
        # What the last plan checked adds to the approved one. Empty for a plan inside it.
        self.wider = {}
        # Whether the planner has been told that a plan which adds to the approved one
        # waits for the person. It is told once; a plan that still adds then stands.
        self._wider_told = False
        self.declared_not_delivered = []
        self._not_delivered_invalid = False
        # The gap the planner decides about, and the answer step that waits for it (from
        # 1.0.145). A plan given for a gap gathers again (``check``: ``no_new_gather_step``).
        self.gap = deepcopy(gap) if isinstance(gap, dict) and isinstance(gap.get('step_id'), str) else None
        self.held = [self.gap['step_id']] if self.gap else []
        # The steps of the last plan checked that gather again.
        self.new_gather = None
        # The turn's earlier attempts, oldest first, as ``(plan, step rows)`` (from 1.0.221):
        # what the repeat rule counts with this attempt's own failures.
        self.earlier = [
            (plan, list(rows or ())) for plan, rows in (earlier or ())
            if isinstance(plan, dict)
        ]

    # The turn's failures ------------------------------------------------------------

    def _failures_of_the_turn(self):
        """Each counted failure of the turn, by signature: the attempt, step ID and request."""
        attempts = [*self.earlier, (self.approved, list(self.rows.values()))]
        found = {}
        for order, (plan, rows) in enumerate(attempts, start=1):
            by_id = {step.get('step_id'): step for step in _steps(plan)}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                step = by_id.get(row.get('step_id'))
                signature = counted_failure_signature(row, (step or {}).get('capability_id'))
                if signature is None:
                    continue
                found.setdefault(signature, []).append({
                    'attempt': order, 'step_id': row.get('step_id'),
                    'request': step_request(step, by_id) if step else None,
                    # What it was refused for, and whether it said the same inputs fail the
                    # same way (from 1.0.248).
                    'condition': _refused_condition(row, step, by_id),
                    'repeats': (row.get('failure') or {}).get('repeats_on_retry') is True,
                    'observation': row.get('observation'),
                })
        return found

    def _repeating(self):
        """The signatures that failed at least twice in the turn, with their failures."""
        return {
            signature: failures for signature, failures in self._failures_of_the_turn().items()
            if len(failures) >= REPEATED_FAILURE_TIMES
        }

    # What the planner reads ---------------------------------------------------------

    def context(self):
        """How the attempt ended, for the planner. Names and codes of this request only."""
        approved = {
            key: deepcopy(self.approved[key]) for key in _PLANNER_PLAN_FIELDS if key in self.approved
        }
        for step in approved.get('steps') or []:
            if isinstance(step, dict):
                # Derived again by validation; the planner writes the plan.
                step.pop('deliverable_context', None)
        if isinstance(approved.get('deliverables'), list):
            approved['deliverables'] = [
                item for item in approved['deliverables']
                if not (isinstance(item, dict) and item.get('implicit') is True)
            ]
        completed, failed, not_run = [], [], []
        repeating = self._repeating()
        gathered = (self.gap or {}).get('gathered') if isinstance((self.gap or {}).get('gathered'), dict) else {}
        for step in _steps(self.approved):
            if not step.get('enabled', True):
                continue
            step_id = step.get('step_id')
            row = self.rows.get(step_id) or {}
            entry = {'step_id': step_id, 'capability_id': step.get('capability_id')}
            failure = row.get('failure') if isinstance(row.get('failure'), dict) else {}
            # What the step's record observed, typed and with its closed code: for a calculation,
            # its filters that kept no rows and what the data holds (from 1.0.46).
            observed = _finding_shown(row.get('observation'))
            observed = {'observation': observed} if observed else {}
            if step_id in self.kept:
                declared = [output for output in step.get('outputs') or () if isinstance(output, dict)]
                # What each output returned, and how many sources a gather step's result cited
                # (from 1.0.145): what the planner weighs a gap against.
                returned = _returned(row, [output.get('name') for output in declared])
                sources = (gathered.get(step_id) or {}).get('sources')
                completed.append({
                    **entry, 'result': 'partial' if row.get('status') == 'partial' else 'complete',
                    'outputs': [
                        {'name': output.get('name'), 'kind': output.get('kind'), **returned.get(output.get('name'), {})}
                        for output in declared
                    ],
                    **({'sources_returned': sources} if type(sources) is int else {}),
                    **observed,
                })
            elif step_id in self.held:
                # The answer that waits for this decision: its gaps are in ``gap``.
                failed.append({**entry, 'failure': {'code': ANSWER_STATES_GAP_CODE}})
            elif row.get('status') == 'failed' and failure.get('code') != 'dependency_unavailable':
                public = safe_failure(failure)
                shown = _finding_shown(self.findings.get(step_id))
                same = repeating.get(counted_failure_signature(row, step.get('capability_id')))
                failed.append({
                    **entry, 'failure': {name: public[name] for name in _FAILURE_FIELDS if name in public},
                    **({'finding': shown} if shown else {}), **observed,
                    # This request failed this way before in the turn (from 1.0.221).
                    **({'failed_the_same_way': _same_way(same, entry, public)} if same else {}),
                })
            else:
                not_run.append({
                    **entry,
                    'because': (
                        'runs_again_in_a_new_attempt' if step_id in self.completed
                        else 'a_step_it_reads_did_not_complete'
                        if failure.get('code') == 'dependency_unavailable' else 'did_not_start'
                    ),
                    **observed,
                })
        return {
            'approved_plan': approved,
            'attempt': {
                'number': self.attempt,
                **({'next': self.round_number + 1, 'last': self.round_limit + 1}
                   if type(self.round_number) is int and type(self.round_limit) is int else {}),
            },
            'completed_steps': completed, 'failed_steps': failed, 'steps_not_run': not_run,
            # The gap the planner decides about (from 1.0.145; functions_gap_loop).
            **({'gap': self._gap_context()} if self.gap else {}),
            'deliverables': [
                {
                    'id': identifier, 'kind': item.get('kind'),
                    **({'format': item['format']} if item.get('format') else {}),
                    'description': item.get('description'),
                }
                for identifier, item in _planned_deliverables(self.approved).items()
            ],
            # What the next plan must still calculate (from 1.0.176; ``check_successor_plan``).
            **({'calculation_required_for': _by_mode(required)}
               if (required := calculation_requirements(self.approved)) else {}),
        }

    def _observed_headers(self):
        """The complete headers failed preparations of the attempt observed, by document and read.

        Each is the ``names_that_exist`` of a step's ``request_names_not_found`` observation of
        kind column, for the dataset of that step's request in that document, read the same way.
        A listing cut short is not a complete header and is left out.
        """
        headers = {}
        for step in _steps(self.approved):
            row = self.rows.get(step.get('step_id')) or {}
            observed = row.get('observation') if isinstance(row.get('observation'), dict) else {}
            if (
                row.get('status') != 'failed' or observed.get('code') != REQUEST_NAMES_NOT_FOUND
                or observed.get('kind') != 'column' or observed.get('names_that_exist_not_all_listed')
                or not isinstance(observed.get('document_id'), str)
            ):
                continue
            request = (step.get('arguments') or {}).get('preparation_request')
            for dataset in (request or {}).get('datasets') or () if isinstance(request, dict) else ():
                if isinstance(dataset, dict) and dataset.get('document_id') == observed['document_id']:
                    headers[(observed['document_id'], _dataset_read(dataset))] = list(observed.get('names_that_exist') or ())
        return headers

    def repeated_requests(self, plan):
        """The steps of ``plan`` to run that ask again for what was refused (1.0.221, 1.0.248).

        A step whose request failed twice the same way, or whose inputs would meet the condition
        an answer step was refused for: after one failure when that failure states the same
        inputs fail the same way, and after two otherwise.
        """
        failed, refused = {}, {}
        for (capability_id, code, _cause, execution_code, _subject), failures in self._failures_of_the_turn().items():
            repeated = len(failures) >= REPEATED_FAILURE_TIMES
            facts = {
                'capability_id': capability_id, 'code': code,
                **({'execution_code': execution_code} if execution_code else {}), 'times': len(failures),
            }
            for item in failures:
                if item['condition'] is not None:
                    if repeated or item['repeats']:
                        shown = _finding_shown(item['observation'])
                        refused.setdefault(item['condition'], {
                            **facts, **({'observation': shown} if shown else {}), 'failed_as': [],
                        })['failed_as'].append(item['step_id'])
                elif repeated and item['request'] is not None:
                    failed.setdefault(item['request'], {**facts, 'failed_as': []})['failed_as'].append(item['step_id'])
        if not failed and not refused:
            return []
        by_id = {step.get('step_id'): step for step in _steps(plan)}
        again = []
        for step in _steps(plan):
            if step.get('step_id') in self.kept or not step.get('enabled', True):
                continue
            match, same = failed.get(step_request(step, by_id)), 'same_request_as'
            if not match and refused:
                match, same = refused.get(step_condition(step, by_id)), 'same_condition_as'
            if match:
                again.append({
                    'step_id': step.get('step_id'),
                    same: list(dict.fromkeys(match['failed_as'])),
                    **{key: value for key, value in match.items() if key != 'failed_as'},
                })
        return again

    def failed_step_count(self):
        return sum(
            1 for row in self.rows.values()
            if row.get('status') == 'failed' and (row.get('failure') or {}).get('code') != 'dependency_unavailable'
        )

    def _gap_context(self):
        """The gap the planner decides about, as it reads it (from 1.0.145).

        The answer step that waits, each requirement its check says it met only by stating
        what was not found, with what the check found and what would fill it, the round, and
        the reasons a ``cannot_be_filled`` reply may give. From 1.0.253 also every statement of
        what was not found with the inputs that show it (``_gap_statements``), how each input of
        the answer was read (``_answer_inputs``), and the turn's earlier rounds.
        """
        inputs = self._answer_inputs()
        capabilities = {step.get('step_id'): step.get('capability_id') for step in _steps(self.approved)}
        rounds = [
            {
                **item,
                'gather_steps': [
                    {
                        'step_id': entry.get('step_id'), 'capability_id': capabilities.get(entry.get('step_id')),
                        'sources_returned': entry.get('sources'), 'new_to_the_turn': entry.get('new_sources'),
                    }
                    for entry in item.get('gather_steps') or () if isinstance(entry, dict)
                ],
            }
            for item in self.gap.get('rounds') or () if isinstance(item, dict)
        ]
        return {
            'answer_step_id': self.gap['step_id'],
            'the_answer_met_these_only_by_stating_what_was_not_found': [
                {
                    'id': item.get('id'), 'requirement': item.get('requirement'),
                    'what_the_check_found': item.get('reason'),
                    'gap_kinds': list(item.get('gap_kinds') or ()), **self._gap_statements(item, inputs),
                }
                for item in self.gap.get('gaps') or () if isinstance(item, dict)
            ],
            **({'answer_inputs': list(inputs.values())} if inputs else {}),
            **({'earlier_rounds': rounds} if rounds else {}),
            **({'round': self.round_number, 'last_round': self.round_limit}
               if type(self.round_number) is int and type(self.round_limit) is int else {}),
            'cannot_be_filled_reasons': list(CANNOT_BE_FILLED_REASONS),
        }

    def _answer_inputs(self):
        """What the answer step that waits reads, by input name, and how each was read (1.0.253).

        Read from the step's bindings and each bound step's saved output: its step, output, how
        its source was read (``input_reading``) and its coverage counts. An input made by an
        earlier turn has no saved row here, so it says only that. One whose producer does not
        record how a source was read has no ``reading``.
        """
        steps = {step.get('step_id'): step for step in _steps(self.approved)}
        answer = steps.get(self.gap['step_id']) or {}
        stated = gap_statements(self.gap.get('gaps'))
        shown = {}
        for name, spec in (answer.get('inputs') or {}).items() if isinstance(answer.get('inputs'), dict) else ():
            binding = spec.get('binding') if isinstance(spec, dict) and isinstance(spec.get('binding'), dict) else {}
            step_id = binding.get('step_id')
            entry = {'input': name}
            if step_id in steps:
                task = (self.rows.get(step_id) or {}).get('task_result')
                output = next((
                    item for item in (task.get('outputs') if isinstance(task, dict) else None) or ()
                    if isinstance(item, dict) and item.get('output_name') == binding.get('output_name')
                ), {})
                completeness = output.get('completeness') if isinstance(output.get('completeness'), dict) else {}
                reading, coverage = input_reading(completeness), completeness.get('coverage')
                entry.update({
                    'step_id': step_id, 'capability_id': steps[step_id].get('capability_id'),
                    'output': binding.get('output_name'), **({'reading': reading} if reading else {}),
                    **({'coverage': {key: coverage.get(key) for key in ('completed', 'expected', 'unit')}}
                       if isinstance(coverage, dict) else {}),
                })
            elif binding.get('existing_result') is not None:
                entry['made_by_an_earlier_turn'] = True
            entry['statements_about_it'] = sum(1 for item in stated if name in (item.get('pieces') or ()))
            shown[name] = entry
        return shown

    @staticmethod
    def _gap_statements(gap, inputs):
        """A gap's statements of what was not found, as the planner reads them (from 1.0.253).

        Each with the answer's inputs the check named as showing it. Listed up to
        ``GAP_STATEMENTS_SHOWN``; the counts are exact. Empty for a check that gave none.
        """
        statements = gap_statements([gap])
        if not statements:
            return {}
        about = [[name for name in item.get('pieces') or () if name in inputs] for item in statements]
        return {
            'statement_count': len(statements),
            'statements_not_attributed': sum(1 for names in about if not names),
            'statements': [
                {'said': item.get('said'), 'about_inputs': names}
                for item, names in list(zip(statements, about))[:GAP_STATEMENTS_SHOWN]
            ],
            **({'statements_not_all_listed': True} if len(statements) > GAP_STATEMENTS_SHOWN else {}),
        }

    def new_gather_steps(self, plan):
        """The steps of ``plan`` that gather again, by step ID (from 1.0.96).

        Each is enabled, of role gather and to run now, not a kept step, and not a step the
        attempt completed written again: its capability, arguments and inputs are not those of
        any completed step, whatever its step ID (``step_definition``). Such a copy reads what
        was read before. Another query, another source or a deeper read is not a copy.
        """
        ran = {
            step_definition(step) for step in _steps(self.approved) if step.get('step_id') in self.completed
        }
        return [
            step.get('step_id') for step in _steps(plan)
            if step.get('enabled', True) and step.get('role') == ROLE_GATHER
            and step.get('step_id') not in self.kept and step_definition(step) not in ran
        ]

    def _require_gather(self, final):
        """Refuse a plan given for a gap that gathers nothing again (from 1.0.145).

        A finding like any other, inside the planner's correction: it names the gather steps
        the attempt completed, whose definitions a new step must not repeat, and the reasons a
        ``cannot_be_filled`` reply may give instead. Before 1.0.145 this was asked after the
        planner's correction, and its refusal was final.
        """
        self.new_gather = self.new_gather_steps(final)
        if self.new_gather:
            return
        raise _refused(
            'no_new_gather_step',
            'The answer states a gap in what was gathered, and this plan runs no step of role gather '
            'that is not a completed step again. A step with the capability, arguments and inputs '
            'of a completed step reads what it read. Run another query, another source, or a deeper '
            'read of a source already read; or, when no gather can fill the gap, reply '
            '{"kind": "cannot_be_filled", "reason": "<one of cannot_be_filled_reasons>"}.',
            completed_gather_steps=sorted(
                step.get('step_id') for step in _steps(self.approved)
                if step.get('step_id') in self.completed and step.get('role') == ROLE_GATHER
            ),
            cannot_be_filled_reasons=list(CANNOT_BE_FILLED_REASONS),
        )

    # What the planner wrote ---------------------------------------------------------

    def _new_id(self, step_id, taken):
        base = f'{step_id}_v{self.attempt + 1}'
        candidate, number = base, 1
        while candidate in taken:
            number += 1
            candidate = f'{base}_{number}'
        taken.add(candidate)
        return candidate

    def merge(self, parsed):
        """The planner's reply with the server's part put in. Never raises.

        A kept step is the saved one, whatever the reply wrote under its step ID, and every
        kept step is in the plan whether or not the reply named it. A step that is to run
        now and carries the step ID of any other step of the approved plan gets a new ID,
        and every binding to it follows: the saved rows of the failed attempt are read by
        step ID, and a step that runs now has none. ``not_delivered`` is taken out and kept
        for the check.
        """
        if not isinstance(parsed, dict):
            return parsed
        raw = deepcopy(parsed)
        listed = raw.pop('not_delivered', None)
        self._not_delivered_invalid = listed is not None and (
            type(listed) is not list or any(not isinstance(value, str) for value in listed)
        )
        self.declared_not_delivered = (
            list(dict.fromkeys(value for value in listed if isinstance(value, str)))
            if type(listed) is list else []
        )
        if type(raw.get('steps')) is not list:
            return raw
        earlier = {step.get('step_id'): step for step in _steps(self.approved)}
        written = [step for step in raw['steps'] if isinstance(step, dict)]
        taken = set(earlier) | {step.get('step_id') for step in written if isinstance(step.get('step_id'), str)}
        renamed = {}
        others = []
        for step in written:
            step_id = step.get('step_id')
            if step_id in self.kept:
                continue
            if isinstance(step_id, str) and step_id in earlier:
                renamed[step_id] = self._new_id(step_id, taken)
            others.append(step)
        for step in others:
            if step.get('step_id') in renamed:
                step['step_id'] = renamed[step['step_id']]
            if type(step.get('depends_on')) is list:
                step['depends_on'] = [renamed.get(value, value) if isinstance(value, str) else value
                                      for value in step['depends_on']]
            for value in (step.get('inputs') or {}).values() if type(step.get('inputs')) is dict else ():
                binding = value.get('binding') if type(value) is dict else None
                if type(binding) is dict and binding.get('step_id') in renamed:
                    binding['step_id'] = renamed[binding['step_id']]
        final = raw.get('final_response')
        if type(final) is dict and final.get('step_id') in renamed:
            final['step_id'] = renamed[final['step_id']]
        raw['steps'] = [
            deepcopy(step) for step in _steps(self.approved) if step.get('step_id') in self.kept
        ] + others
        return raw

    def finish(self, plan):
        """The validated plan as it is saved: kept steps exactly as they ran, and what is not delivered."""
        final = deepcopy(plan)
        earlier = {step.get('step_id'): step for step in _steps(self.approved)}
        final['steps'] = [
            deepcopy(earlier[step['step_id']]) if step.get('step_id') in self.kept else step
            for step in _steps(final)
        ]
        before = _planned_deliverables(self.approved)
        # The plan is the same turn's plan: it keeps the identity the approved one has.
        for name in ('plan_id', 'revision', 'conversation_id', 'user_id', 'turn_id'):
            if name in self.approved:
                final[name] = deepcopy(self.approved[name])
        final['not_delivered'] = [
            {
                'id': identifier, 'kind': before[identifier].get('kind'),
                'description': before[identifier].get('description'),
            }
            for identifier in self.declared_not_delivered if identifier in before
        ]
        return final

    def check(self, plan):
        """Refuse a validated plan that may not follow the attempt. The plan is not changed."""
        before = _planned_deliverables(self.approved)
        if self._not_delivered_invalid:
            raise _refused(
                'not_delivered_invalid', '"not_delivered" is an array of deliverable ids.',
                deliverables_of_the_approved_plan=sorted(before),
            )
        unknown = sorted(set(self.declared_not_delivered) - set(before))
        if unknown:
            raise _refused(
                'not_delivered_unknown', '"not_delivered" lists an id that is not a deliverable of the plan as approved.',
                ids_that_are_not_deliverables=unknown, deliverables_of_the_approved_plan=sorted(before),
            )
        final = self.finish(plan)
        # A revision keeps the approved plan's delivery (from 1.0.208): a chat attempt that
        # failed cannot turn itself into work that runs later or without the person, which is
        # what admits a hand-off.
        approved_delivery = ((self.approved or {}).get('intent') or {}).get('delivery', PLAN_DELIVERY_NOW)
        revised_delivery = ((final or {}).get('intent') or {}).get('delivery', PLAN_DELIVERY_NOW)
        if revised_delivery != approved_delivery:
            raise _refused(
                'delivery_changed', 'A revised plan keeps the delivery of the plan as approved.',
                delivery_of_the_approved_plan=approved_delivery, delivery_of_this_plan=revised_delivery,
            )
        # A plan that reaches for a capability or a source outside the approved plan is
        # not refused: it is kept for the person's approval (open item 75, from 1.0.3).
        added = {}
        check_successor_plan(
            self.approved, final, self.kept, selected_document_ids=self.selected, wider=added,
        )
        added = wider_scope(added)
        if added and not self._wider_told:
            # Told once, as a finding with the names. A plan inside the approved one runs
            # as the next attempt without anyone being asked, so the planner is given the
            # chance to write that plan first.
            self._wider_told = True
            raise _refused(
                'plan_adds_to_the_approved_plan',
                'The plan uses a capability or names a source that the plan as approved does not. '
                'A plan inside the approved plan runs now. A plan that keeps these waits for the '
                'person to approve it.',
                **({'capabilities_not_in_the_approved_plan': added['capabilities']}
                   if added.get('capabilities') else {}),
                **({'sources_outside_the_approved_plan': added['sources']} if added.get('sources') else {}),
                capabilities_the_approved_plan_uses=sorted({
                    step.get('capability_id') for step in _steps(self.approved)
                    if step.get('enabled', True) and isinstance(step.get('capability_id'), str)
                } | {CAPABILITY_COMPOSE}),
            )
        self.wider = added
        if not any(step.get('step_id') not in self.kept for step in _steps(final)):
            raise _refused(
                'nothing_to_run', 'The plan holds no step that is to run now.',
                failed_steps=sorted(
                    step_id for step_id, row in self.rows.items() if row.get('status') == 'failed'
                ),
            )
        if self.gap:
            # A plan given for a gap gathers again (from 1.0.145).
            self._require_gather(final)
        # Content a renderer refused renders the same way again. In one test run a Word file
        # and a PDF were refused on each of three attempts: every revision kept the content
        # and gave the file step a new name (from 1.0.2).
        again = []
        for step in _steps(final):
            if (
                step.get('step_id') in self.kept or not step.get('enabled', True)
                or step.get('capability_id') != CAPABILITY_RENDER_FILE
            ):
                continue
            reads = set(_read_step_ids(step))
            for _refused_step, output_format, producers, rule in refused_renders(self.approved, self.rows):
                if (step.get('arguments') or {}).get('output_format') == output_format and reads & set(producers):
                    again.append({
                        'file_step': step.get('step_id'), 'format': output_format,
                        'reads_the_refused_content_of': sorted(reads & set(producers)), 'refused_for': rule,
                    })
        if again:
            raise _refused(
                'refused_content_rendered_again',
                'A file step reads content that the same file format was refused for in this attempt.',
                file_steps_that_read_refused_content=again,
            )
        # A preparation that asks again for columns a failed one was told its table does not have
        # fails the same way (from 1.0.189). In run 23 (NASA-09 t2) the revision repeated the
        # request under new step names and was run, and failed, twice more.
        observed = self._observed_headers()
        repeated = preparation_columns_not_found(
            {'steps': [step for step in _steps(final) if step.get('step_id') not in self.kept]},
            lambda dataset: observed.get((dataset.get('document_id'), _dataset_read(dataset))),
        ) if observed else []
        if repeated:
            raise _refused(
                FAILED_REQUEST_REPEATED,
                'A preparation step asks a table for a column that a failed step of this attempt was told '
                'the table does not have. Use the table\'s columns as they are named in columns_that_exist.',
                datasets=repeated,
            )
        # A step that asks for what failed twice the same way in this turn (from 1.0.221). In run
        # 24 (ARMY-10 t2) the same table read was run four times under three names.
        again = self.repeated_requests(final)
        if any('same_condition_as' in item for item in again):
            raise _refused(
                FAILED_REQUEST_REPEATED,
                'An answer step would be refused for the same condition as a step of this turn: the '
                'same requirement over inputs that read the same results. Its instruction and the '
                'names of its inputs are not part of the condition. Change the requirement or what '
                'the inputs read, or state the deliverables it serves as not delivered.',
                steps_that_repeat_a_failed_request=again,
            )
        if again:
            raise _refused(
                FAILED_REQUEST_REPEATED,
                'A step asks for exactly what a step of this turn asked for and failed with twice '
                'the same way. Change what the step asks (its operation, source, arguments or '
                'inputs), or state the deliverables it serves as not delivered.',
                steps_that_repeat_a_failed_request=again,
            )
        validate_generated_plan_tabular_admission(final)
        if callable(self.reusable):
            reused = set(self.reusable(final))
            if reused != self.kept:
                raise _refused(
                    'completed_results_not_reusable',
                    'A completed step cannot be reused under this plan, because of what now reads it or what it reads.',
                    completed_steps_this_plan_cannot_reuse=sorted(self.kept - reused),
                    steps_this_plan_would_reuse_without_a_result=sorted(reused - self.kept),
                )
        return final
