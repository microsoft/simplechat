# functions_orchestration_plan_successor.py
"""The plan that follows a failed attempt, and the one check every such plan passes.

Version: 1.0.132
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

A plan that breaks one of these is refused with what broke it, by name. The planner is told
through the same bounded correction as for a first plan.

A plan that follows an attempt holding an answer that states a gap in what was gathered must
gather again (``PlanRevision.require_gather``; from 1.0.96): it runs a step of role gather that
no completed step already is. The planner is told so in ``held_answer`` before it writes. A plan
without one is not run and not corrected: it is the planner's word that nothing more can be
gathered, and the held answer is delivered as it stands. In run 19, 11 of 13 revisions after a
held answer kept every gather step and only wrote the answer again, and 10 of those 13 answers
stated the same gap again, three to 24 minutes later.

From 1.0.132 that step must read something the attempt did not: a document the person
selected that the attempt's plan did not read, or the web when the plan read none of it and
the turn may (``something_new``, which the server recorded with the held answer). An answer is held only when
there is such a thing. A plan whose new gather steps read only what was read before is not run
(``gather_reads_nothing_new``), and the held answer is delivered as it stands. In run 20 every
one of 14 held answers gathered again and three closed their gap.

Nothing here reads storage or calls a model. Design: section 7.5 of
docs/explanation/features/ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md.
"""

import json
from copy import deepcopy

from functions_orchestration_registry import (
    CAPABILITY_COMPOSE, ROLE_GATHER, approval_floor_capability_ids, external_effect_capability_ids,
)
from functions_orchestration_progress import NEW_CAPABILITIES, NEW_SOURCES
from functions_orchestration_schema import (
    ANSWER_STATES_GAP_CODE, PlanValidationError, plan_document_ids, safe_failure,
    validate_generated_plan_tabular_admission,
)

PLAN_REVISION_CODE = 'plan_revision_invalid'
PLAN_REVISION_ACCEPTED = 'accepted'
PLAN_REVISION_NOT_ACCEPTED = 'not_accepted'
WRITTEN_BY_PLANNER = 'planner'
# The observation a planner is given when it is asked to revise: how the attempt ended.
ATTEMPT_OUTCOME_OBSERVATION = 'attempt_outcome'
# One failed step's finding is shown whole or not at all, so it is never cut mid-value.
FINDING_DETAIL_MAX_CHARS = 6000
_RETAINED = ('completed', 'partial')
_PLANNER_PLAN_FIELDS = (
    'planner_contract_version', 'intent', 'assumptions', 'deliverables', 'steps', 'final_response',
)
_FAILURE_FIELDS = ('code', 'message', 'calculation_cause', 'provider_status', 'repeats_on_retry')


def _steps(plan):
    return [step for step in (plan or {}).get('steps') or [] if isinstance(step, dict)]


# What the planner is told about an attempt that holds an answer stating a gap in what was
# gathered (from 1.0.96), beside the held step's failure and finding: which plan runs next. From
# 1.0.132 the step must read something the attempt did not, which ``something_new`` names.
HELD_ANSWER_RULE = {
    'a_plan_runs_next_only_with': 'a_step_of_role_gather_that_runs_now_and_is_not_a_completed_step_again',
    'that_step_reads': 'a_source_in_something_new_unread_sources_or_uses_a_capability_in_something_new_unused_capabilities',
    'without_one': 'the_held_answer_is_delivered_as_it_stands_and_the_plan_does_not_run',
}


def _something_new(rows):
    """What the held answers' attempt did not read, as the server recorded it with each (1.0.132).

    The selected documents its plan did not read, and the web capabilities of the turn when it
    read none of the web (``gather_again_new`` on the held step's answer check). A held answer saved without them
    names nothing, so no plan that follows it reads anything new.
    """
    sources, capabilities = set(), set()
    for row in rows:
        report = row.get('task_completeness') if isinstance(row, dict) else None
        new = report.get('gather_again_new') if isinstance(report, dict) else None
        if isinstance(new, dict):
            sources.update(value for value in new.get(NEW_SOURCES) or () if isinstance(value, str))
            capabilities.update(value for value in new.get(NEW_CAPABILITIES) or () if isinstance(value, str))
    return {NEW_SOURCES: sorted(sources), NEW_CAPABILITIES: sorted(capabilities)}


