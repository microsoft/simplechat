# functions_orchestration_field_requests.py
"""The form the server writes before a step that needs something only the person can give.

Version: 1.0.268
Implemented in: 1.0.268

A plan states ``ask`` for a recipient or a time nobody gave (functions_orchestration_person_fields).
Before the first step that asks, the server writes one form for every such field of the run, saves
it as the same actor-private question an agent's form is, and the run waits as it does for an
agent's. Nothing here calls a model.

What was asked is also kept on the run, in ``step_field_requests``, because the question record is
deleted 24 hours after it was made. Each entry has one outcome, settled once while the run is owned:

- ``answered``: the typed values by point;
- ``continued_without``: the person chose to go on without giving them;
- ``expired``: nobody answered in time.

A point without a value is a closed reason, and its email or invite is not made. A turn raises one
form for what its plan states (``FORMS_PER_TURN`` is the bound for every kind of form together),
and a point that was asked for is never asked for again.
"""

import logging
import time
from contextlib import nullcontext
from copy import deepcopy
from datetime import datetime, timezone

from azure.core.exceptions import AzureError

from action_credential_contracts import ActionCredentialError
from action_credential_deadline import OUTCOME_PENDING, run_form_waits
from agent_interaction_contracts import UserInputError
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_completed_results import public_completed_results
from functions_orchestration_person_fields import (
    EXPIRED, FORM_UNAVAILABLE, LIMIT_REACHED, NO_ONE_TO_ASK, NOT_GIVEN, asked_points, form_question, form_values,
    makes_only_asked,
)
from functions_user_input import (
    STEP_FIELDS_CHOICES, close_field_form, read_field_form, request_step_fields, safe_request,
)


FORMS_PER_TURN = 2
MAX_FORM_FIELDS = 12

OUTCOME_ANSWERED = 'answered'
OUTCOME_CONTINUED_WITHOUT = 'continued_without'
OUTCOME_EXPIRED = 'expired'
_REASONS = {OUTCOME_CONTINUED_WITHOUT: NOT_GIVEN, OUTCOME_EXPIRED: EXPIRED, OUTCOME_ANSWERED: NOT_GIVEN}

LEDGER_ASKED = 'step_fields_asked'
LEDGER_SETTLED = 'step_fields_answered'
LEDGER_NOT_ASKED = 'step_fields_not_asked'

# A run that waits for its person's own page is never a run the scheduler can advance.
_SESSION_CAPABILITIES = ('action_invoke', 'agent_invoke')
NO_SCHEDULED_TIME = '9999-12-31T00:00:00+00:00'

_STORE_ERRORS = (AzureError, ActionCredentialError, UserInputError, LookupError, PermissionError)


def field_request_entries(record):
    entries = record.get('step_field_requests') if isinstance(record, dict) else None
    return [entry for entry in entries if isinstance(entry, dict)] if isinstance(entries, list) else []


def person_field_answers(record):
    """What this turn's forms asked and were given, as the planner is told. None when none was raised."""
    answers, not_given = [], []
    for entry in field_request_entries(record):
        if entry.get('outcome') == OUTCOME_PENDING:
            continue
        for point in entry.get('points') or ():
            told = {key: point[key] for key in ('function', 'field', 'item')}
            if point['key'] in (entry.get('values') or {}):
                answers.append({**told, 'value': deepcopy(entry['values'][point['key']])})
            else:
                not_given.append({**told, 'reason': _REASONS[entry['outcome']]})
    return {'answers': answers, 'not_given': not_given} if answers or not_given else None


def form_choices(record, request_id):
    """What the person can do with one of the run's own forms; None for any other question."""
    owned = any(entry['request_id'] == request_id for entry in field_request_entries(record))
    return list(STEP_FIELDS_CHOICES) if owned else None


def form_draft(record, step_id):
    """A finished result listed beside an open form, as ``completed_results`` lists its own."""
    return next((
        item for entry in run_form_waits(record) for item in entry.get('about') or ()
        if item.get('step_id') == step_id
    ), None)


