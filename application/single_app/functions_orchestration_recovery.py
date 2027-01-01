# functions_orchestration_recovery.py
"""Execution leases and explicitly requested, checkpoint-only retry attempts.

Version: 1.0.269
Retry publication is one transactional parent CAS + child create. It never
replans, invokes an adapter, or changes plan-revision lineage.
Terminal publication preserves an administrator's reply retraction; its probe
never replaces the original publication failure with a missing-reply read.
A retry that runs a failed producer again also runs the steps that completed without it.
A retry renders its own files: it never reuses a render step or inherits the parent's
file admissions, because preparing the retry supersedes the parent's files.
A retry runs again a step that finished without the chart or diagram the plan asked of it,
and asks for confirmation when that step can have external effects (0.261.293).
A wait left unfinished by an attempt that failed or was stopped no longer blocks a retry;
the retry runs the waiting step again (0.261.303).
An action step that gathers and stopped for Microsoft 365 sign-in, approval or policy is retried
without that confirmation: a gather step only reads Microsoft 365 data (0.261.304). One that was
asked to perform an operation may have sent or changed something before it stopped, so its retry
asks first, and so does one with neither intent saved (1.0.269).
A retry that could only resend requests a service declined is not offered.
A run from the removed legacy contract is never retried, resumed or continued; only
conversation deletion still reads it, to remove its saved data.
Conversation cleanup reports safe failure stages and hashed correlations without
logging provider text or changing the fail-closed deletion policy (0.261.306).
Lost-acknowledgement probes tolerate lossless Cosmos numeric round trips (0.261.380).
A next attempt the server starts itself is prepared approved, by the server, under the approval
a person gave an earlier attempt, and never waits for approval (1.0.50).
"""

import json
import logging
import re
import threading
import time
import uuid
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta

from azure.core import MatchConditions
from azure.core.exceptions import HttpResponseError, ResourceNotFoundError, ServiceRequestError, ServiceResponseError
from azure.cosmos import exceptions

from action_credential_deadline import execution_deadline
from cosmos_document_utils import normalize_cosmos_document
from content_screening.contracts import ScreeningError
import functions_orchestration_runs as run_store
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_confirmation import CONFIRMATION_SECONDS, read_now
from functions_orchestration_approval import (
    automatic_continuation_approval, inherited_approval, retry_approval,
)
from functions_orchestration_checkpoints import (
    CHECKPOINT_VERSION, DEPENDENCY_STATE_FIELDS, LIFECYCLE_ID, OPTIONAL_STATE_FIELDS, STATE_FIELDS,
    BINDING_CONTRACT, HOLDING_FAILURE_CODES, CheckpointError, CheckpointStore, bound_action_catalog,
    check_run_binding, context_binding, context_binding_parts, context_state,
    effective_plan, fingerprint, orchestration_answer_message_id, publication_documents_match,
    record_binding_contract, restore_context, run_holdings, step_input_fingerprint,
)
from functions_orchestration_completed_results import public_completed_results
from functions_orchestration_plan_revisions import PlanRevisionError, read_revision_run
from functions_orchestration_progress import (
    ANSWER_STATES_GAP_CODE, answer_held, CLOSED_NOT_FOLLOWED, CLOSED_START_REFUSED,
    GATHER_AGAIN_DELIVERED, GATHER_AGAIN_HOLD_ENDED, held_result, OUTCOME_ANSWER_GIVEN,
    stopped_without_effects,
)
from functions_orchestration_plan_successor import (
    PLAN_REVISION_ACCEPTED, PLAN_REVISION_NOT_ACCEPTED, WRITTEN_BY_PLANNER, check_successor_plan,
    wider_scope,
)
from functions_orchestration_usage import inherited_answer_context_fills
from functions_orchestration_output_store import OutputError, build_output_cleanup_intent
from functions_orchestration_registry import (
    CAPABILITY_ACTION_INVOKE,
    admitted_export_pairs,
    answer_without_when_unavailable_capability_ids,
    external_effect_capability_ids,
    get_capability,
)
from functions_orchestration_capability_allowlist import ANSWER_ONLY_CAPABILITIES
from functions_orchestration_schema import (
    LEGACY_PLAN_CODE, LEGACY_PLAN_MESSAGE, PlanValidationError, build_failure,
    COMPLETED_WORK_ANSWER_ID, available_information_plan, build_step_result, completed_work_answer_plan,
    completed_workflow_run, failure_is_transient, failure_repeats_on_retry, generated_plan_admission_stamp,
    is_legacy_plan,
    safe_failure, step_input_specs, summarize_plan, unavailable_gather_answer_plan,
)
from functions_orchestration_result_contracts import (
    ProducerIdentity, ResultContractError, ResultRef, TaskResult, uses_available_information,
)
from functions_orchestration_result_runtime import (
    encode_step_result, raise_source_service_failure, require_result_service, reuse_alias, validate_task_diagnostics,
)
from functions_orchestration_results import OrchestrationResults, ResultUnavailableError
from functions_orchestration_leases import LEASE_SECONDS, _now, lease_fields
from functions_workflow_result_store import (
    AnalysisWorkUnitConflictError, WorkflowResultIntegrityError, WorkflowResultStorageUnavailableError,
)


HEARTBEAT_SECONDS = 10
# Capabilities whose steps may act outside the plan, so a retry after one is uncertain asks the
# user to confirm. The registry owns the list.
EFFECT_CAPABILITIES = external_effect_capability_ids()
_TERMINAL = {'completed', 'failed', 'cancelled'}
_RETRY_FIELDS = {
    'conversation_id', 'submission_id', 'expected_version', 'confirm_external_effects',
    'use_available_information',
}
_CONTINUATION_FIELDS = {'conversation_id', 'submission_id', 'expected_version'}
_STORAGE_READ_ERRORS = (
    WorkflowResultStorageUnavailableError, HttpResponseError, exceptions.CosmosHttpResponseError,
    ServiceRequestError, ServiceResponseError, ConnectionError, TimeoutError,
)


def _retained_statuses(record):
    return {'completed', 'partial'}


def _partial_dependency_recovery(record):
    """Complete-only consumers must recover their partial producer, not replay it unchanged."""
    saved_steps = {step['step_id']: step for step in _execution_steps(record)}
    rerun, blocked = set(), set()
    for saved in saved_steps.values():
        if saved.get('capability_id') != 'document_search' or saved.get('status') != 'partial':
            continue
        task = TaskResult.from_dict(saved['task_result']) if saved.get('task_result') is not None else None
        if task is None:
            raise CheckpointError('checkpoint_invalid')
        if any(
            reference.completeness.status == 'partial'
            and 'retained_adapter_output' in reference.completeness.checks
            for reference in task.outputs
        ):
            blocked.add(saved['step_id'])
    for step in record['plan'].get('steps') or []:
        if not step.get('enabled', True):
            continue
        for spec in step_input_specs(step):
            producer_id = spec.binding.step_id
            saved = saved_steps.get(producer_id) or {}
            if spec.allow_partial or saved.get('status') != 'partial':
                continue
            task = TaskResult.from_dict(saved['task_result']) if saved.get('task_result') is not None else None
            if task is None:
                raise CheckpointError('checkpoint_invalid')
            completeness = task.output(spec.binding.output_name).completeness
            if completeness.status != 'partial':
                continue
            if (
                task.producer.capability_id == 'document_search'
                and 'retained_adapter_output' in completeness.checks
            ) or (
                task.producer.capability_id == 'document_analyze'
                and 'analysis_response_schema:passed' in completeness.checks
                and completeness.coverage.expected == completeness.coverage.completed
            ):
                blocked.add(producer_id)
            else:
                rerun.add(producer_id)
    return rerun, blocked


def read_only_action_step_ids(steps):
    """The steps of an attempt that ran an action whose functions only read.

    Recorded by the executor from the action's own stored type (from 0.261.553), never from
    the plan. A step that did not start has no record of it and is not in the set.
    """
    return frozenset(
        step.get('step_id') for step in steps or ()
        if isinstance(step, dict) and step.get('action_read_only') is True
        and step.get('capability_id') == CAPABILITY_ACTION_INVOKE
    )


def _effects_uncertain(step):
    return (
        step.get('capability_id') in EFFECT_CAPABILITIES and bool(step.get('effects_uncertain'))
        and step.get('action_read_only') is not True
        and not stopped_without_effects(step)
    )


def _redraw_step_ids(record):
    """Steps that finished without the chart or diagram the plan asked of them.

    Finalization records them; see ``functions_orchestration_deliverables.visual_delivery``.
    """
    values = record.get('redraw_step_ids')
    return {value for value in values if isinstance(value, str)} if isinstance(values, list) else set()


def _retained_producer_steps(record):
    """Steps whose saved results a conversation deletion must remove.

    A legacy run saved results only for its Analyze and tabular steps; it is read here
    solely so deleting its conversation also deletes that data.
    """
    legacy = is_legacy_plan(record.get('plan'))
    return [
        step for step in (record.get('plan') or {}).get('steps') or []
        if not legacy or step.get('capability_id') in {'document_analyze', 'tabular_analyze'}
    ]


def _reuse_invalidated_by_rerun(record, retained, *, new_attempt=True, partial_producers=None):
    """Retained dependency steps that a resume must run again.

    In a new attempt a render step always runs again. Its file belongs to the attempt
    that rendered it, and preparing a retry supersedes that attempt's files, so a reused
    render could only point at a file that is no longer available. A restart of the same
    attempt keeps its files, so it still reuses completed renders.

    A step can also complete without an optional input whose producer failed. When a
    resume runs that producer again, the saved result was computed without an input the
    attempt may now have, so the step and every step computed from it run again. Reusing
    it would otherwise fail the attempt with ``recovery_changed`` as soon as the producer
    succeeded, and the retry could never deliver what the first attempt missed.

    In a new attempt a ``workflow_results`` step also always runs again, and so does every
    step computed from it. The attempt reads the stored result as it is now, under the
    access checks of now, instead of reusing text an earlier attempt read. The same goes for a
    ``case_conversation_search`` or ``own_conversation_search`` step: what may be read can have changed.

    In a new attempt a step that finished without the chart or diagram the plan asked of it
    runs again too, with every step computed from it, so the attempt can make what the earlier
    one did not.

    Callers refuse a run from the removed legacy contract before asking.
    """
    retained = set(retained)
    steps = [step for step in record['plan'].get('steps') or [] if step.get('enabled', True)]
    renders = {
        step['step_id'] for step in steps
        if new_attempt and step['step_id'] in retained and step.get('role') == 'render'
    }
    # A disabled read counts as well, so nothing computed from its earlier text is reused.
    reads = {
        step['step_id'] for step in record['plan'].get('steps') or []
        if new_attempt and step['step_id'] in retained and step.get('capability_id') in ANSWER_ONLY_CAPABILITIES
    }
    redraws = {step_id for step_id in _redraw_step_ids(record) if new_attempt and step_id in retained}
    rerun = {step['step_id'] for step in steps} - retained
    if not rerun and not reads and not redraws:
        # Run listings project recovery for every run; one with nothing to run again,
        # such as any completed run, needs no input parsing.
        return renders
    consumed = {
        step['step_id']: {spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None}
        for step in steps if step['step_id'] in retained
    }
    if not new_attempt:
        partial_producers = set()
    elif partial_producers is None:
        partial_producers, _ = _partial_dependency_recovery(record)
    invalidated = renders | reads | redraws | partial_producers
    while True:
        added = {
            step_id for step_id, producers in consumed.items()
            if step_id not in invalidated and producers & (rerun | invalidated)
        }
        if not added:
            return invalidated
        invalidated |= added


def _retry_repeats_refusal(record, steps, retry):
    """Whether a retry could only resend requests that were declined.

    A checkpoint retry resends the exact planned requests. When every step it would run
    again either failed because a service declined its request, such as an image prompt
    refused under a content policy, or runs again only because of what it depends on, the
    retry would reproduce the same outcome at the cost of running those steps again.
    Asking again plans a new request instead. Any other failed or unfinished step, such as
    a render that failed on a timeout, keeps the retry available.
    """
    saved = {step.get('step_id'): step for step in steps}
    refused = False
    for step_id in retry:
        step = saved.get(step_id) or {}
        failure = step.get('failure') if isinstance(step.get('failure'), dict) else {}
        if step.get('status') == 'failed' and failure_repeats_on_retry(failure):
            refused = True
        elif step.get('status') not in _retained_statuses(record) and failure.get('code') != 'dependency_unavailable':
            # Completed steps run again only because a producer they consumed runs again,
            # and dependency-blocked steps only because theirs failed; anything else is new work.
            return False
    return refused


class RecoveryError(RuntimeError):
    def __init__(
        self, message=None, *, code='recovery_unavailable', status_code=409, recovery=None,
        current_run_id=None, rule=None, stage=None, producer_capability_id=None,
    ):
        self.code = code
        self.status_code = status_code
        self.message = message or 'Saved progress is unavailable. Review the request and create a new plan.'
        self.recovery = recovery
        self.current_run_id = current_run_id
        self.validation_rule = rule
        self.stage = stage
        self.producer_capability_id = producer_capability_id
        super().__init__(self.message)


def _valid_id(value):
    return isinstance(value, str) and 0 < len(value) <= 200 and value == value.strip() and not any(
        ord(char) < 32 or 0xD800 <= ord(char) <= 0xDFFF or char in '/\\?#' for char in value
    )


def _live(record):
    lease = record.get('execution_lease') or {}
    if not lease.get('token'):
        return False
    try:
        return datetime.fromisoformat(lease['expires_at']) > _now()
    except (KeyError, ValueError, TypeError):
        return True


def _owned(run_id, user_id, conversation_id, authorize):
    try:
        if not callable(authorize) or authorize() is False:
            raise RecoveryError(code='not_found', status_code=404)
        record = read_revision_run(run_id, user_id, conversation_id)
        if record.get('checkpoints_deleted'):
            raise RecoveryError(code='not_found', status_code=404)
        return record
    except PlanRevisionError as exc:
        if exc.code == LEGACY_PLAN_CODE:
            raise RecoveryError(LEGACY_PLAN_MESSAGE, code=LEGACY_PLAN_CODE, status_code=409) from exc
        raise RecoveryError('Run not found.', code='not_found', status_code=404) from exc


def _publication_facts(results, message_id, *, attempt, operation, acknowledged):
    """How one answer publication ended (from 1.0.9, item 29): codes, counts, yes or no.

    ``results`` is the store's reply to the batch that saved the guard and the message, or
    None when the message was found saved after the reply was lost. Nothing of the message
    is kept here.
    """
    reply = results[1] if isinstance(results, list) and len(results) > 1 and isinstance(results[1], dict) else {}
    body = reply.get('resourceBody')
    status = reply.get('statusCode')
    return {
        'attempt': attempt, 'operation': operation, 'acknowledged': acknowledged,
        'returned_record': isinstance(body, dict) and body.get('id') == message_id,
        'status_code': (
            int(status) if type(status) is int or (type(status) is str and status.isdecimal()) else None
        ),
    }


def _replace(record, updates):
    replacement = run_store._strip_cosmos_metadata(deepcopy(record))
    replacement.update(deepcopy(updates))
    replacement['updated_at'] = _now().isoformat()
    saved = run_store.cosmos_orchestration_runs_container.replace_item(
        item=record['id'], body=replacement, etag=record['_etag'],
        match_condition=MatchConditions.IfNotModified,
    )
    if not isinstance(saved, dict):
        raise CheckpointError('checkpoint_invalid')
    return normalize_cosmos_document(saved)


def checkpoint_store(record, authorize, *, token=None, claim_id=None, authorize_write=None):
    return CheckpointStore(
        run_store.cosmos_orchestration_run_steps_container,
        run_id=record['id'], user_id=record['user_id'], conversation_id=record['conversation_id'],
        turn_id=record.get('turn_id') or record['plan'].get('turn_id'), authorize=authorize,
        token=token, claim_id=claim_id, prior_run_id=record.get('retry_of_run_id'),
        authorize_write=authorize_write,
    )


def _carry_follow_through(document, previous):
    """Keep the follow-ups and memory entries a published reply already shows.

    They hold what the person has decided since (saved, dismissed, undone), so the saved ones
    replace those of the reply being published again. The guarded batch replaces the reply only
    as it was read here, so a decision made meanwhile is never overwritten.
    """
    saved = (previous.get('metadata') or {}).get('follow_through')
    if isinstance(saved, dict) and document.get('role') == 'assistant':
        document['metadata'] = {**(document.get('metadata') or {}), 'follow_through': deepcopy(saved)}


def _publication_id(run_id):
    return f'orchestration_guard_{fingerprint(run_id)[:40]}'


def fence_publication(record, container):
    if container is None:
        return
    item_id = _publication_id(record['id'])
    for _ in range(8):
        try:
            existing = container.read_item(item=item_id, partition_key=record['conversation_id'])
        except exceptions.CosmosResourceNotFoundError:
            tombstone = {
                'id': item_id, 'conversation_id': record['conversation_id'], 'user_id': record['user_id'],
                'role': 'assistant_artifact', 'content': '', 'run_id': record['id'], 'token': None,
                'metadata': {'is_generated_chat_artifact': True, 'orchestration_publication_guard': True},
            }
            try:
                container.create_item(body=tombstone)
                return
            except exceptions.CosmosResourceExistsError:
                continue
        if existing.get('run_id') != record['id'] or existing.get('user_id') != record['user_id']:
            raise CheckpointError('ownership_lost')
        replacement = run_store._strip_cosmos_metadata(existing)
        replacement['token'] = None
        try:
            container.replace_item(
                item=item_id, body=replacement, etag=existing['_etag'],
                match_condition=MatchConditions.IfNotModified,
            )
            return
        except exceptions.CosmosAccessConditionFailedError:
            continue
    raise CheckpointError('ownership_lost')


