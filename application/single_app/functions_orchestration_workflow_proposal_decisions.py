# functions_orchestration_workflow_proposal_decisions.py
"""What a workflow proposal's stored decision means, shared by the proposal step and its card.

Version: 1.0.179
Implemented in: 1.0.179

The proposal step (``functions_orchestration_workflows``) marks an open proposal ``replaced``
when a later turn's proposal takes its place, and the proposal decisions module
(``functions_orchestration_workflow_proposals``) reads every decision for the card. Both use
the rules here, which build only on the run store and the personal workflow store, so the step
never imports the decisions module (which imports the step's module).
"""

import logging
from datetime import datetime, timezone

from azure.cosmos import exceptions

import functions_personal_workflows
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_runs import ProposalDecisionBusy, update_workflow_proposal_decision
from functions_workflow_drafts import orchestration_workflow_id


_LOG_PREFIX = '[ORCHESTRATION_WORKFLOW_PROPOSALS]'

# A claim older than this no longer blocks another accept: its request stopped before finishing.
PROPOSAL_CLAIM_SECONDS = 120

DECISION_CREATING = 'creating'
DECISION_CREATED = 'created'
DECISION_DENIED = 'denied'
# A later turn's proposal replaced this one before it was decided (from 1.0.179).
DECISION_REPLACED = 'replaced'
# The user applied a proposal that revises a workflow this conversation created (from 1.0.326). A claim
# for it is DECISION_CREATING with ``revision`` set, like a create's claim.
DECISION_APPLIED = 'applied'

# The card states a follow-up must say it relates to: an open proposal it may replace, or a
# workflow the user already accepted or changed (from 1.0.179; ``applied`` from 1.0.326). The
# card's own state names.
RELATION_REQUIRED_STATES = ('pending', 'created_enabled', 'created_paused', 'applied')
REPLACEABLE_STATES = ('pending',)


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def _parse_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def read_proposal_workflow(user_id, proposal_id):
    """The workflow this proposal created, if it still exists; a storage failure raises."""
    workflow_id = orchestration_workflow_id(user_id, proposal_id)
    try:
        record = functions_personal_workflows.cosmos_personal_workflows_container.read_item(
            item=workflow_id, partition_key=user_id,
        )
    except exceptions.CosmosResourceNotFoundError:
        return None
    origin = record.get('origin') if isinstance(record, dict) and isinstance(record.get('origin'), dict) else {}
    if (
        not isinstance(record, dict) or record.get('id') != workflow_id or record.get('user_id') != user_id
        or origin.get('proposal_id') != proposal_id or record.get('deleting') or record.get('status') == 'deleting'
        # A one-time hand-off workflow is never a proposal's workflow.
        or origin.get('one_time') is True
    ):
        return None
    return record


def effective_proposal_decision(decision, now):
    """The decision that holds now: a claim that went stale gives way to the one it replaced."""
    if not isinstance(decision, dict):
        return None
    state = decision.get('state')
    if state == DECISION_CREATING:
        claimed_at = _parse_time(decision.get('claimed_at'))
        if claimed_at is not None and abs((now - claimed_at).total_seconds()) < PROPOSAL_CLAIM_SECONDS:
            return decision
        previous = decision.get('previous')
        return previous if isinstance(previous, dict) and previous.get('state') == DECISION_CREATED else None
    return decision if state in (DECISION_CREATED, DECISION_DENIED, DECISION_REPLACED, DECISION_APPLIED) else None


def workflow_revision_holder(workflow):
    """The proposal whose blueprint the workflow's definition is now (from 1.0.326).

    A workflow chat created is its proposal's blueprint until a revision of it is applied; then
    it is that revision's. Only the chat revise path writes ``origin.revision_proposal_id``.
    """
    origin = workflow.get('origin') if isinstance(workflow, dict) and isinstance(workflow.get('origin'), dict) else {}
    holder = origin.get('revision_proposal_id') or origin.get('proposal_id')
    return holder if isinstance(holder, str) and holder else None


def workflow_revisable_from_chat(workflow):
    """Whether chat may still change this workflow: nobody edited it in the editor since chat made it.

    ``origin.edited`` is the store's own typed mark of the owner's first material change in the
    editor (``apply_workflow_origin``); a workflow being deleted, or a one-time hand-off, is never
    changed from chat.
    """
    if not isinstance(workflow, dict) or workflow.get('deleting') or workflow.get('status') == 'deleting':
        return False
    origin = workflow.get('origin') if isinstance(workflow.get('origin'), dict) else {}
    return origin.get('edited') is not True and origin.get('one_time') is not True


def _log(message, level=logging.INFO, *, run_id=None, conversation_id=None, **fields):
    log_event(
        f'{_LOG_PREFIX} {message}',
        extra={
            'stage': 'workflow_proposal_decision',
            **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
            **fields,
        },
        level=level,
    )


class _Decided(Exception):
    pass


def replace_conversation_proposal(reference, *, replaced_by, user_id, conversation_id, now=None):
    """Mark an open proposal as replaced by a newer one. Returns whether it was marked.

    ``reference`` is the server-side ``{'run_id', 'proposal_id'}`` the planner's handle named.
    Nothing is written when the proposal was accepted, denied or replaced meanwhile, or when its
    workflow exists: the user's own decision always stands, and both cards then stay as they are.
    """
    now = now or _now()
    run_id = (reference or {}).get('run_id')
    proposal_id = (reference or {}).get('proposal_id')
    if not run_id or not proposal_id or read_proposal_workflow(user_id, proposal_id) is not None:
        return False

    def replace(previous):
        if effective_proposal_decision(previous, now) is not None:
            raise _Decided()
        return {'state': DECISION_REPLACED, 'replaced_by': replaced_by, 'replaced_at': now.isoformat()}

    try:
        update_workflow_proposal_decision(run_id, user_id, conversation_id, proposal_id, replace)
    except _Decided:
        return False
    except (ProposalDecisionBusy, LookupError):
        _log(
            'An earlier workflow proposal could not be marked replaced.', logging.WARNING,
            run_id=run_id, conversation_id=conversation_id, proposal_id=proposal_id,
        )
        return False
    _log(
        'An earlier workflow proposal was replaced.', run_id=run_id, conversation_id=conversation_id,
        proposal_id=proposal_id, replaced_by=replaced_by,
    )
    return True


__all__ = [
    'DECISION_APPLIED',
    'DECISION_CREATED',
    'DECISION_CREATING',
    'DECISION_DENIED',
    'DECISION_REPLACED',
    'PROPOSAL_CLAIM_SECONDS',
    'RELATION_REQUIRED_STATES',
    'REPLACEABLE_STATES',
    'effective_proposal_decision',
    'read_proposal_workflow',
    'replace_conversation_proposal',
    'workflow_revisable_from_chat',
    'workflow_revision_holder',
]