def session_needed_after_forms(record):
    """Whether what is left to run, should the open forms expire, needs the person's session.

    An action or an agent runs with it. A step whose every email or invite needed an answer does
    no such work once none came: it only says what was not made.
    """
    if not run_form_waits(record):
        return False
    states = {row.get('step_id'): row.get('status') for row in record.get('execution_steps') or ()}
    return any(
        step.get('enabled', True) and step.get('capability_id') in _SESSION_CAPABILITIES
        and states.get(step['step_id'], 'pending') in ('pending', 'running', 'waiting') and not makes_only_asked(step)
        for step in (record.get('plan') or {}).get('steps') or ()
    )


def scheduler_not_before(record, requires_session):
    """When the scheduler may next look at a waiting run, or None when its form does not decide that."""
    waits = run_form_waits(record)
    if not waits:
        return None
    if requires_session:
        return NO_SCHEDULED_TIME
    return datetime.fromtimestamp(max(entry['expires_at'] for entry in waits), tz=timezone.utc).isoformat()


def close_run_forms(record):
    """Withdraw a finished run's unanswered forms, so no page asks for what nothing will use."""
    for entry in run_form_waits(record, waiting_only=False):
        try:
            close_field_form(record['user_id'], entry['request_id'])
        except _STORE_ERRORS as error:
            # Gone, or answered at the same moment. The run's outcome stands either way.
            log_event(
                '[ORCHESTRATION_RUNS] A form of a finished run was not withdrawn.', level=logging.WARNING,
                extra={
                    **workflow_log_context(run_id=record.get('id'), conversation_id=record.get('conversation_id')),
                    'stage': 'field_request', 'error_type': type(error).__name__,
                },
            )