def _execution_steps(record):
    """Inherited successes remain durable even before this attempt copies them."""
    references = (
        record.get('continuation_source_checkpoints')
        if record.get('available_information_continuation') is True
        else record.get('inherited_checkpoints') or {}
    )
    if not isinstance(references, dict):
        raise CheckpointError('checkpoint_invalid')
    expected = set(record.get('retry_reused_step_ids') or [])
    if expected != set(references):
        raise CheckpointError('checkpoint_invalid')
    planned = {step['step_id']: step for step in record.get('plan', {}).get('steps') or []}
    if set(references) - set(planned):
        raise CheckpointError('checkpoint_invalid')
    steps = {step['step_id']: deepcopy(step) for step in record.get('execution_steps') or []}
    for step_id, reference in references.items():
        if not isinstance(reference, dict) or not isinstance(reference.get('provenance'), dict):
            raise CheckpointError('checkpoint_invalid')
        if step_id in steps and steps[step_id].get('status') not in _retained_statuses(record):
            raise CheckpointError('checkpoint_invalid')
        steps.setdefault(step_id, {
            'step_id': step_id, 'step_index': list(planned).index(step_id),
            'capability_id': planned[step_id]['capability_id'], 'status': reference.get('status', 'completed'),
            'checkpoint_available': True, 'effects_uncertain': False, 'reused': True,
            'reused_from_run_id': reference['provenance'].get('run_id'),
            'summary': 'Reused saved result',
        })
    return [steps[step_id] for step_id in planned if step_id in steps]


def _held_parent(record):
    """The id of the attempt whose held answer ``record`` delivers, or None (from 1.0.223)."""
    held = record.get('hold_delivery') if isinstance(record, dict) else None
    held_id = held.get('held_run_id') if isinstance(held, dict) else None
    return held_id if _valid_id(held_id) else None


def _validate_held_parent(record, parent):
    """The attempt that held a turn's answer, as the parent of the attempt that delivers it.

    Not the attempt it follows, which ended after the hold without an answer: the one whose plan
    it runs, whose saved steps it inherits, and whose saved check it delivers (from 1.0.223).
    That the holder is an earlier attempt of the same line was proved when the attempt was
    prepared (``_held_lineage``); here every fact the two records hold is compared again.
    """
    if (
        _held_parent(record) != parent.get('id') or not answer_held(parent)
        or not parent.get('latest_attempt_run_id') or record.get('turn_id') != parent.get('turn_id')
        or effective_plan(record['plan']) != effective_plan(parent['plan'])
        or record.get('execution_binding') != parent.get('execution_binding')
        or record.get('attempt_root_run_id') != (parent.get('attempt_root_run_id') or parent['id'])
        or int(record.get('attempt_index') or 1) <= int(parent.get('attempt_index') or 1)
        or any(record.get(key) != parent.get(key) for key in (
            'user_message_id', 'user_message', 'resolved_message', 'request_resolution',
        ))
    ):
        raise CheckpointError(
            'recovery_changed', rule='held_answer_parent_mismatch', stage='hold_delivery_binding',
        )
    return parent['plan']


def _validate_inherited_parent(record, parent, *, available_information=False):
    if not available_information and _held_parent(record) is not None:
        return _validate_held_parent(record, parent)
    expected_plan = _available_information_continuation_plan(parent) if available_information else parent['plan']
    binding = record.get('continuation_source_binding') if available_information else record.get('execution_binding')
    if (
        record.get('retry_of_run_id') != parent['id']
        or parent.get('latest_attempt_run_id') != record['id']
        or record.get('turn_id') != parent.get('turn_id')
        or expected_plan is None or effective_plan(record['plan']) != effective_plan(expected_plan)
        or binding != parent.get('execution_binding')
        or record.get('attempt_root_run_id') != (parent.get('attempt_root_run_id') or parent['id'])
        or record.get('attempt_index') != (parent.get('attempt_index') or 1) + 1
        or any(record.get(key) != parent.get(key) for key in (
            'user_message_id', 'user_message', 'resolved_message', 'request_resolution',
        ))
    ):
        raise CheckpointError(
            'recovery_changed', rule='inherited_parent_binding_mismatch',
            stage='continuation_binding',
        )
    return expected_plan


def _receipt_checkpoint(record, step_id, authorize, result_service):
    """Reconstruct only from a guarded input checkpoint and an authenticated commit."""
    if not isinstance(result_service, OrchestrationResults):
        raise CheckpointError('result_unavailable')
    store = checkpoint_store(record, authorize)
    original = store.load(step_id, input_only=True)
    if original.get('binding') != record.get('execution_binding'):
        raise CheckpointError(
            'recovery_changed', rule='checkpoint_execution_binding_changed',
            stage='producer_receipt_binding',
        )
    try:
        producer = ProducerIdentity.from_dict(original['result_producer'])
        planned = next(step for step in record['plan']['steps'] if step['step_id'] == step_id)
        if (
            producer.attempt_index != record.get('attempt_index', 1)
            or producer.capability_id != planned['capability_id']
            or planned.get('enabled') is not True
        ):
            raise CheckpointError(
                'recovery_changed', rule='producer_identity_changed',
                stage='producer_receipt_binding', producer_capability_id=planned['capability_id'],
            )
        task = result_service.recover_task_result(
            producer=producer, input_fingerprint=original['input_fingerprint'],
        )
        if task is None:
            return None
        if task.role != planned['role']:
            raise CheckpointError('checkpoint_invalid')
    except (exceptions.CosmosResourceNotFoundError, ResourceNotFoundError) as exc:
        raise CheckpointError('result_unavailable') from exc
    except _STORAGE_READ_ERRORS as exc:
        raise CheckpointError('checkpoint_storage_unavailable') from exc
    except (
        ResultContractError, ResultUnavailableError, PermissionError, ScreeningError,
        AnalysisWorkUnitConflictError, WorkflowResultIntegrityError,
    ) as exc:
        raise_source_service_failure(exc)
        raise CheckpointError('result_unavailable') from exc
    state = deepcopy(original['state'])
    if type(state.get('task_results')) is not dict or type(state.get('pending_results')) is not dict:
        raise CheckpointError('checkpoint_invalid')
    if step_id in state['task_results']:
        raise CheckpointError('checkpoint_invalid')
    state['task_results'][step_id] = task.to_dict()
    state['pending_results'].pop(step_id, None)
    result = build_step_result(
        status='partial' if task.status == 'partial' else 'completed', task_result=task,
        summary='Recovered the committed result without repeating the producer.',
    )
    return {
        'schema_version': CHECKPOINT_VERSION, 'binding': original['binding'],
        'input_fingerprint': original['input_fingerprint'], 'step_id': step_id,
        'result': encode_step_result(result, retained_only=True), 'state': state, 'usage': {},
        'provenance': deepcopy(original['provenance']), 'artifact_versions': {},
    }


def _checkpoint_parent(record, reference, authorize):
    # An attempt inherits from the attempt it follows, or, delivering a held answer, from the
    # attempt that held it (from 1.0.223).
    if reference.get('source_run_id') != (_held_parent(record) or record.get('retry_of_run_id')):
        raise CheckpointError('checkpoint_invalid')
    try:
        return _owned(reference['source_run_id'], record['user_id'], record['conversation_id'], authorize)
    except RecoveryError as exc:
        if exc.status_code >= 500 or exc.status_code == 429:
            raise CheckpointError('checkpoint_storage_unavailable') from exc
        raise CheckpointError('context_unavailable') from exc
    except (exceptions.CosmosResourceNotFoundError, ResourceNotFoundError) as exc:
        raise CheckpointError('context_unavailable') from exc
    except _STORAGE_READ_ERRORS as exc:
        raise CheckpointError('checkpoint_storage_unavailable') from exc


def _completed_checkpoint(record, step_id, authorize, visited=None, *, result_service=None):
    visited = set(visited or ())
    if record['id'] in visited or len(visited) >= 128:
        raise CheckpointError('checkpoint_invalid')
    visited.add(record['id'])
    steps = {step['step_id']: step for step in _execution_steps(record)}
    if steps.get(step_id, {}).get('status') not in _retained_statuses(record):
        raise CheckpointError('checkpoint_invalid')
    reference = (record.get('inherited_checkpoints') or {}).get(step_id)
    store = checkpoint_store(record, authorize)
    local = store.has_manifest(step_id)
    inherited = None
    if reference:
        parent = _checkpoint_parent(record, reference, authorize)
        _validate_inherited_parent(record, parent)
        inherited = _completed_checkpoint(parent, step_id, authorize, visited, result_service=result_service)
    if local:
        payload = store.load(step_id)
    elif inherited is not None:
        payload = inherited
    elif result_service is not None and store.has_manifest(step_id, input_only=True):
        payload = _receipt_checkpoint(record, step_id, authorize, result_service)
        if payload is None:
            raise CheckpointError('checkpoint_unavailable')
    else:
        raise CheckpointError('checkpoint_unavailable')
    if payload.get('binding') != record.get('execution_binding'):
        raise CheckpointError(
            'recovery_changed', rule='completed_checkpoint_binding_changed',
            stage='checkpoint_binding',
        )
    if not reference and payload.get('provenance') != {'run_id': record['id'], 'step_id': step_id}:
        copied = (
            (record.get('continuation_source_checkpoints') or {}).get(step_id)
            if record.get('available_information_continuation') is True else None
        )
        if not local or type(copied) is not dict:
            raise CheckpointError('checkpoint_invalid')
        parent = _checkpoint_parent(record, copied, authorize)
        _validate_inherited_parent(record, parent, available_information=True)
        original = _completed_checkpoint(parent, step_id, authorize, visited, result_service=result_service)
        if (
            copied.get('payload_digest') != fingerprint(original)
            or copied.get('provenance') != original.get('provenance')
            or payload.get('provenance') != original.get('provenance')
            or fingerprint(payload.get('result')) != fingerprint(original.get('result'))
        ):
            raise CheckpointError('checkpoint_invalid')
    if reference and (
        reference.get('payload_digest') != fingerprint(inherited if inherited is not None else payload)
        or reference.get('provenance') != payload.get('provenance')
    ):
        raise CheckpointError('checkpoint_invalid')
    if local and inherited is not None and any(
        payload.get(key) != inherited.get(key)
        for key in ('schema_version', 'binding', 'input_fingerprint', 'step_id', 'result', 'provenance', 'artifact_versions')
    ):
        raise CheckpointError(
            'recovery_changed', rule='local_inherited_checkpoint_mismatch',
            stage='checkpoint_binding',
        )
    return payload


def _available_information_continuation_plan(record):
    """The plan that follows a failed attempt when the approved plan again would not help.

    One plan, with one of three writers, and the same attempt always gives the same plan.
    The server writes it where it can from the failed attempt alone: the approved plan with
    its narrative steps reading partial results, or, where only a file could not be made,
    the approved plan with that file's content written as the reply (from 0.261.549).
    Otherwise it is the plan the planner wrote for this attempt and the server accepted,
    which is saved on the attempt (from 0.261.552). Where the only steps that did not
    complete are a web search that stayed unavailable and the answer that read it, the
    server writes the approved plan answered without that search (from 1.0.89). Whoever
    wrote it, it passes ``check_successor_plan``.
    """
    return _checked_successor(
        record, _partial_input_continuation_plan(record) or _completed_work_continuation_plan(record),
    ) or _checked_successor(
        record, _unavailable_gather_continuation_plan(record),
    ) or _planner_revised_continuation_plan(record)


def revision_basis(record):
    """A failed attempt's saved step rows and the steps a next attempt reuses.

    The same two facts ``recovery_projection`` reports, for the code that asks the planner
    to revise. Raises ``CheckpointError`` where the saved steps cannot be trusted.
    """
    steps = _execution_steps(record)
    completed = {step['step_id'] for step in steps if step.get('status') in _retained_statuses(record)}
    return steps, completed - _reuse_invalidated_by_rerun(record, completed)


def successor_reused_step_ids(record, plan):
    """The saved results a next attempt of ``plan`` would reuse, as preparing it will find."""
    candidate = {**record, 'plan': plan}
    reused = {
        step['step_id'] for step in _execution_steps(candidate)
        if step.get('status') in _retained_statuses(candidate)
    }
    # A partial result that a step of this plan reads without accepting partial input can
    # be neither reused nor made again, and preparing the attempt would be refused for it.
    _rerun, blocked = _partial_dependency_recovery(candidate)
    return reused - _reuse_invalidated_by_rerun(candidate, reused) - blocked


def _checked_successor(record, plan):
    """A server-written successor plan, or None where it does not pass the shared check."""
    if plan is None:
        return None
    try:
        _steps, kept = revision_basis(record)
        check_successor_plan(
            record['plan'], plan, kept,
            selected_document_ids=(record.get('seeds') or {}).get('document_ids') or (),
        )
    except (CheckpointError, PlanValidationError, ResultContractError, KeyError, TypeError, ValueError) as exc:
        log_event(
            '[ORCHESTRATION_RUNS] A plan the server derived to follow a failed attempt did not pass its check.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=record.get('id'), conversation_id=record.get('conversation_id')),
                'stage': 'successor_plan', 'validation_code': getattr(exc, 'code', None),
                'validation_rule': getattr(exc, 'rule', None), 'error_type': type(exc).__name__,
            },
        )
        return None
    return plan


def _planner_revised_continuation_plan(record):
    """The plan the planner wrote to follow this failed attempt, if it still stands.

    It was checked when it was written. It is checked again every time it is read, against
    the attempt as it is saved now, so a plan that was changed where it is stored, or an
    attempt whose saved steps changed, gives no plan.
    """
    revision = record.get('plan_revision')
    if (
        type(revision) is not dict or revision.get('status') != PLAN_REVISION_ACCEPTED
        or revision.get('written_by') != WRITTEN_BY_PLANNER or record.get('status') != 'failed'
        or type(revision.get('plan')) is not dict
    ):
        return None
    plan = revision['plan']
    try:
        if revision.get('plan_digest') != fingerprint(effective_plan(plan)):
            return None
        _steps, kept = revision_basis(record)
        added = {}
        check_successor_plan(
            record['plan'], plan, kept,
            selected_document_ids=(record.get('seeds') or {}).get('document_ids') or (),
            wider=added,
        )
        # What the plan adds to the approved one is exactly what was saved with it for the
        # person to approve: nothing for a plan inside the approved one.
        if wider_scope(added) != wider_scope(revision.get('wider')):
            return None
        if successor_reused_step_ids(record, plan) != kept:
            return None
    except (CheckpointError, PlanValidationError, ResultContractError, KeyError, TypeError, ValueError):
        return None
    return deepcopy(plan)


def revised_plan_needs_approval(record):
    """What the saved revision of a failed attempt's plan adds to the approved plan, or None.

    A plan that adds a capability or a source is run only when the person says so (open
    item 75, from 1.0.3). The server never starts it.
    """
    revision = record.get('plan_revision') if isinstance(record, dict) else None
    if type(revision) is not dict or revision.get('status') != PLAN_REVISION_ACCEPTED:
        return None
    return wider_scope(revision.get('wider')) or None


def accepted_plan_revision(plan, *, wider=None, gap=None):
    """What is saved on a failed attempt when the planner's revision of its plan is accepted.

    ``wider`` is what the plan adds to the approved one. A plan that adds anything is
    saved for the person's approval. ``gap`` is the round of the gap loop the plan runs, when
    it was written for the gaps a held answer stated (``functions_gap_loop.gap_round_facts``;
    from 1.0.145): the attempt that runs the plan carries it as ``gap_round``.
    """
    added = wider_scope(wider)
    return {
        'status': PLAN_REVISION_ACCEPTED, 'written_by': WRITTEN_BY_PLANNER, 'plan': deepcopy(plan),
        'plan_digest': fingerprint(effective_plan(plan)), 'at': _now().isoformat(),
        **({'wider': added} if added else {}),
        **({'gap': deepcopy(gap)} if isinstance(gap, dict) else {}),
    }


def refused_plan_revision(code, rule=None):
    """What is saved on a failed attempt when no revision of its plan was accepted.

    A revision is asked for once per attempt. This mark is why the server does not ask
    again, and why no reader counts the turn as going on.
    """
    return {
        'status': PLAN_REVISION_NOT_ACCEPTED, 'written_by': WRITTEN_BY_PLANNER,
        'code': code if isinstance(code, str) else None, 'rule': rule if isinstance(rule, str) else None,
        'at': _now().isoformat(),
    }


def _completed_work_continuation_plan(record):
    """``completed_work_answer_plan`` for a failed attempt whose completed results can be read.

    Never for an attempt that is itself such a continuation, so one cannot follow another.
    """
    if record.get('status') != 'failed' or record.get('available_information_continuation') is True:
        return None
    try:
        saved = {step['step_id']: step for step in _execution_steps(record)}
        retained = {step_id for step_id, step in saved.items() if step.get('status') in _retained_statuses(record)}
        retained -= _reuse_invalidated_by_rerun(record, retained)
        plan = completed_work_answer_plan(record['plan'], retained=retained)
        if plan is None:
            return None
        answer = next(step for step in plan['steps'] if step['step_id'] == COMPLETED_WORK_ANSWER_ID)
        for spec in step_input_specs(answer):
            producer_id = spec.binding.step_id
            if producer_id is None:
                continue
            value = saved[producer_id].get('task_result')
            if value is None:
                return None
            TaskResult.from_dict(value).output(spec.binding.output_name).completeness.require_readable(
                allow_partial=spec.allow_partial,
            )
    except (CheckpointError, PlanValidationError, ResultContractError, KeyError, StopIteration, TypeError, ValueError):
        return None
    return plan


def _unavailable_gather_continuation_plan(record):
    """``unavailable_gather_answer_plan`` for a failed attempt whose gathering stayed unavailable.

    The steps left out are the failed steps of a capability an answer may be written without
    (``answer_without_when_unavailable``), each failed on a provider condition that passes. Where
    the attempt started a saved workflow, a search the provider refused to run counts too (from
    1.0.328): the workflow does the work, and its answer says what became of the run. In any
    other plan a refused search is left to the planner, who may ask another way.
    Never for an attempt that is itself such a continuation, so one cannot follow another.
    """
    if record.get('status') != 'failed' or record.get('available_information_continuation') is True:
        return None
    try:
        saved = {step['step_id']: step for step in _execution_steps(record)}
        retained = {step_id for step_id, step in saved.items() if step.get('status') in _retained_statuses(record)}
        retained -= _reuse_invalidated_by_rerun(record, retained)
        allowed = answer_without_when_unavailable_capability_ids()
        refused = completed_workflow_run(record['plan'], retained)
        unavailable = {
            step_id for step_id, step in saved.items()
            if step.get('status') == 'failed' and step.get('capability_id') in allowed
            and (
                failure_is_transient(step.get('failure'))
                or refused and (step.get('failure') or {}).get('code') == 'provider_request_refused'
            )
        }
        return unavailable_gather_answer_plan(record['plan'], retained=retained, unavailable=unavailable)
    except (CheckpointError, PlanValidationError, ResultContractError, KeyError, TypeError, ValueError):
        return None