def _definition(step):
    """What a step does, whatever its step ID: its capability, arguments and inputs."""
    return json.dumps(
        {name: step.get(name) for name in ('capability_id', 'arguments', 'inputs')},
        sort_keys=True, ensure_ascii=False, default=str,
    )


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
    """

    def __init__(
        self, record, steps, kept, *, findings=None, round_number=None, round_limit=None, reusable=None,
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
        # The steps whose prepared answer the attempt holds because it states a gap in what was
        # gathered (functions_orchestration_progress.answer_held). A plan that follows one must
        # gather again (``require_gather``; from 1.0.96).
        self.held = sorted(
            step_id for step_id, row in self.rows.items()
            if isinstance(step_id, str) and row.get('status') == 'failed'
            and (row.get('failure') or {}).get('code') == ANSWER_STATES_GAP_CODE
        )
        # The steps of the last plan given to ``require_gather`` that gather again.
        self.new_gather = None
        # What the attempt did not read, which a step that gathers again must read (from 1.0.132).
        self.something_new = _something_new(self.rows.get(step_id) for step_id in self.held)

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
                completed.append({
                    **entry, 'result': 'partial' if row.get('status') == 'partial' else 'complete',
                    'outputs': [
                        {'name': output.get('name'), 'kind': output.get('kind')}
                        for output in step.get('outputs') or () if isinstance(output, dict)
                    ],
                    **observed,
                })
            elif row.get('status') == 'failed' and failure.get('code') != 'dependency_unavailable':
                public = safe_failure(failure)
                shown = _finding_shown(self.findings.get(step_id))
                failed.append({
                    **entry, 'failure': {name: public[name] for name in _FAILURE_FIELDS if name in public},
                    **({'finding': shown} if shown else {}), **observed,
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
            # The answer the attempt holds, and which plan runs next (from 1.0.96).
            **({'held_answer': {
                'step_ids': list(self.held), **HELD_ANSWER_RULE, 'something_new': deepcopy(self.something_new),
            }} if self.held else {}),
            'deliverables': [
                {
                    'id': identifier, 'kind': item.get('kind'),
                    **({'format': item['format']} if item.get('format') else {}),
                    'description': item.get('description'),
                }
                for identifier, item in _planned_deliverables(self.approved).items()
            ],
        }

    def failed_step_count(self):
        return sum(
            1 for row in self.rows.values()
            if row.get('status') == 'failed' and (row.get('failure') or {}).get('code') != 'dependency_unavailable'
        )

    def new_gather_steps(self, plan):
        """The steps of ``plan`` that gather again, by step ID (from 1.0.96).

        Each is enabled, of role gather and to run now, not a kept step, and not a step the
        attempt completed written again: its capability, arguments and inputs are not those of
        any completed step, whatever its step ID. Such a copy reads what was read before.
        """
        ran = {
            _definition(step) for step in _steps(self.approved) if step.get('step_id') in self.completed
        }
        return [
            step.get('step_id') for step in _steps(plan)
            if step.get('enabled', True) and step.get('role') == ROLE_GATHER
            and step.get('step_id') not in self.kept and _definition(step) not in ran
        ]

    def require_gather(self, plan):
        """Refuse a plan that follows a held answer and gathers nothing new (from 1.0.96).

        Asked by the server once the planner's plan has passed ``check``, never inside the
        planner's correction: the planner was told the rule in ``held_answer``, so a plan without
        a new gather step is its word that nothing more can be gathered. The held answer is then
        delivered as it stands, with no other model call. Anything else passes unchanged.
        """
        if not self.held:
            return
        self.new_gather = self.new_gather_steps(plan)
        if not self.new_gather:
            raise _refused(
                'no_new_gather_step',
                'The attempt holds an answer that states a gap in what was gathered, and the plan '
                'runs no step that gathers again. The held answer is delivered as it stands.',
                held_answer_steps=list(self.held),
                completed_gather_steps=sorted(
                    step.get('step_id') for step in _steps(self.approved)
                    if step.get('step_id') in self.completed and step.get('role') == ROLE_GATHER
                ),
            )
        # From 1.0.132 a step that gathers again reads something the attempt did not.
        by_id = {step.get('step_id'): step for step in _steps(plan)}
        if not any(self.reads_something_new(by_id[step_id]) for step_id in self.new_gather):
            raise _refused(
                'gather_reads_nothing_new',
                'The attempt holds an answer that states a gap in what was gathered, and no step of '
                'the plan that gathers again reads a source the attempt did not read or uses a '
                'capability it did not use. The held answer is delivered as it stands.',
                held_answer_steps=list(self.held), new_gather_steps=list(self.new_gather),
                something_new=deepcopy(self.something_new),
            )

    def reads_something_new(self, step):
        """Whether a step that gathers again reads what the attempt did not (from 1.0.132).

        It uses a capability in ``unused_capabilities``, names a source in ``unread_sources``, or
        is a search of the person's selection, which holds those sources.
        """
        unread = set(self.something_new[NEW_SOURCES])
        arguments = step.get('arguments') if isinstance(step.get('arguments'), dict) else {}
        return (
            step.get('capability_id') in self.something_new[NEW_CAPABILITIES]
            or bool(unread & set(plan_document_ids({'steps': [step]})))
            or (bool(unread) and step.get('capability_id') == 'document_search' and not arguments.get('document_ids'))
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