class FieldRequests:
    """One executing run's forms. Every write goes through the lease that owns the run.

    ``read`` and ``update`` are the lease's. ``drafts(step_ids)`` lists the finished results a
    form concerns, for the page to show beside its fields. ``can_ask`` says whether a person can
    answer this run at all: a workflow's run, and a page that cannot show a form, have nobody.
    """

    def __init__(self, *, read, update, user_id, conversation_id, run_id, can_ask, drafts, bridge=None, clock=time.time):
        self.read, self.update, self.drafts, self.clock = read, update, drafts, clock
        self.user_id, self.conversation_id, self.run_id = user_id, conversation_id, run_id
        self.can_ask = can_ask is True
        self._bridge = bridge
        self._unavailable = {}

    def _scope(self):
        return self._bridge({}) if callable(self._bridge) else nullcontext()

    def _log_facts(self, **facts):
        return {
            **workflow_log_context(run_id=self.run_id, conversation_id=self.conversation_id),
            'stage': 'field_request', **facts,
        }

    def entries(self):
        return field_request_entries(self.read())

    def _save(self, entry):
        others = [item for item in self.entries() if item['request_id'] != entry['request_id']]
        self.update({'step_field_requests': [*others, entry]})

    def _record(self, context, code, outcome, count):
        ledger = getattr(context, 'turn_ledger', None)
        if ledger is not None:
            ledger.append(
                'step', 'server', 'observation', run_id=self.run_id, code=code, outcome=outcome, count=count,
            )

    # --- outcomes ---------------------------------------------------------------------

    def settle(self, context):
        """Give every form raised before this execution its one outcome, if it has one now."""
        for entry in self.entries():
            if entry.get('outcome') != OUTCOME_PENDING:
                continue
            with self._scope():
                request = read_field_form(self.user_id, entry['request_id'])
            settled = self._outcome(entry, request)
            if settled is None:
                continue
            outcome, values = settled
            self._save({**entry, 'outcome': outcome, 'values': values, 'settled_at': self.clock()})
            self._record(context, LEDGER_SETTLED, outcome, len(values))
            log_event('[ORCHESTRATION_RUNS] A form raised before a step was settled.', extra=self._log_facts(
                outcome=outcome, point_count=len(entry['points']), answered_count=len(values),
            ))

    def _outcome(self, entry, request):
        """``(outcome, values)``, or None while the form can still be answered."""
        response = (request or {}).get('response')
        status = (request or {}).get('status')
        own = entry['run_id'] == self.run_id
        # An answer saved before the form expired is the person's, whoever continues the run.
        # One that is only saved, with time left, waits for the person's own continuation.
        if isinstance(response, dict) and status != 'cancelled' and (
            status != 'answered' or not own or self.clock() >= entry['expires_at']
        ):
            if response.get('action') != 'accept':
                return OUTCOME_CONTINUED_WITHOUT, {}
            values, problem = form_values(entry['points'], response.get('content'))
            return (OUTCOME_ANSWERED, values) if problem is None else (OUTCOME_CONTINUED_WITHOUT, {})
        if self.clock() >= entry['expires_at'] or (own and request is None and entry.get('raised')):
            return OUTCOME_EXPIRED, {}
        return None

    def owns(self, request_id, step_id):
        """Whether the server wrote this question before this step of this run."""
        return any(
            (entry['request_id'], entry['run_id'], entry['step_id']) == (request_id, self.run_id, step_id)
            for entry in self.entries()
        )

    def waiting(self, request_id):
        """Whether this form still waits for the person."""
        return any(
            entry['request_id'] == request_id and entry.get('outcome') == OUTCOME_PENDING for entry in self.entries()
        )

    def held_by_another(self, step):
        """Whether a step asks for something the run's open form already asks, for another step to raise."""
        points = {point['key'] for point in asked_points(step)}
        return bool(points) and any(
            entry.get('outcome') == OUTCOME_PENDING and entry['run_id'] == self.run_id
            and entry['step_id'] != step['step_id'] and points & {point['key'] for point in entry['points']}
            for entry in self.entries()
        )

    def resolve(self, step):
        """What each point of a step came to: a value, a closed reason, or nothing yet."""
        resolved, entries = {}, self.entries()
        for point in asked_points(step):
            for entry in entries:
                if entry.get('outcome') == OUTCOME_PENDING:
                    continue
                if point['key'] in (entry.get('values') or {}):
                    resolved[point['key']] = {'value': deepcopy(entry['values'][point['key']])}
                elif any(asked['key'] == point['key'] for asked in entry['points']):
                    resolved[point['key']] = {'reason': _REASONS[entry['outcome']]}
                elif any((asked['function'], asked['field']) == (point['function'], point['field'])
                         for asked in entry['points'] if asked['key'] not in (entry.get('values') or {})):
                    # A later plan of the turn asks again for what the person did not give.
                    resolved.setdefault(point['key'], {'reason': _REASONS[entry['outcome']]})
            if point['key'] in self._unavailable:
                resolved[point['key']] = {'reason': self._unavailable[point['key']]}
        return resolved

    # --- raising ----------------------------------------------------------------------

    def _refuse(self, context, points, reason):
        for point in points:
            self._unavailable[point['key']] = reason
        self._record(context, LEDGER_NOT_ASKED, reason, len(points))
        log_event('[ORCHESTRATION_RUNS] A form was not raised before a step.', extra=self._log_facts(
            reason=reason, point_count=len(points),
        ))

    def _raised_before(self, context):
        """The forms this turn has raised, from the run and from the turn's ledger."""
        kept = sum(1 for entry in self.entries() if entry['run_id'] != self.run_id or entry.get('raised'))
        ledger = getattr(context, 'turn_ledger', None)
        recorded = sum(1 for entry in ledger.entries(kind='observation') if entry.get('code') == LEDGER_ASKED) if ledger else 0
        return max(kept, recorded)

    def _open_points(self, steps, statuses):
        """Every unasked point of the steps that can still run, whole items only, up to the form's limit."""
        points, resolved = [], {}
        for step in steps:
            if step.get('enabled', True) is False or any(
                statuses.get(dependency) in ('failed', 'skipped', 'cancelled') for dependency in step.get('depends_on') or ()
            ):
                continue
            resolved.update(self.resolve(step))
            points.extend(point for point in asked_points(step) if point['key'] not in resolved)
        kept, left = [], []
        for item in dict.fromkeys((point['step_id'], point['function'], point['item']) for point in points):
            group = [point for point in points if (point['step_id'], point['function'], point['item']) == item]
            (kept if len(kept) + len(group) <= MAX_FORM_FIELDS else left).extend(group)
        return kept, left

    def ask(self, step, context, *, descriptor, modes):
        """Raise the run's form at its first asking step. Returns the question to wait on, or None.

        None means every open point of the step now has a closed reason, which ``resolve`` gives.
        """
        steps = getattr(context, 'plan_steps', None) or [step]
        points, left = self._open_points(steps, getattr(context, 'step_statuses', None) or {})
        mine = [point for point in asked_points(step) if point['key'] not in self.resolve(step)]
        if not self.can_ask:
            self._refuse(context, mine, NO_ONE_TO_ASK)
            return None
        pending = next((
            entry for entry in self.entries()
            if entry['run_id'] == self.run_id and entry['step_id'] == step['step_id']
            and entry.get('outcome') == OUTCOME_PENDING
        ), None)
        if pending is None:
            # A form another attempt raised and nobody answered is replaced by this attempt's.
            replaced = [
                entry for entry in self.entries()
                if entry['run_id'] != self.run_id and entry.get('outcome') == OUTCOME_PENDING
            ]
            raised = self._raised_before(context)
            if raised >= FORMS_PER_TURN or raised > len(replaced):
                # What a plan states could have been asked with the turn's first form.
                self._refuse(context, mine, LIMIT_REACHED)
                return None
            if left:
                self._refuse(context, left, LIMIT_REACHED)
            if not any(point['key'] == own['key'] for point in points for own in mine):
                return None
            titles = {item['step_id']: item.get('title') for item in steps}
            question, named = form_question(
                points, modes=modes, step_titles=titles, time_zone=getattr(context, 'time_zone', None),
            )
            asking = {point['step_id'] for point in points}
            producers = list(dict.fromkeys(
                dependency for item in steps if item['step_id'] in asking for dependency in item.get('depends_on') or ()
            ))
            pending = {
                'request_id': None, 'run_id': self.run_id, 'step_id': step['step_id'], 'outcome': OUTCOME_PENDING,
                'points': named, 'about': self.drafts(producers), 'asked_at': self.clock(), 'values': {},
            }
            return self._raise(pending, question, descriptor, context, replaced)
        titles = {item['step_id']: item.get('title') for item in steps}
        question, _named = form_question(
            pending['points'], modes=modes, step_titles=titles, time_zone=getattr(context, 'time_zone', None),
        )
        return self._raise(pending, question, descriptor, context, [])

    def _raise(self, entry, question, descriptor, context, replaced):
        """Save the entry, then the question, then that it was raised.

        A worker lost between them leaves an entry that the next execution raises again under
        the same id, never a form on the page that the run does not know.
        """
        try:
            with self._scope():
                for old in replaced:
                    close_field_form(self.user_id, old['request_id'])
                request, created = request_step_fields(
                    question, entry, descriptor, about=public_completed_results(entry['about']),
                    user_id=self.user_id, conversation_id=self.conversation_id,
                    before_save=lambda request_id, expires_at: self._admit(entry, request_id, expires_at, replaced),
                )
                self._save({**entry, 'raised': True})
                projected = safe_request(request)
        except _STORE_ERRORS as error:
            log_event(
                '[ORCHESTRATION_RUNS] A form could not be raised before a step.', level=logging.WARNING,
                extra=self._log_facts(error_type=type(error).__name__, validation_rule=getattr(error, 'rule', None)),
            )
            if entry.get('request_id') is not None:
                self.update({'step_field_requests': [
                    item for item in self.entries() if item['request_id'] != entry['request_id']
                ]})
            self._refuse(context, entry['points'], FORM_UNAVAILABLE)
            return None
        if created:
            self._record(context, LEDGER_ASKED, 'raised', len(entry['points']))
        log_event('[ORCHESTRATION_RUNS] A form was raised before a step.', extra=self._log_facts(
            point_count=len(entry['points']), draft_count=len(entry['about']),
        ))
        return projected

    def _admit(self, entry, request_id, expires_at, replaced):
        entry.update(request_id=request_id, expires_at=entry.get('expires_at') or expires_at)
        gone = {old['request_id'] for old in replaced} | {request_id}
        self.update({'step_field_requests': [
            *(item for item in self.entries() if item['request_id'] not in gone), dict(entry),
        ]})