def _partial_input_continuation_plan(record):
    """Only change failed narrative consumers; every retained producer stays identical."""
    saved = {step['step_id']: step for step in _execution_steps(record)}
    retained = {step_id for step_id, step in saved.items() if step.get('status') in _retained_statuses(record)}
    retained -= _reuse_invalidated_by_rerun(record, retained)
    remaining = {
        step['step_id'] for step in record['plan'].get('steps') or []
        if step.get('enabled', True) and step['step_id'] not in retained
    }
    if not remaining:
        return None
    plan = available_information_plan(record['plan'], step_ids=remaining)
    changed = False
    partial_input = False
    for step in plan.get('steps') or []:
        if not step.get('enabled', True) or step['step_id'] not in remaining:
            continue
        if step['capability_id'] == 'compose':
            if not uses_available_information(step):
                return None
            changed = True
        elif step['capability_id'] != 'render_file':
            return None
        for spec in step_input_specs(step):
            producer_id = spec.binding.step_id
            if producer_id not in retained:
                continue
            value = saved[producer_id].get('task_result')
            if value is None:
                return None
            try:
                reference = TaskResult.from_dict(value).output(spec.binding.output_name)
                reference.completeness.require_readable(allow_partial=spec.allow_partial)
            except ResultContractError:
                return None
            partial_input = partial_input or reference.completeness.status == 'partial'
    if not changed or not partial_input or effective_plan(plan) == effective_plan(record['plan']):
        return None
    return plan


# Why a retry is refused now although the same retry may be accepted later: the attempt is still
# running, it waits for a result, or who holds it or its storage could not be settled yet. Every
# other refusal stays until the person does something else.
RETRY_REFUSALS_THAT_CAN_PASS = frozenset({
    'execution_live', 'result_not_ready', 'result_commit_unconfirmed', 'ownership_lost',
    'checkpoint_storage_unavailable',
})


def recovery_projection(record):
    """Pure, read-only hints; POST revalidates every fact before publication."""
    run_id = record.get('run_id') or record.get('id')
    if is_legacy_plan(record.get('plan')):
        return {
            'eligible': False, 'reason_code': LEGACY_PLAN_CODE, 'message': LEGACY_PLAN_MESSAGE,
            'expected_version': None, 'source_run_id': run_id, 'retry_step_ids': [],
            'reused_step_ids': [], 'requires_confirmation': False,
        }
    invalid = False
    try:
        steps = _execution_steps(record)
    except CheckpointError:
        steps = record.get('execution_steps') or []
        invalid = True
    reused = [
        step['step_id'] for step in steps if step.get('status') in _retained_statuses(record)
    ]
    try:
        partial_producers, blocked_partial_producers = _partial_dependency_recovery(record)
        stale = _reuse_invalidated_by_rerun(record, reused)
    except (CheckpointError, PlanValidationError, ResultContractError):
        stale, partial_producers, blocked_partial_producers, invalid = set(), set(), set(), True
    reused = [step_id for step_id in reused if step_id not in stale]
    retry = [
        step['step_id'] for step in record.get('plan', {}).get('steps') or []
        if step.get('enabled', True) and step['step_id'] not in reused
    ]
    repeats_refusal = _retry_repeats_refusal(record, steps, retry)
    read_only = read_only_action_step_ids(steps)
    uncertain = any(_effects_uncertain(step) for step in steps) or any(
        # A step run again to draw a missing chart repeats what it did the first time. A
        # step of an action that only reads repeats nothing outside the conversation.
        step.get('capability_id') in EFFECT_CAPABILITIES and step['step_id'] in retry
        and step['step_id'] in _redraw_step_ids(record) and step['step_id'] not in read_only
        for step in record.get('plan', {}).get('steps') or []
    )
    reason, message = None, None
    current = record.get('latest_attempt_run_id')
    if current and current != run_id:
        reason, message = 'recovery_changed', 'A newer execution attempt already exists.'
    elif record.get('checkpoints_deleted'):
        reason, message = 'context_unavailable', 'Executable recovery data was removed.'
    elif record.get('checkpoint_version') != CHECKPOINT_VERSION or not record.get('execution_binding'):
        reason, message = 'legacy_no_checkpoints', 'This run has no durable checkpoints and cannot resume. Create a new plan.'
    elif _live(record):
        reason, message = 'execution_live', 'This attempt is still running. Wait for it to finish or stop it.'
    elif record.get('status') not in _TERMINAL and any(step.get('status') == 'waiting' for step in steps):
        # A wait only blocks retry while its attempt can still continue. Once the attempt has
        # ended, the waiting step and the steps after it run again in the new attempt.
        reason, message = 'result_not_ready', build_failure('result_not_ready')['message']
    elif any(step.get('status') == 'running' for step in steps):
        reason, message = 'result_commit_unconfirmed', build_failure('result_commit_unconfirmed')['message']
    elif invalid:
        reason, message = 'checkpoint_invalid', build_failure('checkpoint_invalid')['message']
    elif record.get('status') == 'completed' and record.get('outcome', 'completed') == 'completed':
        reason, message = 'already_completed', 'This request is already complete.'
    elif not record.get('started_at'):
        reason, message = 'not_started', 'This attempt has not started.'
    elif record.get('recovery_blocked_code'):
        reason = record['recovery_blocked_code']
        message = build_failure(reason)['message']
    elif (record.get('failure') or {}).get('code') == 'context_unavailable':
        reason, message = 'context_unavailable', build_failure('context_unavailable')['message']
    elif (record.get('failure') or {}).get('code') in HOLDING_FAILURE_CODES.values():
        # Something the run held was changed or taken away, and a retry holds what the run held
        # (from 1.0.423). A new request takes it as it is now. Retry stays off when the change is
        # undone later: this reads the saved failure, not what is there now.
        reason = record['failure']['code']
        message = build_failure(reason)['message']
    elif any(not step.get('checkpoint_available') for step in steps if step.get('step_id') in reused):
        reason, message = 'checkpoint_unavailable', build_failure('checkpoint_unavailable')['message']
    elif repeats_refusal:
        reason, message = 'retry_would_repeat', build_failure('retry_would_repeat')['message']
    elif blocked_partial_producers and not any(
        step.get('status') == 'failed'
        and (step.get('failure') or {}).get('code') != 'input_partial_not_accepted'
        for step in steps
    ):
        search_partial = any(
            step.get('step_id') in blocked_partial_producers and step.get('capability_id') == 'document_search'
            for step in steps
        )
        reason = 'search_result_incomplete' if search_partial else 'input_partial_not_recoverable'
        message = build_failure(reason)['message']
    can_use_available = (
        reason in {'input_partial_not_recoverable', 'search_result_incomplete'}
        and _checked_successor(record, _partial_input_continuation_plan(record)) is not None
    ) or (
        # Only a file could not be made: its content can be written as the reply, whether
        # or not the same plan may also be tried again.
        reason in (None, 'retry_would_repeat')
        and _checked_successor(record, _completed_work_continuation_plan(record)) is not None
    ) or (
        # Only a web search stayed unavailable after its retries: the answer can be written
        # from the other results, and says the search was not available (from 1.0.89).
        reason is None
        and _checked_successor(record, _unavailable_gather_continuation_plan(record)) is not None
    )
    if answer_held(record):
        # A held answer is delivered by the same plan again, or replaced by the planner's
        # plan that gathers more. The server writes no other answer in its place.
        can_use_available = False
    # The planner's revision of this attempt's plan (from 0.261.552). It may be asked for
    # where the attempt's saved steps can be trusted and reused, a step failed for a cause
    # of its own, and the server has no plan of its own to follow with. Once it is saved
    # and accepted it is the plan that follows, like a server-written one.
    revisable = reason in (None, 'retry_would_repeat', 'input_partial_not_recoverable', 'search_result_incomplete')
    revised_ready = (
        revisable and not can_use_available and _planner_revised_continuation_plan(record) is not None
    )
    can_revise = (
        revisable and not can_use_available and record.get('plan_revision') is None
        and record.get('status') == 'failed' and not uncertain
        and any(
            step.get('status') == 'failed' and (step.get('failure') or {}).get('code') != 'dependency_unavailable'
            for step in steps
        )
    )
    can_use_available = can_use_available or revised_ready
    checking_steps = {
        step['step_id'] for step in steps
        if step['step_id'] in retry and step.get('capability_id') == 'compose'
        and step.get('status') == 'failed'
        and (step.get('failure') or {}).get('code') in (
            'completeness_unavailable', 'completeness_incomplete', ANSWER_STATES_GAP_CODE,
        )
        and (step.get('task_completeness') or {}).get('preparation_status') == 'prepared'
    }
    runtime_steps = {step['step_id']: step for step in steps}
    check_only = bool(checking_steps) and reason is None and not uncertain and all(
        step['step_id'] in checking_steps or (
            step.get('capability_id') == 'render_file'
            and (runtime_steps.get(step['step_id']) or {}).get('status') in ('pending', 'skipped')
        )
        for step in record['plan'].get('steps') or [] if step['step_id'] in retry
    )
    return {
        'eligible': reason is None, 'reason_code': reason, 'message': message,
        'expected_version': record.get('recovery_version'),
        'source_run_id': run_id, 'retry_step_ids': retry, 'reused_step_ids': reused,
        'requires_confirmation': uncertain,
        **({'can_pass_later': True} if reason in RETRY_REFUSALS_THAT_CAN_PASS else {}),
        **({'retry_scope': 'check'} if check_only else {}),
        **({'can_use_available_information': True} if can_use_available else {}),
        **({'revised_plan_ready': True} if revised_ready else {}),
        # A revised plan that adds to the approved one waits for the person. The names of
        # the capabilities and how many sources, never a document's own identifier.
        **({'revised_plan_needs_approval': True, 'revised_plan_adds': {
            'capabilities': list((revised_plan_needs_approval(record) or {}).get('capabilities') or ()),
            'source_count': len((revised_plan_needs_approval(record) or {}).get('sources') or ()),
        }} if revised_ready and revised_plan_needs_approval(record) else {}),
        **({'can_revise_plan': True} if can_revise else {}),
        **({'current_run_id': current} if current and current != run_id else {}),
    }


def reconcile_checkpoints(record, authorize, *, result_service=None, _defer_inherited_validation=False):
    """Read-only reconciliation of a crash after manifest commit but before progress.

    An injected initialized result service additionally reconciles the producer
    commit-before-checkpoint window. Missing receipts on interrupted work remain
    uncertain; neither previews nor a replacement producer prove completion.
    """
    updated = deepcopy(record)
    current = record
    visited = {record['id']}
    while current.get('latest_attempt_run_id'):
        target = current['latest_attempt_run_id']
        if target in visited or len(visited) >= 128:
            raise CheckpointError('checkpoint_invalid')
        visited.add(target)
        child = _owned(target, record['user_id'], record['conversation_id'], authorize)
        if child.get('retry_of_run_id') != current['id'] or child.get('turn_id') != record.get('turn_id'):
            raise CheckpointError('checkpoint_invalid')
        updated['latest_attempt_run_id'] = target
        current = child
    if record.get('checkpoint_version') != CHECKPOINT_VERSION or record.get('checkpoints_deleted'):
        return updated
    updated['execution_steps'] = _execution_steps(record)
    if not _defer_inherited_validation:
        for step_id in record.get('inherited_checkpoints') or {}:
            _completed_checkpoint(record, step_id, authorize, result_service=result_service)
    store = checkpoint_store(record, authorize)
    reconcilable = {'running', 'failed', 'waiting', 'cancelled'}
    for step in updated.get('execution_steps') or []:
        if step.get('status') not in reconcilable:
            continue
        if store.has_manifest(step['step_id']):
            payload = store.load(step['step_id'])
            if payload.get('binding') != record.get('execution_binding'):
                raise CheckpointError('checkpoint_invalid')
            step.update({
                'status': payload['result']['status'], 'checkpoint_available': True, 'effects_uncertain': False,
                'failure': None, 'error': None, 'summary': payload['result'].get('summary') or 'Saved result',
            })
        elif store.has_manifest(step['step_id'], waiting=True):
            payload = store.load(step['step_id'], waiting=True)
            if payload.get('binding') != record.get('execution_binding'):
                raise CheckpointError('checkpoint_invalid')
            step.update({
                'status': 'waiting', 'checkpoint_available': True, 'effects_uncertain': False,
                'failure': None, 'error': None, 'wait': deepcopy(payload['result'].get('wait')),
                'summary': 'Waiting for retained computation.',
            })
        elif result_service is not None and store.has_manifest(step['step_id'], input_only=True):
            payload = _receipt_checkpoint(record, step['step_id'], authorize, result_service)
            if payload is not None:
                step.update({
                    'status': payload['result']['status'], 'checkpoint_available': True, 'effects_uncertain': False,
                    'failure': None, 'error': None, 'summary': payload['result']['summary'],
                    'task_result': deepcopy(payload['result']['task_result']),
                })
    return updated


def _public_deliverable_states(value):
    """The server's check of each chart and diagram the user asked for, for the plan panel."""
    states = []
    for entry in value if isinstance(value, list) else ():
        if (
            isinstance(entry, dict) and isinstance(entry.get('id'), str)
            and entry.get('state') in ('delivered', 'not_delivered')
        ):
            states.append({
                'id': entry['id'], 'state': entry['state'],
                **({'message': entry['message']} if isinstance(entry.get('message'), str) else {}),
            })
    return states


def public_execution_fields(record):
    fields = {
        'attempt_index': record.get('attempt_index') or 1,
        'retry_of_run_id': record.get('retry_of_run_id'),
        'failure': safe_failure(record['failure']) if record.get('failure') else None,
        'failures': [safe_failure(value) for value in record.get('failures') or []],
        'recovery': recovery_projection(record),
    }
    deliverable_states = _public_deliverable_states(record.get('deliverable_states'))
    if deliverable_states:
        fields['deliverable_states'] = deliverable_states
    # The finished steps a reply with no answer lists, each opened on demand (from 1.0.255).
    completed_results = public_completed_results(record.get('completed_results'))
    if completed_results:
        fields['completed_results'] = completed_results
    if record.get('outcome') in ('completed', 'partial', 'failed', 'cancelled', 'waiting'):
        fields['outcome'] = record['outcome']
    if record.get('answer_qualified') is True:
        fields['answer_qualified'] = True
    if record.get('latest_attempt_run_id'):
        fields['latest_attempt_run_id'] = record['latest_attempt_run_id']
    if record.get('finalization_status') in ('pending', 'saved', 'failed', 'interrupted'):
        if _live(record):
            fields['finalization_status'] = 'pending'
        elif record.get('message_saved') is True and record.get('assistant_message_id'):
            fields.update({'finalization_status': 'saved', 'message_saved': True})
        elif record.get('message_saved') is False and record.get('finalization_status') == 'failed':
            fields.update({'finalization_status': 'failed', 'message_saved': False})
        else:
            fields['finalization_status'] = 'interrupted'
    if record.get('status') == 'running' and record.get('execution_lease') and not _live(record):
        failure = build_failure('execution_expired')
        fields.update({
            'status': 'failed',
            'outcome': 'partial' if fields['recovery']['reused_step_ids'] else 'failed',
            'failure': fields['failure'] or failure, 'failures': fields['failures'] + [failure],
        })
    return fields


def _externalize_agent_citations(document):
    """Store a message's tool citations apart from it; returns the artifact records to write.

    The message keeps a compact citation for each, naming its artifact. The artifacts' ids
    are derived from the citations, so the same citations published again name the same
    records, and other citations never name an earlier publication's.
    """
    citations = document.get('agent_citations')
    if not isinstance(citations, list) or not citations:
        return []
    # Resolved at the publication boundary, like the projection adapter in publish_message:
    # recovery initializes before the chat routes, and the artifact helpers load configuration.
    from functions_message_artifacts import build_agent_citation_artifact_documents, make_json_serializable

    key = fingerprint(make_json_serializable(citations))[:24]
    compact, artifacts = build_agent_citation_artifact_documents(
        conversation_id=document['conversation_id'], assistant_message_id=document['id'],
        agent_citations=citations, created_timestamp=document.get('timestamp'),
        artifact_id_prefix=f"{document['id']}_artifact_{key}",
    )
    document['agent_citations'] = compact
    return artifacts


def _names_citation_artifacts(message):
    """Whether a saved message's tool citations name records stored apart from it."""
    citations = message.get('agent_citations') if isinstance(message, dict) else None
    return isinstance(citations, list) and any(
        isinstance(citation, dict) and bool(citation.get('artifact_id')) for citation in citations
    )


def _json_size(value):
    try:
        return len(json.dumps(value, ensure_ascii=False, default=str).encode('utf-8'))
    except (TypeError, ValueError, RecursionError):
        return None


def _log_publication_failure(lease, error, document, artifacts, *, attempt):
    """A publication that did not save: the store's status and the sizes it was asked to save.

    Codes and sizes only: never the message or its sources (from 1.0.78). Run 18 lost an answer
    to a refused publication whose status was not recorded. Every value is a number or a code
    the log keeps: a failed batch names the operation it failed at and that operation's status.
    """
    failed_index = getattr(error, 'error_index', None)
    responses = getattr(error, 'operation_responses', None) or []
    failed_operation = (
        responses[failed_index] if type(failed_index) is int and 0 <= failed_index < len(responses) else None
    )
    failed_operation = failed_operation if isinstance(failed_operation, dict) else {}
    log_event(
        '[ORCHESTRATION_RUNS] The answer could not be published.',
        level=logging.ERROR, extra={
            **workflow_log_context(run_id=lease.run_id, conversation_id=lease.conversation_id),
            'exception_type': type(error).__name__,
            'failure_code': error.code if isinstance(error, CheckpointError) else 'answer_publication_failed',
            'cosmos_status_code': getattr(error, 'status_code', None),
            'cosmos_sub_status': getattr(error, 'sub_status', None),
            'batch_error_index': failed_index,
            'batch_operation_status_code': failed_operation.get('statusCode'),
            'batch_operation_sub_status': failed_operation.get('subStatusCode'),
            'message_bytes': _json_size(document),
            'agent_citation_count': len(document.get('agent_citations') or []),
            'artifact_record_count': len(artifacts),
            'artifact_bytes': sum(_json_size(artifact) or 0 for artifact in artifacts),
            'publication_attempt': attempt,
        },
    )


class ExecutionLease:
    """A worker-independent heartbeat, with fail-closed reads and conditional writes."""

    def __init__(self, record, authorize, *, message_container=None):
        self.run_id = record['id']
        self.user_id = record['user_id']
        self.conversation_id = record['conversation_id']
        self.authorize = authorize
        self.token = (record.get('execution_lease') or {}).get('token')
        self.claim_id = (record.get('execution_lease') or {}).get('claim_id')
        self.stopped = threading.Event()
        self.failed = None
        self.thread = None
        self.lock = threading.RLock()
        self.message_container = message_container
        # (monotonic time of the read, the run as it was read or as this attempt last wrote it)
        self._confirmation = None

    def publish_message(self, document):
        """Fence and message are in the same container/partition: no stale publish.

        Returns how the publication ended, as codes, counts and yes-or-no facts (from 1.0.9,
        item 29): which try saved it, whether the store acknowledged the write or it was found
        saved after a lost acknowledgement, and whether the store's reply held the message.

        The message's tool citations are stored apart from it (from 1.0.78), as the chat route
        stores them: each full citation in artifact records, and the message keeps compact
        citations that name them. The message then stays under the store's item limit whatever
        the size of its sources (run 18, NASA-16: a message of more than 2 MB was refused and
        the answer was lost). The artifacts are written before the guarded batch, which has the
        same limit, under ids derived from the citations they hold, so nothing points at them
        until the batch saves the message. A publication that fails removes the ones it wrote,
        unless the saved message names them; one that succeeds removes this message's earlier
        artifacts that the saved message no longer names. A failure is logged with the store's
        status and sub-status and the sizes of the message and its artifacts.
        """
        # Recovery can initialize before chat routes; resolve the projection
        # adapter only at the publication boundary, never during bootstrap.
        from functions_chat_content_review import reply_is_retracted

        self.read()
        if self.message_container is None:
            raise CheckpointError('message_not_saved')
        if (
            document.get('id') != orchestration_answer_message_id(self.run_id)
            or document.get('conversation_id') != self.conversation_id
            or not (document.get('role') == 'assistant' or document.get('role') == 'safety' and reply_is_retracted(document))
            or (document.get('metadata') or {}).get('orchestration', {}).get('run_id') != self.run_id
        ):
            raise CheckpointError('message_not_saved')
        item_id = _publication_id(self.run_id)
        publication = {}
        artifacts, written = [], []
        attempt = 0
        # Whether an earlier publication of this message stored citations apart.
        stored_before = False
        try:
            artifacts = _externalize_agent_citations(document)
            written = self._write_publication_artifacts(artifacts)
            for attempt in range(2):
                guard = self.message_container.read_item(item=item_id, partition_key=self.conversation_id)
                if not self._owns_publication_guard(guard):
                    raise CheckpointError('ownership_lost')
                try:
                    previous = self.message_container.read_item(item=document["id"], partition_key=self.conversation_id)
                except exceptions.CosmosResourceNotFoundError:
                    previous = None
                stored_before = stored_before or _names_citation_artifacts(previous)
                if previous is not None and reply_is_retracted(previous):
                    document.clear()
                    document.update(run_store._strip_cosmos_metadata(previous))
                elif previous is not None:
                    _carry_follow_through(document, previous)
                replacement = run_store._strip_cosmos_metadata(guard)
                replacement['published_message_id'] = document['id']
                replacement['document_digest'] = fingerprint(run_store._strip_cosmos_metadata(document))
                message_operation = (
                    ("replace", (document["id"], document), {"if_match_etag": previous["_etag"]})
                    if previous is not None else ("create", (document,))
                )
                try:
                    results = self.message_container.execute_item_batch(
                        batch_operations=[
                            ('replace', (item_id, replacement), {'if_match_etag': guard['_etag']}),
                            message_operation,
                        ], partition_key=self.conversation_id,
                    )
                    publication = _publication_facts(
                        results, document['id'], attempt=attempt + 1, operation=message_operation[0], acknowledged=True,
                    )
                    break
                except Exception:
                    if self._published_message_matches(document, replacement['document_digest']):
                        publication = _publication_facts(
                            None, document['id'], attempt=attempt + 1, operation=message_operation[0], acknowledged=False,
                        )
                        break
                    if attempt == 0:
                        # Probe only for a concurrent retraction; never replace the original failure.
                        try:
                            current = self.message_container.read_item(
                                item=document["id"], partition_key=self.conversation_id,
                            )
                        except Exception:
                            current = None
                        if current is not None and reply_is_retracted(current):
                            continue
                    raise
        except Exception as error:
            _log_publication_failure(self, error, document, artifacts, attempt=attempt + 1)
            self._discard_publication_artifacts(document['id'], written)
            raise
        if artifacts or stored_before:
            self._remove_unnamed_artifacts(document)
        self.read()
        return publication

    def _write_publication_artifacts(self, artifacts):
        """Create the artifact records; returns those created now, which a failure may remove.

        An id is derived from the citations it holds, so a record already saved under it holds
        the same citation: it is kept, and it is not this publication's to remove.
        """
        written = []
        for artifact in artifacts:
            try:
                saved = self.message_container.create_item(body=artifact)
            except exceptions.CosmosResourceExistsError:
                continue
            written.append({
                'id': artifact['id'], 'parent_message_id': artifact.get('parent_message_id'),
                'etag': (saved or {}).get('_etag') if isinstance(saved, dict) else None,
            })
        return written

    def _discard_publication_artifacts(self, message_id, written):
        """Remove a failed publication's artifacts that no saved message names.

        When the saved message cannot be read, the records are kept: whether it names them is
        not known, and a record no message names is never shown.
        """
        if not written:
            return
        # Resolved here, like the projection adapter: see _externalize_agent_citations.
        from functions_message_artifacts import agent_citation_artifact_ids

        try:
            saved = self.message_container.read_item(item=message_id, partition_key=self.conversation_id)
            named = set(agent_citation_artifact_ids(saved))
        except exceptions.CosmosResourceNotFoundError:
            named = set()
        except Exception as exc:
            log_event(
                '[ORCHESTRATION_RUNS] A failed publication kept its citation artifacts.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=self.run_id, conversation_id=self.conversation_id),
                    'outcome': 'artifacts_kept', 'exception_type': type(exc).__name__,
                    'artifact_record_count': len(written),
                },
            )
            return
        self._delete_artifact_records([
            record for record in written
            if record['id'] not in named and record.get('parent_message_id') not in named
        ], outcome='failed_publication_artifacts_not_removed')

    def _remove_unnamed_artifacts(self, document):
        """After a publication, remove this message's artifacts the saved message does not name.

        These are an earlier publication's (a waiting run's answer replaced by its continuation)
        or ones written for a reply that a retraction kept. The answer is saved; a record left
        behind is never shown and is removed with the message, so a failure here is logged.
        """
        # Resolved here, like the projection adapter: see _externalize_agent_citations.
        from functions_message_artifacts import agent_citation_artifact_ids, read_message_artifact_documents

        try:
            named = set(agent_citation_artifact_ids(document))
            records = read_message_artifact_documents(self.message_container, self.conversation_id, document['id'])
        except Exception as exc:
            log_event(
                '[ORCHESTRATION_RUNS] Superseded citation artifacts could not be listed.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=self.run_id, conversation_id=self.conversation_id),
                    'outcome': 'superseded_artifacts_not_listed', 'exception_type': type(exc).__name__,
                },
            )
            return
        self._delete_artifact_records([
            {'id': record['id'], 'parent_message_id': record.get('parent_message_id'), 'etag': record.get('_etag')}
            for record in records
            if record['id'] not in named and record.get('parent_message_id') not in named
        ], outcome='superseded_artifacts_not_removed')

    def _delete_artifact_records(self, records, *, outcome):
        failed = 0
        for record in records:
            try:
                self.message_container.delete_item(
                    item=record['id'], partition_key=self.conversation_id,
                    **({'etag': record['etag'], 'match_condition': MatchConditions.IfNotModified} if record.get('etag') else {}),
                )
            except exceptions.CosmosResourceNotFoundError:
                continue
            except Exception:
                failed += 1
        if failed:
            log_event(
                '[ORCHESTRATION_RUNS] Citation artifact records could not be removed.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=self.run_id, conversation_id=self.conversation_id),
                    'outcome': outcome, 'artifact_record_count': len(records), 'failed_delete_count': failed,
                },
            )

    def _owns_publication_guard(self, guard):
        return (
            guard.get('id') == _publication_id(self.run_id)
            and guard.get('conversation_id') == self.conversation_id
            and guard.get('run_id') == self.run_id and guard.get('user_id') == self.user_id
            and guard.get('token') == self.token and guard.get('role') == 'assistant_artifact'
            and guard.get('claim_id') == self.claim_id
            and (guard.get('metadata') or {}).get('orchestration_publication_guard') is True
        )

    def _published_message_matches(self, document, digest):
        """A lost batch acknowledgement is success only for this exact publication."""
        self.read()
        try:
            guard = self.message_container.read_item(
                item=_publication_id(self.run_id), partition_key=self.conversation_id,
            )
            saved = self.message_container.read_item(item=document['id'], partition_key=self.conversation_id)
        except exceptions.CosmosResourceNotFoundError:
            return False
        matches = (
            self._owns_publication_guard(guard)
            and guard.get('published_message_id') == document['id']
            and guard.get('document_digest') == digest
            and publication_documents_match(
                run_store._strip_cosmos_metadata(document), run_store._strip_cosmos_metadata(saved),
            )
        )
        self.read()
        return matches

    def _require_owned(self, record):
        if (
            not self.token or (record.get('execution_lease') or {}).get('token') != self.token
            or (record.get('execution_lease') or {}).get('claim_id') != self.claim_id
            or not _live(record) or record.get('latest_attempt_run_id') not in (None, self.run_id)
        ):
            raise CheckpointError('ownership_lost')
        return record

    def read(self):
        """Read the run and its conversation now, and confirm this attempt still owns them."""
        return self._read_now()[0]

    def _read_now(self):
        if self.failed:
            raise self.failed
        confirmed_at = time.monotonic()
        seen = []

        def authorize():
            conversation = self.authorize() if callable(self.authorize) else False
            seen.append(conversation)
            return conversation

        try:
            record = self._require_owned(_owned(self.run_id, self.user_id, self.conversation_id, authorize))
        except Exception:
            with self.lock:
                self._confirmation = None
            raise
        kept = deepcopy(record)
        with self.lock:
            self._confirmation = (confirmed_at, kept, seen[-1])
        return record, kept, seen[-1]

    def _confirmed(self):
        if self.failed:
            raise self.failed
        with self.lock:
            confirmation = self._confirmation
        if confirmation is not None and time.monotonic() - confirmation[0] < CONFIRMATION_SECONDS:
            self._require_owned(confirmation[1])
            return confirmation[1:]
        return self._read_now()[1:]

    def confirmed(self):
        """The run as this attempt last confirmed it, if that was less than
        ``CONFIRMATION_SECONDS`` ago; otherwise read now (from 1.0.165).

        For the lease's checks that only read: whether the attempt may go on reading its own
        checkpoints and steps. Each such check read the conversation and the run again,
        hundreds of times a step. A retained result's checks do not use it: they read now
        (``lease.read``). A cancellation, a deletion or another owner is still seen within
        the interval, the lease's expiry is checked against the clock each time, and every
        write is still fenced by its own conditional write. The record returned is shared:
        read it, never change it.
        """
        return self._confirmed()[0]

    def authorized(self):
        """The conversation as this attempt last confirmed it with its run (``confirmed``).

        The authorization a proof of retained work gives each checkpoint it reads, in place of
        a read of the conversation per checkpoint document.
        """
        return self._confirmed()[1]

    def update(self, updates, *, precondition=None):
        with self.lock:
            for _ in range(8):
                record = self.read()
                if precondition is not None:
                    precondition(record)
                try:
                    saved = _replace(record, updates)
                except exceptions.CosmosAccessConditionFailedError:
                    continue
                except Exception:
                    saved = _owned(self.run_id, self.user_id, self.conversation_id, self.authorize)
                    released = 'execution_lease' in updates and updates['execution_lease'] is None
                    owned = (
                        saved.get('latest_attempt_run_id') in (None, self.run_id)
                        and (
                            (
                                (saved.get('execution_lease') or {}).get('token') == self.token
                                and (saved.get('execution_lease') or {}).get('claim_id') == self.claim_id
                                and _live(saved)
                            )
                            or (
                                released and saved.get('execution_lease') is None
                                and (saved.get('continuation_submission') or {}).get('claim_id') == self.claim_id
                            )
                        )
                    )
                    if owned and all(saved.get(key) == value for key, value in updates.items()):
                        return saved
                    raise
                with self.lock:
                    if self._confirmation is not None:
                        # The write confirmed the run as saved; the conversation was confirmed
                        # by the read that preceded it.
                        self._confirmation = (self._confirmation[0], deepcopy(saved), self._confirmation[2])
                return saved
            raise CheckpointError('ownership_lost')

    def initialize_checkpoint_state(self, updates, *, precondition=None):
        """Own the initial checkpoint CAS; continuation also freezes its first binding."""
        return self.update(updates, precondition=precondition)

    def renew(self):
        self.update({'execution_lease': {
            'token': self.token, 'heartbeat_at': _now().isoformat(),
            'expires_at': (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(),
            **({'claim_id': self.claim_id} if self.claim_id is not None else {}),
        }})

    def cancel_requested(self):
        return bool(self.confirmed().get('cancellation_requested_at'))

    def ensure_publication_guard(self):
        record = self.read()
        if self.message_container is None:
            return
        guard = {
            'id': _publication_id(self.run_id), 'conversation_id': self.conversation_id,
            'user_id': self.user_id, 'run_id': self.run_id, 'token': self.token,
            'role': 'assistant_artifact', 'content': '',
            'metadata': {'is_generated_chat_artifact': True, 'orchestration_publication_guard': True},
            **({'claim_id': self.claim_id} if self.claim_id is not None else {}),
        }
        try:
            self.message_container.create_item(body=guard)
            return
        except exceptions.CosmosResourceExistsError:
            if self.claim_id is None:
                raise
        submission = record.get('continuation_submission') or {}
        previous = submission.get('publication_guard')
        if submission.get('claim_id') != self.claim_id or type(previous) is not dict:
            raise CheckpointError('ownership_lost')
        for _ in range(8):
            self.read()
            current = self.message_container.read_item(
                item=guard['id'], partition_key=self.conversation_id,
            )
            if self._owns_publication_guard(current):
                return
            if (
                any(current.get(key) != guard[key] for key in (
                    'id', 'conversation_id', 'user_id', 'run_id', 'role',
                ))
                or (current.get('metadata') or {}).get('orchestration_publication_guard') is not True
                or current.get('token') != self.token
                or current.get('claim_id') != previous.get('claim_id')
                or previous.get('present') is not True
            ):
                raise CheckpointError('ownership_lost')
            replacement = run_store._strip_cosmos_metadata(deepcopy(current))
            replacement.update({'token': self.token, 'claim_id': self.claim_id})
            try:
                self.message_container.replace_item(
                    item=guard['id'], body=replacement, etag=current['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
                self.read()
                return
            except exceptions.CosmosAccessConditionFailedError:
                continue
        raise CheckpointError('ownership_lost')

    def start(self):
        self.update({'finalization_status': 'pending'})
        self.ensure_publication_guard()

        def heartbeat():
            while not self.stopped.wait(HEARTBEAT_SECONDS):
                try:
                    self.renew()
                except Exception as exc:
                    self.failed = CheckpointError('ownership_lost')
                    log_event(
                        '[ORCHESTRATION_RUNS] Execution heartbeat failed closed.',
                        extra={'run_id': self.run_id, 'error_type': type(exc).__name__}, level=logging.ERROR,
                    )
                    return

        self.thread = threading.Thread(target=heartbeat, name=f'orchestration-lease-{self.run_id}', daemon=True)
        self.thread.start()
        return self

    def close(self, *, release=False):
        self.stopped.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=HEARTBEAT_SECONDS + 1)
        if release:
            return self.update({'execution_lease': None})
        return None


def claim_waiting_continuation(run_id, user_id, data, *, authorize, message_container=None):
    """Claim one explicit v2 refresh without changing producer attempt or guard token.

    Returns ``{"acquired": bool, "record": private_run_record}``. A repeated
    submission returns acquired=False and MUST NOT dispatch another worker.
    """
    if (
        type(data) is not dict or set(data) != _CONTINUATION_FIELDS
        or not all(_valid_id(data.get(key)) for key in _CONTINUATION_FIELDS)
    ):
        raise RecoveryError('Invalid continuation request.', code='invalid_request', status_code=400)
    conversation_id = data['conversation_id']
    record = _owned(run_id, user_id, conversation_id, authorize)
    request_digest = fingerprint(data)
    previous = record.get('continuation_submission') or {}
    if previous.get('submission_id') == data['submission_id']:
        if previous.get('fingerprint') != request_digest:
            raise RecoveryError(
                code='recovery_changed', rule='continuation_submission_fingerprint_changed',
                stage='continuation_claim',
            )
        return {'acquired': False, 'record': record}
    if record.get('checkpoint_version') != CHECKPOINT_VERSION or not record.get('execution_binding'):
        raise RecoveryError(code='legacy_no_checkpoints')
    approval = record.get('approval') or (record.get('plan') or {}).get('approval') or {}
    if (
        record.get('recovery_version') != data['expected_version']
        or record.get('latest_attempt_run_id') not in (None, record['id'])
        or approval.get('state') != 'approved'
        or record.get('cancellation_requested_at')
        or record.get('status') not in {'waiting', 'running'}
    ):
        raise RecoveryError(
            code='recovery_changed', rule='continuation_run_binding_changed',
            stage='continuation_claim',
        )
    try:
        # With the time credited for waiting on the person (from 1.0.381): an answer given
        # while the run is still within it continues the run.
        deadline = execution_deadline(record)
    except (KeyError, TypeError, ValueError) as exc:
        raise RecoveryError(
            code='recovery_changed', rule='continuation_deadline_invalid',
            stage='continuation_claim',
        ) from exc
    if deadline <= _now():
        failure = build_failure('run_timeout')
        try:
            stopped = _replace(record, {
                'status': 'failed', 'outcome': 'failed', 'failure': failure,
                'error': failure['message'], 'execution_lease': None, 'completed_at': _now().isoformat(),
                'recovery_version': uuid.uuid4().hex, 'closed_for': 'run_timeout',
            })
        except exceptions.CosmosAccessConditionFailedError as exc:
            raise RecoveryError(
                code='recovery_changed', rule='continuation_timeout_commit_changed',
                stage='continuation_claim',
            ) from exc
        fence_publication(stopped, message_container)
        raise RecoveryError(failure['message'], code='run_timeout')
    if _live(record):
        raise RecoveryError(
            'Another worker owns this continuation.', code='execution_live',
            rule='continuation_worker_live', stage='continuation_claim',
        )
    store = checkpoint_store(record, authorize)
    lifecycle = store._read(LIFECYCLE_ID)
    token = lifecycle.get('token')
    if (
        lifecycle.get('deleted') or not _valid_id(token)
        or ((record.get('execution_lease') or {}).get('token') not in (None, token))
    ):
        raise RecoveryError(
            code='ownership_lost', rule='continuation_lifecycle_guard_changed',
            stage='continuation_claim',
        )
    waiting = []
    planned = {step['step_id']: step for step in record['plan']['steps']}
    for step in _execution_steps(record):
        if step.get('status') == 'running':
            raise RecoveryError(
                code='result_commit_unconfirmed', rule='continuation_producer_commit_unconfirmed',
                stage='continuation_claim', producer_capability_id=step.get('capability_id'),
            )
        if step.get('status') != 'waiting' or not store.has_manifest(step['step_id'], waiting=True):
            continue
        payload = store.load(step['step_id'], waiting=True)
        declared = planned.get(step['step_id'])
        if (
            payload.get('binding') != record['execution_binding']
            or type(payload.get('result', {}).get('wait')) is not dict
            or not payload['result']['wait']
        ):
            raise RecoveryError(
                code='checkpoint_invalid', rule='continuation_checkpoint_binding_invalid',
                stage='waiting_checkpoint_binding', producer_capability_id=declared['capability_id']
                if declared is not None else None,
            )
        if declared is None or declared.get('enabled') is not True:
            raise RecoveryError(
                code='checkpoint_invalid', rule='continuation_wait_step_missing',
                stage='waiting_checkpoint_binding',
                producer_capability_id=(declared or {}).get('capability_id'),
            )
        capability = get_capability(declared['capability_id'], contract_version=2)
        if payload['result'].get('task_result') is not None:
            pending = TaskResult.from_dict(payload['result']['task_result'])
            if pending.status != 'pending' or pending.outputs:
                raise RecoveryError(
                    code='checkpoint_invalid', rule='continuation_pending_result_invalid',
                    stage='waiting_checkpoint_binding',
                    producer_capability_id=declared['capability_id'],
                )
            producer = pending.producer
        else:
            original = store.load(step['step_id'], input_only=True)
            producer = ProducerIdentity.from_dict(original['result_producer'])
            if declared.get('role') != 'render':
                raise RecoveryError(
                    code='checkpoint_invalid', rule='continuation_input_only_producer_invalid',
                    stage='waiting_checkpoint_binding', producer_capability_id=declared['capability_id'],
                )
        if (
            capability is None
            or producer != ProducerIdentity(
                user_id, conversation_id, run_id, record.get('attempt_index', 1),
                step['step_id'], declared['capability_id'], capability['result_contract_version'],
            )
        ):
            raise RecoveryError(
                code='recovery_changed', rule='continuation_producer_identity_changed',
                stage='waiting_checkpoint_binding', producer_capability_id=declared['capability_id'],
            )
        waiting.append(step['step_id'])
    if not waiting:
        raise RecoveryError(code='result_not_ready')
    publication_guard = None
    if message_container is not None:
        try:
            guard = message_container.read_item(
                item=_publication_id(run_id), partition_key=conversation_id,
            )
        except exceptions.CosmosResourceNotFoundError:
            publication_guard = {'present': False, 'claim_id': None}
        else:
            if (
                guard.get('user_id') != user_id or guard.get('conversation_id') != conversation_id
                or guard.get('run_id') != run_id or guard.get('role') != 'assistant_artifact'
                or (guard.get('metadata') or {}).get('orchestration_publication_guard') is not True
                or guard.get('token') != token
            ):
                raise RecoveryError(code='ownership_lost')
            publication_guard = {'present': True, 'claim_id': guard.get('claim_id')}
    claim_id = uuid.uuid4().hex
    updates = {
        'status': 'running', 'execution_lease': {**lease_fields(), 'token': token, 'claim_id': claim_id},
        'recovery_version': uuid.uuid4().hex,
        'continuation_submission': {
            'submission_id': data['submission_id'], 'fingerprint': request_digest,
            'claim_id': claim_id, 'waiting_step_ids': waiting,
            'checkpoint_claim_id': lifecycle.get('claim_id'), 'publication_guard': publication_guard,
        },
    }
    if record.get('scheduler_not_before') is not None:
        # The run no longer waits, so if this worker is lost the scheduler takes the run when the
        # lease ends (from 1.0.324). The next pause writes its own moment.
        updates['scheduler_not_before'] = None
    try:
        claimed = _replace(record, updates)
    except exceptions.CosmosAccessConditionFailedError as exc:
        raise RecoveryError(code='recovery_changed') from exc
    except Exception:
        claimed = _owned(run_id, user_id, conversation_id, authorize)
        if any(claimed.get(key) != value for key, value in updates.items()):
            raise
    lease = ExecutionLease(claimed, authorize, message_container=message_container)
    checkpoint_store(
        claimed, lease.read, token=token, claim_id=claim_id,
    ).adopt_claim(lifecycle.get('claim_id'))
    lease.ensure_publication_guard()
    if lease.cancel_requested():
        failure = build_failure('user_cancelled')
        cancelled = lease.update({
            'status': 'cancelled', 'outcome': 'cancelled', 'failure': failure,
            'completed_at': _now().isoformat(), 'execution_lease': None,
        })
        fence_publication(cancelled, message_container)
        raise RecoveryError(failure['message'], code='user_cancelled')
    return {'acquired': True, 'record': lease.read()}


def request_cancellation(run_id, user_id, conversation_id, authorize, *, analysis_cancel=None):
    for _ in range(8):
        record = _owned(run_id, user_id, conversation_id, authorize)
        try:
            if record.get('status') not in _TERMINAL or _live(record):
                record = _replace(record, {
                    'cancellation_requested_at': record.get('cancellation_requested_at') or _now().isoformat(),
                    'cancellation_requested_by': user_id,
                })
        except exceptions.CosmosAccessConditionFailedError:
            continue
        analyze_steps = _retained_producer_steps(record)
        if analyze_steps:
            # Keep this optional I/O dependency out of unrelated run recovery.
            if analysis_cancel is None:
                from functions_workflow_result_store import cancel_orchestration_analysis_result
                analysis_cancel = cancel_orchestration_analysis_result
            try:
                for step in analyze_steps:
                    analysis_cancel(user_id, conversation_id, run_id, step['step_id'])
            except Exception as exc:
                log_event(
                    '[ORCHESTRATION_RUNS] Analysis cancellation fence could not be confirmed.',
                    extra={'run_id': run_id, 'error_type': type(exc).__name__}, level=logging.ERROR,
                )
                raise RecoveryError('The cancellation could not be confirmed. Please retry.', status_code=503) from exc
        return record
    raise RecoveryError('The cancellation could not be saved. Please retry.', status_code=503)


def _validate_payload_sources(payload, context, settings, user_id):
    """Recheck every retained result a checkpoint references.

    Each result's producer, lineage integrity and external sources are checked again.
    The documents those results were produced from are not reread; a resumed step that
    reads documents itself checks them as inputs when it runs.
    """
    state = payload.get('state') or {}
    if getattr(context, 'plan_contract_version', None) != 2 or state.get('plan_contract_version') != 2:
        raise CheckpointError('checkpoint_invalid')
    try:
        service = require_result_service(context)
        tasks = state.get('task_results')
        aliases = state.get('result_aliases')
        if type(tasks) is not dict or type(aliases) is not dict:
            raise CheckpointError('checkpoint_invalid')
        references = []
        for step_id, value in tasks.items():
            task = TaskResult.from_dict(value)
            if step_id != task.producer.step_id:
                raise CheckpointError('checkpoint_invalid')
            service.access.authorize_producer(task.producer)
            references.extend(task.outputs)
        for alias, value in aliases.items():
            reference = ResultRef.from_dict(value)
            if alias != reuse_alias(reference) and context.result_aliases.get(alias) != reference:
                raise CheckpointError('recovery_changed')
            references.append(reference)
        for reference in references:
            service.open_result(reference, allow_partial=True, require_current_sources=True).recheck()
            if (
                reference.producer.run_id != context.run_id
                or reference.producer.attempt_index != context.attempt_index
            ):
                context.result_aliases[reuse_alias(reference)] = reference
    except (exceptions.CosmosResourceNotFoundError, ResourceNotFoundError) as exc:
        raise CheckpointError('result_unavailable') from exc
    except _STORAGE_READ_ERRORS as exc:
        raise CheckpointError('checkpoint_storage_unavailable') from exc
    except (ResultContractError, ResultUnavailableError, PermissionError, ScreeningError) as exc:
        raise_source_service_failure(exc)
        raise CheckpointError('result_unavailable') from exc


def validate_resume(record, context, settings, authorize, *, source_run_id=None, allow_waiting=False):
    """Reconstruct from persisted data without invoking any capability."""
    held_id = _held_parent(record)
    source_id = record['id'] if allow_waiting else (
        source_run_id or held_id or record.get('retry_of_run_id') or record['id']
    )
    source = _owned(source_id, record['user_id'], record['conversation_id'], authorize)
    narrative_continuation = record.get('available_information_continuation') is True
    if narrative_continuation and not _valid_id(record.get('retry_of_run_id')):
        raise CheckpointError('checkpoint_invalid')
    continuation_parent = (
        _owned(record['retry_of_run_id'], record['user_id'], record['conversation_id'], authorize)
        if narrative_continuation else None
    )
    expected_plan = (
        _validate_inherited_parent(record, continuation_parent, available_information=True)
        if narrative_continuation else source['plan']
    )
    if (
        (source.get('turn_id') or source['plan'].get('turn_id')) != (record.get('turn_id') or record['plan'].get('turn_id'))
        or expected_plan is None or effective_plan(expected_plan) != effective_plan(record['plan'])
        or (
            source_id != record['id'] and source_id != held_id
            and source.get('latest_attempt_run_id') != record['id']
        )
        or (
            narrative_continuation
            and (
                source_id not in {record['id'], continuation_parent['id']}
                or continuation_parent.get('latest_attempt_run_id') != record['id']
            )
        )
    ):
        raise CheckpointError(
            'recovery_changed', rule='saved_plan_or_turn_changed',
            stage='resume_identity',
        )
    if held_id is not None and source_id == held_id:
        # It delivers the answer an earlier attempt held: that attempt is its source (1.0.223).
        _validate_held_parent(record, source)
    if getattr(context, 'export_catalog', None) is not None:
        admitted_pairs = admitted_export_pairs(context.export_catalog)
        for step in record['plan'].get('steps') or []:
            if step['capability_id'] == 'render_file' and (
                step['arguments']['output_format'], step['arguments']['profile']
            ) not in admitted_pairs:
                raise CheckpointError('context_unavailable')
    if allow_waiting and (
        source_id != record['id'] or context.run_id != source_id
        or context.attempt_index != source.get('attempt_index', 1)
    ):
        raise CheckpointError('ownership_lost')
    result_service = require_result_service(context)
    source = reconcile_checkpoints(source, authorize, result_service=result_service)
    from_parent_run = narrative_continuation and source_id == continuation_parent['id']
    source_binding = checked_run_binding(
        source, context, continuation_parent['plan'] if from_parent_run else record['plan'], settings,
        stage='resume_binding',
    )
    if not narrative_continuation:
        binding = parent_binding = source_binding
    elif from_parent_run:
        binding, parent_binding = context_binding(context, record['plan'], settings), source_binding
    else:
        binding = source_binding
        parent_binding = checked_run_binding(
            continuation_parent, context, continuation_parent['plan'], settings, stage='resume_binding',
        )
    if narrative_continuation and record.get('continuation_source_binding') != parent_binding:
        raise CheckpointError('recovery_changed')
    source_steps = {step['step_id']: step for step in _execution_steps(source)}
    checkpoint_sources = {}
    if narrative_continuation:
        captured = record.get('continuation_source_checkpoints')
        if type(captured) is not dict or set(captured) != set(record.get('retry_reused_step_ids') or []):
            raise CheckpointError('checkpoint_invalid')
        parent_steps = {step['step_id']: step for step in _execution_steps(continuation_parent)}
        own_store = checkpoint_store(source, authorize)
        for step_id in captured:
            if source_id == continuation_parent['id'] or not own_store.has_manifest(step_id):
                if step_id not in parent_steps:
                    raise CheckpointError('checkpoint_invalid')
                source_steps[step_id] = parent_steps[step_id]
                checkpoint_sources[step_id] = continuation_parent
    # A continuation keeps failed steps terminal, so nothing it restores is stale. Any other
    # resume runs them again, so a step that completed without one of their outputs cannot
    # be reused. Preparing a retry, or running the attempt it created, is a new attempt:
    # it renders its own files instead of reusing the superseded attempt's.
    stale = set() if allow_waiting else _reuse_invalidated_by_rerun(record, {
        step_id for step_id, saved in source_steps.items() if saved.get('status') in _retained_statuses(source)
    }, new_attempt=source_run_id is not None or bool(record.get('retry_of_run_id')),
        partial_producers=set() if narrative_continuation else _partial_dependency_recovery(source)[0],
    )
    payloads = {}
    state_fields = STATE_FIELDS + OPTIONAL_STATE_FIELDS + DEPENDENCY_STATE_FIELDS
    initial_state = {key: deepcopy(getattr(context, key, None)) for key in state_fields}
    absent_optional_fields = {key for key in state_fields if not hasattr(context, key)}
    completed_before = set(getattr(context, '_completed_result_step_ids', ()))
    context._completed_result_step_ids = set(completed_before)
    try:
        context.execution_manifest = deepcopy(source.get('execution_initial_manifest') or [])
        for step in record['plan'].get('steps') or []:
            if not step.get('enabled', True):
                continue
            saved = source_steps.get(step['step_id']) or {}
            if saved.get('status') == 'waiting':
                if not allow_waiting:
                    if source.get('status') in _TERMINAL:
                        # The attempt that waited has ended, so nothing will finish this wait.
                        # A new attempt runs the step again instead of reusing it.
                        continue
                    raise CheckpointError('result_not_ready')
                source_store = checkpoint_store(source, authorize)
                if not source_store.has_manifest(step['step_id'], waiting=True):
                    continue
                payload = source_store.load(step['step_id'], waiting=True)
                if (
                    payload.get('binding') != binding
                    or payload.get('input_fingerprint') != step_input_fingerprint(
                        step, context, binding, settings=settings,
                    )
                ):
                    raise CheckpointError(
                        'recovery_changed', rule='waiting_input_or_binding_changed',
                        stage='waiting_checkpoint_binding',
                        producer_capability_id=step.get('capability_id'),
                    )
                _validate_payload_sources(payload, context, settings, record['user_id'])
                restore_context(context, payload)
                payloads[step['step_id']] = payload
                continue
            if saved.get('status') == 'running':
                raise CheckpointError('result_commit_unconfirmed')
            if saved.get('status') not in _retained_statuses(source) or step['step_id'] in stale:
                continue
            checkpoint_source = checkpoint_sources.get(step['step_id'], source)
            payload = _completed_checkpoint(
                checkpoint_source, step['step_id'], authorize, result_service=result_service,
            )
            from_parent = narrative_continuation and checkpoint_source['id'] == continuation_parent['id']
            expected_binding = parent_binding if from_parent else source_binding
            source_step = next(
                item for item in checkpoint_source['plan']['steps'] if item['step_id'] == step['step_id']
            ) if from_parent else step
            if narrative_continuation and effective_plan({'steps': [source_step]}) != effective_plan({'steps': [step]}):
                raise CheckpointError(
                    'recovery_changed', rule='continuation_producer_step_changed',
                    stage='producer_step_binding', producer_capability_id=step.get('capability_id'),
                )
            if from_parent:
                captured = record['continuation_source_checkpoints'][step['step_id']]
                if (
                    type(captured) is not dict or captured.get('source_run_id') != continuation_parent['id']
                    or captured.get('payload_digest') != fingerprint(payload)
                    or captured.get('provenance') != payload.get('provenance')
                ):
                    raise CheckpointError('checkpoint_invalid')
            if (
                payload.get('binding') != expected_binding
                or payload.get('input_fingerprint') != step_input_fingerprint(
                    source_step, context, expected_binding, settings=settings,
                )
            ):
                raise CheckpointError(
                    'recovery_changed', rule='completed_input_fingerprint_changed',
                    stage='completed_checkpoint_binding',
                    producer_capability_id=step.get('capability_id'),
                )
            _validate_payload_sources(payload, context, settings, record['user_id'])
            restore_context(context, payload)
            if from_parent:
                payload = deepcopy(payload)
                payload['binding'] = binding
                payload['input_fingerprint'] = step_input_fingerprint(step, context, binding, settings=settings)
            context._completed_result_step_ids.add(step['step_id'])
            payloads[step['step_id']] = payload
    finally:
        context._completed_result_step_ids = completed_before
        for key, value in initial_state.items():
            if key in absent_optional_fields:
                if hasattr(context, key):
                    delattr(context, key)
            else:
                setattr(context, key, value)
    if record.get('retry_of_run_id') and not narrative_continuation and not allow_waiting:
        retained_checks = {}
        source_store = checkpoint_store(source, authorize)
        for step in record['plan'].get('steps') or []:
            saved = source_steps.get(step['step_id']) or {}
            upstream = set(step.get('depends_on') or ()) | {
                spec.binding.step_id for spec in step_input_specs(step) if spec.binding.step_id is not None
            }
            if (
                step.get('enabled') and step['capability_id'] == 'compose'
                and upstream <= set(payloads)
                and saved.get('status') == 'failed'
                and (saved.get('failure') or {}).get('code') in (
                    'completeness_unavailable', 'completeness_incomplete',
                    # A held answer: its check passed, and the next attempt delivers it.
                    ANSWER_STATES_GAP_CODE,
                )
            ):
                assessment = source_store.load_completeness(step['step_id'], binding=source_binding)
                if assessment is not None:
                    retained_checks[step['step_id']] = assessment
        context.completeness_retry_states = retained_checks
        if record.get('retry_scope') == 'check' and any(
            step.get('enabled') and step['capability_id'] == 'compose'
            and step['step_id'] not in payloads and step['step_id'] not in retained_checks
            for step in record['plan'].get('steps') or []
        ):
            raise CheckpointError('checkpoint_unavailable')
    context.gap_held_check = _gap_held_check(record, continuation_parent, parent_binding, authorize)
    return payloads


def _gap_held_check(record, parent, parent_binding, authorize):
    """The saved check of the answer a round of the gap loop revises, or None (gap round speed).

    The attempt that runs a round is the planner's revised plan for the attempt that held the
    answer (``available_information_continuation``), and the round names the answer step whose
    answer it set out to fill (``gap_round.held``; functions_gap_loop.gap_round_facts). That
    step's check is read from the held attempt's own store, under the binding the attempt was
    run with, and only when the step is held there (``ANSWER_STATES_GAP_CODE``). Anything else
    is no held answer, and the round's answer step writes from its inputs.
    """
    gap_round = record.get('gap_round') if isinstance(record.get('gap_round'), dict) else {}
    held = gap_round.get('held') if isinstance(gap_round.get('held'), dict) else {}
    step_id = held.get('step_id')
    if (
        not isinstance(parent, dict) or record.get('available_information_continuation') is not True
        or not isinstance(step_id, str) or not step_id
    ):
        return None
    row = next((step for step in _execution_steps(parent) if step.get('step_id') == step_id), None)
    if (
        not isinstance(row, dict) or row.get('status') != 'failed'
        or (row.get('failure') or {}).get('code') != ANSWER_STATES_GAP_CODE
    ):
        return None
    state = checkpoint_store(parent, authorize).load_completeness(step_id, binding=parent_binding)
    return {'step_id': step_id, 'state': state} if isinstance(state, dict) else None


def reconcile_for_reading(record, authorize):
    """``reconcile_checkpoints`` for a reader that only shows a run.

    A checkpoint an attempt inherited is proven when that attempt is prepared and again when
    it runs, by code that holds the result service. A reader holds none, so before 0.261.514
    a run that inherited a receipt-backed checkpoint could not be read at all: its detail
    answered 503 and the run list of its whole conversation answered 500.
    """
    return reconcile_checkpoints(record, authorize, _defer_inherited_validation=True)


def prepare_retry(
    run_id, user_id, data, *, authorize, validate, message_container=None, server_continuation=False,
    scheduler_starts=False,
):
    if (
        not isinstance(data, dict) or set(data) - _RETRY_FIELDS
        or not all(_valid_id(data.get(key)) for key in ('conversation_id', 'submission_id', 'expected_version'))
        or type(data.get('confirm_external_effects', False)) is not bool
        or type(data.get('use_available_information', False)) is not bool
    ):
        raise RecoveryError('Invalid retry request.', code='invalid_request', status_code=400)
    conversation_id = data['conversation_id']
    record = _owned(run_id, user_id, conversation_id, authorize)
    request_digest = fingerprint(data)
    submission = record.get('retry_submission') or {}
    if submission.get('submission_id') == data['submission_id']:
        if submission.get('fingerprint') != request_digest:
            raise RecoveryError('This retry submission changed.', code='recovery_changed')
        return _owned(submission['run_id'], user_id, conversation_id, authorize)
    # The validate callback below rechecks receipt chains with its initialized service.
    # Structural admission alone cannot reopen a receipt-backed ancestor.
    record = reconcile_checkpoints(record, authorize, _defer_inherited_validation=True)
    recovery = recovery_projection(record)
    use_available = data.get('use_available_information', False)
    if use_available and recovery.get('can_use_available_information') is not True:
        raise RecoveryError('Available-information continuation is not eligible for this attempt.', recovery=recovery)
    if server_continuation and use_available and recovery.get('revised_plan_needs_approval') is True:
        # A plan wider than the approved one is the person's to start, never the server's.
        raise RecoveryError(
            'The revised plan adds to the approved plan and waits for approval.',
            code='approval_required', recovery=recovery,
        )
    # The approval a person gave that an attempt the server starts continues under (from
    # 1.0.50). An attempt that names none is not continued without the person.
    inherited = inherited_approval(record) if server_continuation is True else None
    if server_continuation is True and inherited is None:
        raise RecoveryError(
            'This attempt has no approval to continue under. Review it and retry if you want to.',
            code='approval_unavailable', recovery=recovery,
        )
    if record.get('recovery_version') != data['expected_version'] or recovery.get('current_run_id'):
        raise RecoveryError(
            'The recovery state changed. Reload this run.', code='recovery_changed',
            recovery=recovery, current_run_id=recovery.get('current_run_id'),
        )
    receipt_candidate = recovery['reason_code'] == 'result_commit_unconfirmed'
    if not recovery['eligible'] and not receipt_candidate and not use_available:
        raise RecoveryError(recovery['message'], recovery=recovery)
    if recovery['requires_confirmation'] and not data.get('confirm_external_effects'):
        raise RecoveryError(
            'This step may already have performed external actions. Confirm before retrying.',
            code='confirmation_required', recovery=recovery,
        )
    if not callable(validate):
        raise RecoveryError()
    try:
        payloads = validate(record)
        if not isinstance(payloads, dict):
            raise CheckpointError('checkpoint_invalid')
        planned = {step['step_id']: step for step in record['plan']['steps'] if step.get('enabled')}
        if set(payloads) - set(planned) or set(recovery['reused_step_ids']) - set(payloads):
            raise CheckpointError('checkpoint_invalid')
        records = {step['step_id']: step for step in _execution_steps(record)}
        for step_id, payload in payloads.items():
            if (
                payload.get('step_id') != step_id or payload.get('binding') != record.get('execution_binding')
                or (payload.get('result') or {}).get('status') not in _retained_statuses(record)
            ):
                raise CheckpointError('checkpoint_invalid')
            saved = records.setdefault(step_id, {
                'step_id': step_id, 'capability_id': planned[step_id]['capability_id'],
            })
            saved.update({
                'status': payload['result']['status'], 'checkpoint_available': True,
                'effects_uncertain': False, 'failure': None, 'error': None,
            })
            if payload['result'].get('task_result') is not None:
                task = TaskResult.from_dict(payload['result']['task_result'])
                if task.producer.step_id != step_id:
                    raise CheckpointError('checkpoint_invalid')
                saved['task_result'] = task.to_dict()
        record['execution_steps'] = list(records.values())
        continuation_plan = _available_information_continuation_plan(record) if use_available else None
        if use_available and continuation_plan is None:
            raise CheckpointError('recovery_changed')
        recovery = recovery_projection(
            {**record, 'plan': continuation_plan} if use_available else record,
        )
        if not recovery['eligible'] or set(payloads) != set(recovery['reused_step_ids']):
            raise CheckpointError(recovery['reason_code'] or 'checkpoint_invalid')
    except CheckpointError as exc:
        blocked = {
            **recovery, 'eligible': False, 'reason_code': exc.code, 'message': exc.failure['message'],
            'can_pass_later': exc.code in RETRY_REFUSALS_THAT_CAN_PASS,
        }
        if exc.code == 'checkpoint_storage_unavailable':
            raise RecoveryError(
                exc.failure['message'], code=exc.code, status_code=503, recovery=blocked,
            ) from exc
        raise RecoveryError(exc.failure['message'], recovery=blocked) from exc
    except (ValueError, PermissionError) as exc:
        raise RecoveryError(build_failure('context_unavailable')['message']) from exc

    # Fence the steps partition first. If the later parent CAS loses, the old
    # attempt remains safely fenced and the winning successor is authoritative.
    # The checks before these writes read the conversation now, also when ``authorize``
    # accepts a confirmation for the proof above (from 1.0.165).
    authorize_now = read_now(authorize)
    checkpoint_store(record, authorize, authorize_write=authorize_now).fence(
        allow_missing=bool(record.get('inherited_checkpoints')),
    )
    fence_publication(record, message_container)
    current = _owned(run_id, user_id, conversation_id, authorize_now)
    if current.get('_etag') != record.get('_etag'):
        raise RecoveryError('The recovery state changed. Reload this run.', code='recovery_changed')
    return _create_attempt(
        record, record, user_id, conversation_id, data, request_digest, authorize, payloads, recovery,
        server_continuation=server_continuation, inherited=inherited, use_available=use_available,
        continuation_plan=continuation_plan, scheduler_starts=scheduler_starts,
    )


# How far back an attempt's lineage is read to prove the attempt that held its turn's answer.
_HELD_LINEAGE_LIMIT = 16
_HELD_ANSWER_FIELDS = frozenset({'conversation_id', 'submission_id', 'expected_version'})


def _held_lineage(record, held, user_id, conversation_id, authorize, *, through_deliveries=False):
    """Prove ``held`` is an earlier attempt of ``record``'s turn, one unbroken line away.

    Every link is the attempt its parent names as its next one, in the same turn, and none of
    them delivered a held answer already (its hold has ended). With ``through_deliveries`` one that
    was to deliver it and failed does not break the line (from 1.0.413).
    """
    if record['id'] == held['id']:
        return
    current = record
    for _step in range(_HELD_LINEAGE_LIMIT):
        parent_id = current.get('retry_of_run_id')
        if not _valid_id(parent_id) or (current.get('hold_delivery') and not through_deliveries):
            break
        parent = held if parent_id == held['id'] else _owned(parent_id, user_id, conversation_id, authorize)
        if (
            parent.get('latest_attempt_run_id') != current['id']
            or parent.get('turn_id') != record.get('turn_id')
            or (parent.get('hold_delivery') and not through_deliveries)
        ):
            break
        if parent['id'] == held['id']:
            return
        current = parent
    raise RecoveryError(
        'The attempt that held this answer is not part of this turn.', code='recovery_changed',
    )


def prepare_held_answer(
    run_id, user_id, data, *, held_run_id, authorize, validate=None, confirm=None, message_container=None,
    server_continuation=False, scheduler_starts=False, ended_code=None, deadline_at=None,
):
    """Prepare the attempt that delivers the answer an earlier attempt held (from 1.0.223).

    ``run_id`` is the turn's last attempt, which failed with nothing to follow it, and
    ``held_run_id`` the earlier attempt that held its prepared answer to gather again. The new
    attempt follows ``run_id`` and runs the holder's plan: it inherits the holder's saved steps
    and the held answer's saved check, so it writes nothing anew and makes no model call. It
    reads nothing of the failed attempt, whose state (a step left running, a result never
    committed) cannot stop it. ``validate(holder)`` proves the holder's saved steps as a retry's
    are proved; ``confirm(record)`` asks again whether the server still decides this.

    The same fences, compare-and-swap and idempotent submission as ``prepare_retry``.

    ``ended_code`` creates it as an attempt that has already ended, for a delivery that could not be
    prepared to run (from 1.0.413): nothing of the holder is proved or inherited, because nothing
    runs. It may follow the holder itself, and an attempt that was to deliver the answer and failed.
    From 1.0.417 it is saved with the held answer as what it came to (``_held_answer_fields``), in the
    one write that makes it the turn's next attempt: either the answer is saved and only its
    publication is left, or nothing changed and the attempt before it keeps its retry.
    ``deadline_at`` is until when that publication may be made.
    """
    if (
        not isinstance(data, dict) or set(data) != _HELD_ANSWER_FIELDS
        or not all(_valid_id(data.get(key)) for key in _HELD_ANSWER_FIELDS)
        or not _valid_id(held_run_id) or (held_run_id == run_id and ended_code is None)
    ):
        raise RecoveryError('Invalid retry request.', code='invalid_request', status_code=400)
    conversation_id = data['conversation_id']
    record = _owned(run_id, user_id, conversation_id, authorize)
    request_digest = fingerprint({**data, 'held_run_id': held_run_id})
    submission = record.get('retry_submission') or {}
    if submission.get('submission_id') == data['submission_id']:
        if submission.get('fingerprint') != request_digest:
            raise RecoveryError('This retry submission changed.', code='recovery_changed')
        return _owned(submission['run_id'], user_id, conversation_id, authorize)
    if (
        record.get('status') != 'failed' or _live(record) or record.get('latest_attempt_run_id')
        or record.get('cancellation_requested_at') or (record.get('hold_delivery') and ended_code is None)
        or record.get('recovery_version') != data['expected_version']
    ):
        raise RecoveryError('The recovery state changed. Reload this run.', code='recovery_changed')
    if callable(confirm):
        confirm(record)
    held = _owned(held_run_id, user_id, conversation_id, authorize)
    if held.get('status') != 'failed' or held.get('turn_id') != record.get('turn_id') or not answer_held(held):
        raise RecoveryError('No answer of this turn is held.', code='recovery_changed')
    _held_lineage(record, held, user_id, conversation_id, authorize, through_deliveries=ended_code is not None)
    inherited = inherited_approval(record) if server_continuation is True else None
    if server_continuation is True and inherited is None:
        raise RecoveryError(
            'This attempt has no approval to continue under. Review it and retry if you want to.',
            code='approval_unavailable',
        )
    if ended_code is None:
        held, payloads, recovery = _prove_held_answer(held, authorize, validate)
    else:
        payloads, recovery = {}, {'reused_step_ids': []}

    authorize_now = read_now(authorize)
    checkpoint_store(record, authorize, authorize_write=authorize_now).fence(
        # An attempt that was refused before it started has no checkpoints of its own (from 1.0.413).
        allow_missing=bool(
            record.get('inherited_checkpoints') or record.get('continuation_source_checkpoints')
            or not record.get('started_at')
        ),
    )
    fence_publication(record, message_container)
    current = _owned(run_id, user_id, conversation_id, authorize_now)
    if current.get('_etag') != record.get('_etag'):
        raise RecoveryError('The recovery state changed. Reload this run.', code='recovery_changed')
    return _create_attempt(
        record, held, user_id, conversation_id, data, request_digest, authorize, payloads, recovery,
        server_continuation=server_continuation, inherited=inherited,
        hold_delivery={'held_run_id': held['id']}, scheduler_starts=scheduler_starts, ended_code=ended_code,
        **({
            # The same attempt each time this is tried for the record as it stands, so its fences are too.
            'child_id': f"run_{fingerprint([run_id, record.get('recovery_version')])[:32]}",
            'came_to': lambda child: _held_answer_fields(child, held, user_id, conversation_id, authorize, deadline_at),
            'fence_child': lambda child: _fence_ended(child, authorize, message_container),
        } if ended_code is not None else {}),
    )


def _fence_ended(record, authorize, message_container):
    """No worker of this attempt may write any more, and its reply is to be claimed before it is written."""
    checkpoint_store(record, authorize, authorize_write=read_now(authorize)).fence(allow_missing=True)
    fence_publication(record, message_container)


def _prove_held_answer(held, authorize, validate):
    """The holder, its saved steps as a retry's are proved, and what the attempt that runs inherits."""
    held = reconcile_checkpoints(held, authorize, _defer_inherited_validation=True)
    recovery = recovery_projection(held)
    if recovery.get('requires_confirmation') is not False:
        raise RecoveryError('The held answer cannot be delivered without confirmation.', code='confirmation_required')
    try:
        payloads = validate(held)
        if not isinstance(payloads, dict):
            raise CheckpointError('checkpoint_invalid')
        if set(payloads) != set(recovery['reused_step_ids']):
            raise CheckpointError('checkpoint_invalid')
        for step_id, payload in payloads.items():
            if (
                payload.get('step_id') != step_id or payload.get('binding') != held.get('execution_binding')
                or (payload.get('result') or {}).get('status') not in _retained_statuses(held)
            ):
                raise CheckpointError('checkpoint_invalid')
        # The held answer's own saved check is what the new attempt delivers: without it the
        # attempt would write the answer again, which is not the hold's end.
        store = checkpoint_store(held, authorize)
        for step in _execution_steps(held):
            if (
                step.get('status') == 'failed'
                and (step.get('failure') or {}).get('code') == ANSWER_STATES_GAP_CODE
                and store.load_completeness(step['step_id'], binding=held.get('execution_binding')) is None
            ):
                raise CheckpointError('checkpoint_unavailable')
    except CheckpointError as exc:
        if exc.code == 'checkpoint_storage_unavailable':
            raise RecoveryError(exc.failure['message'], code=exc.code, status_code=503) from exc
        raise RecoveryError(exc.failure['message'], code=exc.code) from exc
    except (ValueError, PermissionError) as exc:
        raise RecoveryError(build_failure('context_unavailable')['message']) from exc
    return held, payloads, recovery


def runs_plan_of(record, other):
    """Whether this attempt runs the plan the other ran: the same steps, and the same step answers."""
    plan, other_plan = record.get('plan') or {}, other.get('plan') or {}
    return (
        effective_plan(plan) == effective_plan(other_plan)
        and plan.get('final_response') == other_plan.get('final_response')
    )


def settle_held_answer(run_id, user_id, conversation_id, *, held_run_id, authorize, deadline_at, message_container):
    """Save the answer an attempt held as what this ended attempt came to (from 1.0.413).

    ``run_id`` is the turn's last attempt, which failed, is followed by nothing and was to run the
    holder's plan. It has no reply of its own yet, so the answer changes no message that exists. The steps the holder completed
    and its answer, as it was retained when it was held, become this attempt's. Only its publication
    is left, which is saved as pending: the caller makes it. One that was not made is found by the
    scheduler, or for a workflow's task by the next pass over it. Nothing here runs a step or asks a
    model.

    The reply keeps the time the answer was held, which is where the turn's reply already stands. The
    page and the history a later turn reads place a reply by its time, so an answer given late stands
    with its own question and not after a newer one. It names the last attempt that has a reply as the one
    it was tried again after (``replaces_run_id``), which is how every reader leaves that reply out.

    Returns the record as saved, or None when there is no answer to settle.
    """
    record = _owned(run_id, user_id, conversation_id, authorize)
    held = record if held_run_id == run_id else _owned(held_run_id, user_id, conversation_id, authorize)
    if (
        record.get('status') != 'failed' or _live(record) or record.get('latest_attempt_run_id')
        or record.get('cancellation_requested_at')
    ):
        return None
    fields = _held_answer_fields(record, held, user_id, conversation_id, authorize, deadline_at)
    if fields is None:
        return None
    _fence_ended(record, authorize, message_container)
    return _replace(record, fields)


def _held_answer_fields(record, held, user_id, conversation_id, authorize, deadline_at):
    """What an ended attempt of the holder's plan saves when the held answer is what it came to.

    ``record`` is the attempt as saved, or as it is about to be created (from 1.0.417). None when the
    holder has no retained answer, or the attempt is not one of its plan and turn. Only reads.
    """
    run_id = record['id']
    step, retained = held_result(held)
    if retained is None or held.get('turn_id') != record.get('turn_id') or not runs_plan_of(record, held):
        return None
    task = TaskResult.from_dict(retained['task_result'])
    report = {
        **(step.get('task_completeness') or {}),
        'gather_again': GATHER_AGAIN_DELIVERED, 'gather_again_skipped': GATHER_AGAIN_HOLD_ENDED,
        **({'delivered_with_gaps': True} if retained.get('delivered_with_gaps') is True else {}),
    }
    answered = {
        **{key: value for key, value in step.items() if key != 'held_result'},
        'run_id': run_id, 'status': 'partial' if task.status == 'partial' else 'completed',
        'summary': 'Prepared the response from available information.', 'error': None, 'failure': None,
        'task_completeness': report,
        # Its result is saved, but no checkpoint of the step: a retry has nothing to reuse here.
        'checkpoint_available': False,
        **({'charts_left_out': retained['charts_left_out']} if retained.get('charts_left_out') else {}),
    }
    steps = [
        answered if row.get('step_id') == step['step_id'] else deepcopy(row) for row in _execution_steps(held)
    ]
    states = {row['step_id']: row.get('status') for row in steps}
    enabled = [row for row in record['plan']['steps'] if row.get('enabled', True)]
    required = [row for row in enabled if not row.get('optional', False)] or enabled
    complete = all(states.get(row['step_id']) == 'completed' for row in required)
    replaced = record
    for _step in range(_HELD_LINEAGE_LIMIT):
        replaced = held if replaced.get('retry_of_run_id') == held['id'] else _owned(
            replaced.get('retry_of_run_id'), user_id, conversation_id, authorize,
        ) if replaced.get('retry_of_run_id') else held
        if replaced['id'] == held['id'] or replaced.get('assistant_message_created_at'):
            break
    # A step after the answer, as one that writes a file, did not run: the attempt says so.
    failure = build_failure('steps_after_answer_not_run')
    now = _now().isoformat()
    return {
        'server_continuation': False,
        **({} if complete else {'closed_for': record.get('closed_for') or CLOSED_NOT_FOLLOWED}),
        # It is the turn's last, for every reader and whoever asks again: also when it stays failed, for
        # a file still to make, or fails at its publication because a source can no longer be read.
        'server_continuation_ended_at': now, 'server_continuation_end_reason': OUTCOME_ANSWER_GIVEN,
        **({'replaces_run_id': replaced['id']} if replaced['id'] != run_id else {}),
        'assistant_message_created_at': (
            held.get('assistant_message_created_at') or held.get('completed_at') or now
        ),
        'status': 'completed' if complete else 'failed', 'outcome': 'completed' if complete else 'partial',
        'failure': None if complete else failure, 'failures': [] if complete else [failure],
        'error': None if complete else failure.get('message'),
        'started_at': record.get('started_at') or now, 'completed_at': now, 'execution_deadline_at': deadline_at,
        'checkpoint_version': held.get('checkpoint_version'), 'execution_binding': held.get('execution_binding'),
        **{key: deepcopy(held[key]) for key in ('binding_contract', 'execution_holdings') if key in held},
        'execution_steps': steps, 'pending_results': {}, 'final_response': None,
        'task_results': {**deepcopy(held.get('task_results') or {}), step['step_id']: task.to_dict()},
        'recovery_version': uuid.uuid4().hex, 'message_saved': False, 'finalization_status': 'pending',
    }


def _create_attempt(
    record, source, user_id, conversation_id, data, request_digest, authorize, payloads, recovery, *,
    server_continuation, inherited, use_available=False, continuation_plan=None, hold_delivery=None,
    scheduler_starts=False, ended_code=None, child_id=None, came_to=None, fence_child=None,
):
    """Save the attempt that follows ``record`` and mark ``record`` as followed by it.

    ``source`` is the attempt whose plan the new one runs and whose saved steps it inherits:
    ``record`` itself for a retry, or for the delivery of a held answer the earlier attempt that
    held it (``hold_delivery``; from 1.0.223). Either way the new attempt follows ``record``, so a
    turn's attempts stay one line.

    ``came_to(child)`` gives what an attempt that is created as ended came to, saved in the same write;
    ``fence_child(child)`` fences it before that (from 1.0.417).
    """
    run_id = record['id']
    child_id = child_id or f'run_{uuid.uuid4().hex}'
    prepared_at = _now().isoformat()
    # An attempt the server starts itself is approved when it is prepared and never waits for
    # anyone; one the person asked for waits for them to run it (from 1.0.50).
    child_status = 'approved' if server_continuation is True else 'awaiting_approval'
    child = run_store._strip_cosmos_metadata(deepcopy(source))
    for key in (
        'execution_steps', 'execution_lease', 'failure', 'failures', 'outcome',
        'assistant_message_id', 'cancellation_requested_at', 'cancellation_requested_by',
        # The time of an attempt's own message, and whether the server stopped following
        # that attempt (from 0.261.554). Inherited, they stamped every later attempt's
        # message with the first failure's time.
        'assistant_message_created_at', 'server_continuation_ended_at', 'server_continuation_end_reason',
        'replaces_run_id',
        # What was decided about that attempt, and how it was closed (from 1.0.413).
        'follow_claimed_until', 'turn_recorded_at', 'closed_for', 'start_refusal_code', 'scheduler_starts',
        'follow_tries', 'scheduler_not_before',
        'retry_submission', 'latest_attempt_run_id', 'recovery_blocked_code', 'message_saved',
        'edit_claim', 'edit_pending', 'edit_narrowing', 'terminal_publication', 'finalization_status',
        'inherited_checkpoints', 'chat_content_checked_output', 'chat_content_output_pending',
        'available_information_continuation', 'continuation_source_binding', 'continuation_source_checkpoints',
        # The planner's revision of a failed attempt's plan belongs to that attempt.
        'plan_revision',
        # A reused workflow proposal or hand-off keeps its decisions on the run that produced it.
        'workflow_proposal_decisions', 'workflow_handoff_decisions',
        # The delivery of a held answer is that attempt's own: a retry of it is a plain retry.
        'hold_delivery',
    ):
        child.pop(key, None)
    # The child starts with none of the parent's results or file admissions. Files belong to
    # the attempt that admitted them; the parent keeps its admission index for its own history
    # and cleanup.
    for key in (
        'execution_deadline_at', 'pending_results', 'task_results', 'outputs', 'result_outputs',
        'message', 'summary', 'final_response', 'delivery_facts', 'render_output_ids', 'deliverable_states',
        'completed_results',
        # Made for the parent's own answer; the child's answer has its own.
        'follow_through',
    ):
        child.pop(key, None)
    child.update({
        'id': child_id, 'run_id': child_id, 'status': child_status,
        'created_at': prepared_at, 'started_at': None, 'completed_at': None,
        'error': None, 'token_usage': {}, 'planning_token_usage': {},
        'artifacts': [], 'documents_touched': [], 'execution_steps': [],
        'retry_of_run_id': run_id, 'attempt_index': (record.get('attempt_index') or 1) + 1,
        'attempt_root_run_id': source.get('attempt_root_run_id') or source['id'],
        'recovery_version': uuid.uuid4().hex, 'edit_version': uuid.uuid4().hex,
        'retry_reused_step_ids': recovery['reused_step_ids'],
        'retry_scope': recovery.get('retry_scope', 'step'),
        'retry_confirmed_external_effects': bool(data.get('confirm_external_effects')),
        # Prepared by the server to follow a failed attempt, which it then starts itself.
        # Until it starts, readers still count the turn as going on (from 0.261.514).
        **({'server_continuation': True} if server_continuation is True else {}),
        # Prepared by the scheduler, which starts it when its own selection comes to it, behind the
        # runs that have waited longer (from 1.0.413).
        **({'scheduler_starts': True, 'updated_at': prepared_at} if scheduler_starts else {}),
        'inherited_checkpoints': {
            step_id: {
                'source_run_id': source['id'], 'payload_digest': fingerprint(payload),
                'provenance': deepcopy(payload['provenance']),
                'status': payload['result']['status'],
            } for step_id, payload in payloads.items()
        },
    })
    child['plan'] = deepcopy(continuation_plan if use_available else source['plan'])
    if hold_delivery is not None:
        # It delivers the answer ``source`` held, from that answer's saved check and the steps it
        # read: it runs no round of the gap loop, and checks nothing again (from 1.0.223).
        child.pop('gap_round', None)
        child['hold_delivery'] = deepcopy(hold_delivery)
        child['retry_scope'] = 'check'
    # The round of the gap loop this attempt runs (from 1.0.145; functions_gap_loop). The same
    # plan again runs the round its parent ran. Another plan runs none, unless it is the
    # planner's plan that gathers again for the gaps a held answer stated: it begins the next.
    revision = record.get('plan_revision') if isinstance(record.get('plan_revision'), dict) else {}
    if use_available:
        child.pop('gap_round', None)
        if (
            isinstance(revision.get('gap'), dict)
            and revision.get('plan_digest') == fingerprint(effective_plan(continuation_plan))
        ):
            child['gap_round'] = deepcopy(revision['gap'])
    # The size of the request that wrote each reused step's answer, which the reply's context
    # ring reads: this attempt does not make that request again (from 1.0.334).
    child['answer_context_fills'] = inherited_answer_context_fills(
        recovery['reused_step_ids'], source, record,
    )
    if isinstance(child.get('gap_round'), dict):
        # What each gather step of the parent returned, which a step this attempt reuses keeps.
        evidence = child['gap_round'].setdefault('evidence', {})
        for row in record.get('execution_steps') or ():
            if isinstance(row, dict) and isinstance(row.get('step_id'), str) and isinstance(row.get('gathered'), dict):
                evidence.setdefault(row['step_id'], deepcopy(row['gathered']))
    if use_available:
        child.update(
            available_information_continuation=True,
            continuation_source_binding=record['execution_binding'],
            continuation_source_checkpoints=deepcopy(child['inherited_checkpoints']),
        )
        child['inherited_checkpoints'] = {}
        child.pop('execution_binding', None)
        # Its own plan may name other agents and actions. The contract stays: the two are compared.
        child.pop('execution_holdings', None)
        child.pop('execution_initial_manifest', None)
        if child.get('generated_plan_admission') is not None:
            # The admission facts are read from the plan that runs. A plan written to follow
            # the failed attempt may hold other calculation steps than the approved one.
            child['generated_plan_admission'] = generated_plan_admission_stamp(child['plan'])
    child['plan'].update({'run_id': child_id, 'status': child_status, 'edit_version': child['edit_version']})
    for step in child['plan'].get('steps') or []:
        step['status'] = 'pending'
    # Who approves the attempt: the server, under the approval a person gave the turn, for an
    # attempt it starts itself; the person, when they run it, for every other.
    child['approval'] = (
        automatic_continuation_approval(child['plan'].get('approval'), inherited, prepared_at)
        if server_continuation is True else retry_approval(child['plan'].get('approval'))
    )
    child['plan']['approval'] = deepcopy(child['approval'])
    child['plan_summary'] = summarize_plan(child['plan'])
    child['execution_steps'] = _execution_steps(child)
    if ended_code is not None:
        child.update(_closed_unstarted(CLOSED_START_REFUSED, ended_code), updated_at=prepared_at)
        answered = came_to(child)
        if answered is None:
            raise RecoveryError('No answer of this turn is held.', code='recovery_changed')
        child.update(answered)
        fence_child(child)
    parent = run_store._strip_cosmos_metadata(deepcopy(record))
    parent.update({
        'latest_attempt_run_id': child_id, 'execution_lease': None,
        'retry_submission': {'submission_id': data['submission_id'], 'fingerprint': request_digest, 'run_id': child_id},
    })
    if parent.get('status') not in _TERMINAL:
        failure = build_failure('execution_expired')
        parent.update({
            'status': 'failed', 'outcome': 'failed', 'failure': failure,
            'failures': [failure], 'error': failure['message'], 'completed_at': _now().isoformat(),
        })
    try:
        run_store.cosmos_orchestration_runs_container.execute_item_batch(
            batch_operations=[
                ('replace', (run_id, parent), {'if_match_etag': record['_etag']}),
                ('create', (child,)),
            ], partition_key=conversation_id,
        )
    except Exception as exc:
        # An ambiguous response can be a committed batch. A repeated stable request
        # returns that same child, including after a process restart.
        latest = _owned(run_id, user_id, conversation_id, authorize)
        saved = latest.get('retry_submission') or {}
        if saved.get('submission_id') == data['submission_id'] and saved.get('fingerprint') == request_digest:
            return _owned(saved['run_id'], user_id, conversation_id, authorize)
        if latest.get('latest_attempt_run_id'):
            raise RecoveryError(
                'A newer attempt already exists.', code='recovery_changed',
                current_run_id=latest['latest_attempt_run_id'],
            ) from exc
        raise RecoveryError('Retry preparation could not be saved. Retry the same request.', status_code=503) from exc
    return _owned(child_id, user_id, conversation_id, authorize)


_HAND_BACK_TRIES = 4


def _as_last_again(parent, at):
    """An attempt as the turn's last one again, so the person's retry is offered on it.

    It is claimed in the same write (from 1.0.417): its reply is still to say so, a new question waits
    for that, and a worker that is lost before it leaves a decision that a later look finds.
    """
    returned = run_store._strip_cosmos_metadata(deepcopy(parent))
    returned.update({
        'latest_attempt_run_id': None, 'retry_submission': None, 'recovery_version': uuid.uuid4().hex,
        'updated_at': at, 'scheduler_not_before': None,
        'follow_claimed_until': (_now() + timedelta(seconds=run_store.FOLLOW_CLAIM_SECONDS)).isoformat(),
    })
    return returned


def return_unstarted_retry(run_id, user_id, conversation_id, *, authorize, reason=None):
    """Make the last attempt that ran its turn's last one again (from 1.0.417).

    ``run_id`` ended without having started, and nothing follows it. An attempt that never started
    offers no retry, and the one before it offers none while a newer one stands: the person would be
    left with neither. The two change in one write. The attempt that never started is kept, with why
    the turn ended, and still names the one it was prepared to follow.

    Returns the id of the attempt that has its retry back, also when an earlier write did that and its
    reply was lost, or None when there is nothing to return. Raises while it cannot be saved: a
    ``RecoveryError`` with status 503 when the records kept changing, and what storage raised.
    """
    for _ in range(_HAND_BACK_TRIES):
        record = _owned(run_id, user_id, conversation_id, authorize)
        if (
            record.get('status') != 'failed' or record.get('started_at') or record.get('latest_attempt_run_id')
            or record.get('cancellation_requested_at')
        ):
            return None
        current = record
        for _step in range(_HELD_LINEAGE_LIMIT):
            if not _valid_id(current.get('retry_of_run_id')):
                return None
            parent = _owned(current['retry_of_run_id'], user_id, conversation_id, authorize)
            if parent.get('turn_id') != record.get('turn_id'):
                return None
            if (
                parent.get('started_at') and not parent.get('latest_attempt_run_id')
                and record.get('server_continuation_ended_at')
            ):
                return parent['id']
            if parent.get('latest_attempt_run_id') != current['id']:
                return None
            current = parent
            if parent.get('started_at'):
                break
        else:
            return None
        now = _now().isoformat()
        ended = {
            **run_store._strip_cosmos_metadata(deepcopy(record)), 'server_continuation_ended_at': now,
            'updated_at': now, **({'server_continuation_end_reason': reason} if isinstance(reason, str) else {}),
        }
        try:
            run_store.cosmos_orchestration_runs_container.execute_item_batch(
                batch_operations=[
                    ('replace', (current['id'], _as_last_again(current, now)), {'if_match_etag': current['_etag']}),
                    ('replace', (run_id, ended), {'if_match_etag': record['_etag']}),
                ], partition_key=conversation_id,
            )
        except (exceptions.CosmosAccessConditionFailedError, exceptions.CosmosBatchOperationError):
            continue
        return current['id']
    raise RecoveryError('The retry could not be given back. Try again.', code='recovery_changed', status_code=503)


def hand_back_server_continuation(run_id, user_id, conversation_id, *, authorize):
    """Give an attempt the server prepared, and could not start, to the person (from 1.0.50).

    It becomes what a retry the person asks for is: saved, not started, and waiting for them to
    run it. The server's approval goes with the mark that the server is about to start it, so
    nothing reads the attempt as approved until the person runs it and is recorded as its
    approver. An attempt that has started, or that is no longer the server's to start, is left
    as it is.

    Returns what happened: ``released``, ``not_pending`` or ``busy``.
    """
    for _ in range(_HAND_BACK_TRIES):
        record = _owned(run_id, user_id, conversation_id, authorize)
        if (
            record.get('server_continuation') is not True or record.get('started_at')
            or record.get('completed_at') or record.get('status') not in ('approved', 'awaiting_approval')
            or not isinstance(record.get('plan'), dict)
        ):
            return 'not_pending'
        plan = deepcopy(record['plan'])
        plan.update(status='awaiting_approval', approval=retry_approval(plan.get('approval')))
        try:
            _replace(record, {
                'server_continuation': False, 'status': 'awaiting_approval', 'plan': plan,
                'plan_summary': summarize_plan(plan), 'approval': deepcopy(plan['approval']),
            })
        except exceptions.CosmosAccessConditionFailedError:
            continue
        return 'released'
    return 'busy'


def _closed_unstarted(closed_for, refusal_code=None):
    """What an attempt the server prepared saves when it ends without having started."""
    now = _now().isoformat()
    return {
        'server_continuation': False, 'status': 'failed', 'outcome': 'failed',
        'failure': build_failure('context_unavailable'), 'completed_at': now,
        # What follows it is open from this write on (functions_orchestration_runs.follow_left_open), so
        # a worker that is lost here, or cannot save what it decides, is not the turn's end (from 1.0.417).
        'follow_claimed_until': now,
        # It never started and is not tried again; why it was refused (from 1.0.413).
        'closed_for': closed_for,
        **({'start_refusal_code': refusal_code} if isinstance(refusal_code, str) else {}),
    }


def close_server_continuation(
    run_id, user_id, conversation_id, *, authorize, refusal_code=None, closed_for=CLOSED_START_REFUSED,
    return_retry=False,
):
    """End an attempt the server prepared and execution admission refused to run (from 1.0.61).

    Admission refuses an attempt whose saved context no longer matches it with a code that
    says to create a new plan. Running it again is refused the same way, so it is not the
    person's to start: handed back, it waited for an approval no page asked for, and the page
    that followed the turn showed it working for 50 minutes (run 17, TRE-10). It ends here as
    a failed attempt that never started, with the failure a person can act on, so every
    reader sees the turn end. An attempt that has started, or that is no longer the server's
    to start, is left as it is.

    ``closed_for`` is why it ended. With ``return_retry`` the attempt it was to follow is, in the same
    write, the turn's last one again, so the person's retry is offered on it (from 1.0.413). The
    closed attempt is kept and still names the one it was prepared to follow.

    Returns what happened: ``closed``, ``not_pending`` or ``busy``.
    """
    for _ in range(_HAND_BACK_TRIES):
        record = _owned(run_id, user_id, conversation_id, authorize)
        if (
            record.get('server_continuation') is not True or record.get('started_at')
            or record.get('completed_at') or record.get('status') not in ('approved', 'awaiting_approval')
        ):
            return 'not_pending'
        ended = _closed_unstarted(closed_for, refusal_code)
        try:
            if return_retry:
                parent = _owned(record['retry_of_run_id'], user_id, conversation_id, authorize)
                if parent.get('latest_attempt_run_id') != run_id:
                    return 'not_pending'
                returned = _as_last_again(parent, ended['completed_at'])
                closed = {
                    **run_store._strip_cosmos_metadata(deepcopy(record)), **ended, 'updated_at': ended['completed_at'],
                    # Decided here: the attempt before it is the turn's last one again.
                    'server_continuation_ended_at': ended['completed_at'], 'server_continuation_end_reason': closed_for,
                }
                run_store.cosmos_orchestration_runs_container.execute_item_batch(
                    batch_operations=[
                        ('replace', (parent['id'], returned), {'if_match_etag': parent['_etag']}),
                        ('replace', (run_id, closed), {'if_match_etag': record['_etag']}),
                    ], partition_key=conversation_id,
                )
            else:
                _replace(record, ended)
        except (exceptions.CosmosAccessConditionFailedError, exceptions.CosmosBatchOperationError):
            continue
        return 'closed'
    return 'busy'


def checked_run_binding(record, context, plan, settings, *, stage):
    """``check_run_binding``, with a refusal recorded."""
    try:
        return check_run_binding(record, context, plan, settings, stage=stage)
    except CheckpointError as exc:
        log_binding_parts(record, context, plan, settings, 'changed', changes=getattr(exc, 'holding_changes', None))
        raise


def log_binding_parts(record, context, plan, settings, outcome, *, changes=None):
    """Record each part of a run's binding when it is saved and when it is found changed.

    Comparing the two lines for one run names every part that changed, also those that do not end
    a run. ``changes`` names the kinds of what it held that did (from 1.0.423).
    """
    actions = getattr(context, 'action_catalog', None) or []
    log_event(
        '[ORCHESTRATION_RUNS] Execution binding parts.',
        extra={
            **workflow_log_context(run_id=record.get('id'), conversation_id=record.get('conversation_id')),
            'stage': 'execution_binding', 'binding_outcome': outcome,
            **({'validation_issue_codes': ','.join(f"{item['kind']}_{item['change']}" for item in changes)} if changes else {}),
            **context_binding_parts(context, plan, settings),
            # Counts only. Role-gated actions are outside the binding; their count shows
            # whether this context was offered any.
            'action_count': len(actions),
            'role_gated_action_count': len(actions) - len(bound_action_catalog(context)),
            'agent_count': len(getattr(context, 'agent_catalog', None) or []),
        },
    )


class ExecutionCheckpoints:
    def __init__(self, record, context, settings, lease):
        self.record = record
        self.context = context
        self.settings = settings
        self.lease = lease
        claim_id = getattr(lease, 'claim_id', None)
        self.continuing = bool(
            claim_id and (record.get('continuation_submission') or {}).get('claim_id') == claim_id
        )
        if record.get('execution_deadline_at'):
            context.execution_deadline_at = record['execution_deadline_at']
        context.binding_contract = record_binding_contract(record)
        self.binding = context_binding(context, record['plan'], settings)
        self.store = checkpoint_store(
            record, lease.confirmed, token=lease.token, claim_id=claim_id, authorize_write=lease.read,
        )
        self.reused = validate_resume(
            record, context, settings, lease.authorized, allow_waiting=self.continuing,
        ) if record.get('retry_of_run_id') or record.get('execution_binding') else {}
        self.records = _execution_steps(record)
        self.terminal_results = {
            row['step_id']: build_step_result(
                status=row['status'], failure=safe_failure(row.get('failure') or build_failure('step_failed')),
                **({'task_result': TaskResult.from_dict(row['task_result'])}
                   if row.get('task_result') is not None and row['status'] == 'failed' else {}),
            ) | ({'task_completeness': deepcopy(row['task_completeness'])} if row.get('task_completeness') else {})
            for row in self.records
            if self.continuing and row['step_id'] not in self.reused and row.get('status') in ('failed', 'cancelled')
        }

    def initialize(self):
        log_binding_parts(self.record, self.context, self.record['plan'], self.settings, 'saved')
        self.lease.initialize_checkpoint_state({
            'checkpoint_version': CHECKPOINT_VERSION, 'execution_binding': self.binding,
            'execution_steps': deepcopy(self.records), 'attempt_index': self.record.get('attempt_index') or 1,
            'execution_initial_manifest': context_state(self.context)['execution_manifest'],
            'execution_deadline_at': self.context.execution_deadline_at,
            **self._bound_to(),
        })
        self.store.initialize()

    def _bound_to(self):
        """What the binding was made from that can change later, saved with it (from 1.0.423)."""
        if self.context.binding_contract != BINDING_CONTRACT:
            return {}
        return {
            'binding_contract': BINDING_CONTRACT,
            'execution_holdings': run_holdings(self.context, self.record['plan'], self.settings),
        }

    def before_step(self, step):
        self.lease.confirmed()
        revalidate = getattr(self.context, 'revalidate_conversation_context', None)
        if callable(revalidate):
            revalidate()
        value = self.reused.get(step['step_id'])
        if value:
            if value['input_fingerprint'] != step_input_fingerprint(
                step, self.context, self.binding, settings=self.settings,
            ):
                raise CheckpointError('recovery_changed')
            _validate_payload_sources(value, self.context, self.settings, self.record['user_id'])
        return value

    def previous_terminal_result(self, step):
        self.lease.confirmed()
        result = deepcopy(self.terminal_results.get(step['step_id']))
        if result and result.get('task_result') is not None:
            validate_task_diagnostics(step, self.context, result['task_result'])
        return result

    def begin_step(self, step, input_fingerprint):
        self.lease.confirmed()
        self.store.commit_input(
            step, self.context, input_fingerprint=input_fingerprint, binding=self.binding,
        )

    def save_step(self, record):
        self.store.save_step(record)
        self.records = [row for row in self.records if row['step_id'] != record['step_id']] + [deepcopy(record)]
        current = self.lease.read()
        task_results = deepcopy(current.get('task_results', {}))
        pending_results = deepcopy(current.get('pending_results', {}))
        if type(task_results) is not dict or type(pending_results) is not dict:
            raise CheckpointError('checkpoint_invalid')
        step_id = record['step_id']
        task = record.get('task_result') if record['status'] in ('completed', 'partial', 'waiting') else None
        if task is not None:
            parsed = TaskResult.from_dict(task)
            if parsed.producer.step_id != step_id:
                raise CheckpointError('checkpoint_invalid')
            task_results[step_id] = parsed.to_dict()
        else:
            task_results.pop(step_id, None)
        if record['status'] == 'waiting' and record.get('wait'):
            pending_results[step_id] = deepcopy(record['wait'])
        else:
            pending_results.pop(step_id, None)
        self.lease.update({
            'execution_steps': self.records, 'task_results': task_results,
            'pending_results': pending_results, 'execution_deadline_at': self.context.execution_deadline_at,
        })

    def commit(self, step, result, input_fingerprint, *, reused=None):
        self.lease.confirmed()
        if reused and self.store.has_manifest(step['step_id']):
            existing = self.store.load(step['step_id'])
            if fingerprint(existing) != fingerprint(reused):
                raise CheckpointError('recovery_changed')
            return
        versions = (reused or {}).get('artifact_versions') or {}
        self.store.commit(
            step, result, self.context, input_fingerprint=input_fingerprint, binding=self.binding,
            provenance=(reused or {}).get('provenance'),
            artifact_versions=versions,
        )


def conversation_cleanup_failure_context(error, conversation_id, *, stage, run_id=None):
    """Retain safe cleanup diagnostics without provider text or raw identifiers."""
    context = {
        **workflow_log_context(conversation_id=conversation_id, run_id=run_id),
        'stage': stage,
        'error_type': type(error).__name__,
    }
    if isinstance(error, (
        RecoveryError, CheckpointError, PlanRevisionError, OutputError,
        AnalysisWorkUnitConflictError, WorkflowResultIntegrityError, ResultUnavailableError,
    )):
        code = getattr(error, 'code', None)
        if isinstance(code, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,79}', code):
            context['failure_code'] = code
    status_code = getattr(error, 'status_code', None)
    if type(status_code) is int and 400 <= status_code <= 599:
        context['status_code'] = status_code
    return context


@contextmanager
def _conversation_cleanup_stage(conversation_id, *, stage, run_id=None):
    try:
        yield
    except Exception as error:
        log_event(
            '[ORCHESTRATION_RUNS] Conversation cleanup stage failed.',
            extra=conversation_cleanup_failure_context(
                error, conversation_id, stage=stage, run_id=run_id,
            ),
            level=logging.ERROR, exceptionTraceback=False,
        )
        raise


def cleanup_conversation_checkpoints(
    conversation_id, user_id, authorize, *, message_container=None, conversation_container=None,
    analysis_cleanup=None, analysis_fence=None, output_cleanup, retain_committed=False,
):
    """Fence and enroll owned output cleanup before removing retained payloads.

    ``output_cleanup`` enrolls one run's generated files for deletion. The caller supplies it
    (the orchestration bootstrap builds it), so this module does not import the bootstrap.
    """
    if not callable(authorize) or authorize() is False:
        raise RecoveryError(code='not_found', status_code=404)
    if conversation_container is not None:
        with _conversation_cleanup_stage(conversation_id, stage='conversation_fence'):
            for _ in range(8):
                conversation = conversation_container.read_item(item=conversation_id, partition_key=conversation_id)
                if conversation.get('user_id') != user_id:
                    raise RecoveryError(code='not_found', status_code=404)
                replacement = run_store._strip_cosmos_metadata(conversation)
                replacement['orchestration_deleted'] = True
                try:
                    conversation_container.replace_item(
                        item=conversation_id, body=replacement, etag=conversation['_etag'],
                        match_condition=MatchConditions.IfNotModified,
                    )
                    break
                except exceptions.CosmosAccessConditionFailedError:
                    continue
            else:
                raise CheckpointError()
    with _conversation_cleanup_stage(conversation_id, stage='run_discovery'):
        rows = list(run_store.cosmos_orchestration_runs_container.query_items(
            query='SELECT * FROM c WHERE c.conversation_id = @conversation_id AND c.user_id = @user_id',
            parameters=[{'name': '@conversation_id', 'value': conversation_id}, {'name': '@user_id', 'value': user_id}],
            partition_key=conversation_id,
        ))
    visited = set()
    cleanup_runs = []
    for row in rows:
        if row['id'] in visited:
            continue
        visited.add(row['id'])
        if not run_store._is_run_record(row) or row.get('user_id') != user_id:
            continue
        with _conversation_cleanup_stage(conversation_id, stage='run_fence', run_id=row['id']):
            for _ in range(8):
                if authorize() is False:
                    raise RecoveryError(code='not_found', status_code=404)
                current = read_revision_run(row['id'], user_id, conversation_id, allow_legacy=True)
                updates = {
                    'checkpoints_deleted': True, 'execution_lease': None,
                    'recovery_blocked_code': 'context_unavailable',
                }
                intent = None
                if not is_legacy_plan(current.get('plan')):
                    intent = build_output_cleanup_intent(current, retain_committed=retain_committed)
                    if intent['output_ids'] and not callable(output_cleanup):
                        raise RecoveryError(
                            'Generated-file cleanup is unavailable. The conversation was not deleted.',
                            code='output_cleanup_required', status_code=503,
                        )
                    updates['output_cleanup'] = intent
                elif current.get('render_output_ids') or 'output_cleanup' in current:
                    raise CheckpointError('checkpoint_invalid')
                store = None
                if type(current.get('checkpoint_version')) is int and current['checkpoint_version'] == CHECKPOINT_VERSION:
                    store = checkpoint_store(current, authorize)
                    # A lost parent acknowledgment must already have genuine deletion proof.
                    store.fence(deleted=True, allow_missing=True)
                elif intent is not None and intent['output_ids']:
                    raise CheckpointError('checkpoint_invalid')
                fence_publication(current, message_container)
                try:
                    current = _replace(current, updates)
                    break
                except exceptions.CosmosAccessConditionFailedError:
                    continue
            else:
                raise CheckpointError()
            if current.get('latest_attempt_run_id') and current['latest_attempt_run_id'] not in visited:
                rows.append(read_revision_run(
                    current['latest_attempt_run_id'], user_id, conversation_id, allow_legacy=True,
                ))
        cleanup_runs.append((current, store))

    for index, (current, store) in enumerate(cleanup_runs):
        intent = None if is_legacy_plan(current.get('plan')) else current.get('output_cleanup')
        if intent is None or not intent['output_ids']:
            continue
        with _conversation_cleanup_stage(conversation_id, stage='output_enrollment', run_id=current['id']):
            # Output services initialize in the caller's function, after every deletion fence and
            # intent is durable.
            enrolled = output_cleanup(current['id'])
            expected = {
                'run_id': current['id'], 'enrollment_status': 'completed',
                'output_count': len(intent['output_ids']), 'retain_committed': intent['retain_committed'],
            }
            if (
                type(enrolled) is not dict or enrolled != expected
                or type(enrolled.get('output_count')) is not int
                or type(enrolled.get('retain_committed')) is not bool
            ):
                raise RecoveryError(
                    'Generated-file cleanup could not be confirmed.',
                    code='output_cleanup_unconfirmed', status_code=503,
                )
            confirmed = read_revision_run(current['id'], user_id, conversation_id)
            if (
                confirmed.get('checkpoints_deleted') is not True
                or build_output_cleanup_intent(
                    confirmed, retain_committed=intent['retain_committed'],
                ) != {**intent, 'state': 'completed'}
            ):
                raise RecoveryError(
                    'Generated-file cleanup could not be confirmed.',
                    code='output_cleanup_unconfirmed', status_code=503,
                )
        cleanup_runs[index] = (confirmed, store)

    # Enroll every owned run before any source-cleanup failure can stop this sweep.
    for current, store in cleanup_runs:
        with _conversation_cleanup_stage(conversation_id, stage='retained_result_cleanup', run_id=current['id']):
            if authorize() is False:
                raise RecoveryError(code='not_found', status_code=404)
            if _retained_producer_steps(current):
                if analysis_cleanup is None:
                    # Every current-plan step can persist a private result, not just Analyze.
                    from functions_workflow_result_store import (
                        delete_orchestration_analysis_results,
                        fence_orchestration_analysis_result,
                    )
                    analysis_cleanup = delete_orchestration_analysis_results
                    analysis_fence = analysis_fence or fence_orchestration_analysis_result
                if analysis_fence is not None:
                    for step in _retained_producer_steps(current):
                        analysis_fence(user_id, conversation_id, current['id'], step['step_id'])
                if authorize() is False:
                    raise RecoveryError(code='not_found', status_code=404)
                analysis_cleanup(user_id, conversation_id, current['id'])
        if store is not None:
            with _conversation_cleanup_stage(conversation_id, stage='checkpoint_payload_cleanup', run_id=current['id']):
                store.delete_payloads()
    # The record of each turn goes with the conversation. Loaded here: it is the last step,
    # after every fence, and nothing above depends on it.
    from functions_orchestration_turn_ledger import delete_turn_ledgers

    delete_turn_ledgers(run_store.cosmos_orchestration_runs_container, conversation_id, user_id, rows)
