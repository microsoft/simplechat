# functions_orchestration_attempt_inputs.py
"""The authorized inputs an orchestration attempt is planned, checked and run with.

Version: 1.0.413
Implemented in: 1.0.413

The conversation a run belongs to, its saved history, the caller's identity, the ledger of the
conversation's earlier runs, and the proof that a failed attempt's saved work may be used again
(``_validate_retry_context``). Each is read and authorized now, never taken from the saved run.

Moved here from ``route_backend_orchestration`` so that every driver of a run reads them the same
way: a request, the scheduler and a workflow's task (functions_orchestration_attempt_follow).
"""

import logging
import uuid
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps

from azure.core.exceptions import AzureError
from azure.cosmos import exceptions
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import g, has_request_context, session

import config
from agent_execution_context import capture_execution_identity, current_workflow_identity
from content_screening.contracts import DocumentHeldError, ScreeningError
from functions_appinsights import log_event, workflow_log_context
from functions_authentication import get_current_user_info
from functions_chat_content_checks import check_chat_content, CHECK_METADATA, orchestration_input_text
from functions_chat_content_review import (
    checked_history_messages, patch_chat_message_metadata, record_blocked_chat_attempt,
)
from functions_chat_retry import set_retry_attempt_state
from functions_conversation_references import ConversationReferenceError
from functions_document_usage import record_document_usage, USE_KIND_SELECTED
from functions_message_deletion import is_soft_deleted_message
from functions_orchestration_capability_allowlist import CapabilityResolutionError
from functions_orchestration_checkpoint_errors import CheckpointError
from functions_orchestration_checkpoints import fingerprint
from functions_orchestration_confirmation import Confirmation
from functions_orchestration_context import (
    authorize_conversation_source_access, build_capability_request_context as _capability_request_context,
    build_conversation_snapshot, build_elicitation_user_request, build_run_ledger, CatalogResolutionError,
    collect_answered_questions, ConversationContextError, effective_source_scopes, ElicitationContextError,
    HISTORY_MAX_MESSAGES, history_message_limit, HISTORY_SCAN_LIMIT, message_source_scope,
    normalize_history_message, resolve_action_catalog, resolve_agent_catalog,
    resolve_conversation_source_messages, resolve_elicitation_references, source_scope_record,
    source_scope_summary, typed_by_person, validate_conversation_snapshot,
)
from functions_orchestration_executor import RunContext
from functions_orchestration_external_configuration_contracts import ExternalConfigurationServiceError
from functions_orchestration_external_identity_errors import ExternalIdentityServiceError
from functions_orchestration_memory import (
    load_orchestration_memory, OrchestrationMemoryError, validate_memory_context,
)
from functions_orchestration_model_failures import model_limit_failure, model_limit_stop
from functions_orchestration_model_routing import answer_selection, validate_auto_bindings
from functions_orchestration_models import resolve_orchestration_model
from functions_orchestration_output_store import OutputError, OutputStorageError
from functions_orchestration_plan_editing import revision_allowed_urls
from functions_orchestration_plan_revisions import claim_plan_run, PlanRevisionError
from functions_orchestration_planner_client import PlannerError
from functions_orchestration_planning import mark_planning_run_started, PLANNING_METADATA, planning_question_id
from functions_orchestration_recovery import ExecutionLease, RecoveryError, validate_resume
from functions_orchestration_registry import resolve_available_capability_ids
from functions_orchestration_result_contracts import ResultContractError
from functions_orchestration_runs import get_orchestration_run, list_conversation_runs
from functions_orchestration_schema import (
    apply_plan_edits, LEGACY_PLAN_CODE, LEGACY_PLAN_MESSAGE, LegacyPlanError, plan_contract_version,
    PLAN_STATUS_COMPLETED, PLAN_STATUS_RUNNING, PlanValidationError,
)
from functions_orchestration_services import (
    admitted_result_aliases, composition_profiles, describe_result_aliases,
)
from functions_orchestration_workflow_context import (
    refresh_workflow_planning_privacy, workflow_planning_configured, workflow_planning_option,
    workflow_run_options,
)
from functions_public_workspaces import resolve_public_chat_workspace_ids
from functions_saved_analysis import (
    analysis_result_contexts, load_saved_analysis, sanitize_saved_analysis_messages,
)
from functions_settings import get_settings
from public_chat_scope_state import current_public_chat_scope
from public_source_policy import current_public_source_policy


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _text(value, limit=None):
    if value is None:
        return ''
    value = str(value).strip()
    return value[:limit].rstrip() if limit and len(value) > limit else value


def _orchestration_services(user_id, conversation_id, *, settings=None):
    # Bind initialized application resources only at an authorized request boundary;
    # importing this route must not initialize artifact transport owners.
    from functions_orchestration_bootstrap import build_orchestration_services

    return build_orchestration_services(user_id, conversation_id, settings=settings)


def _result_alias_facts(conversation_id, user_id):
    """The reader a plan edit or revision uses to describe the earlier results it holds."""
    def facts(aliases):
        try:
            return describe_result_aliases(
                aliases, list_conversation_runs(conversation_id, user_id, limit=50, strict=True),
            )
        except Exception:
            # Planning goes on with the aliases alone, as it did before 0.261.553.
            return None

    return facts


def _plan_result_options(record, user_id, settings):
    services = _orchestration_services(user_id, record['conversation_id'], settings=settings)
    return {
        'result_alias_resolver': lambda current: admitted_result_aliases(current, services.results),
        'export_catalog': services.export_catalog(),
        'composition_profiles': composition_profiles(),
        'document_transform_candidate_reader': services.document_transform_candidate_reader,
        'selected_source_context_reader': services.selected_source_context_reader,
        **services.capability_request_bindings(),
    }


def _visible_question(message):
    metadata = message.get('metadata') if isinstance(message.get('metadata'), dict) else {}
    return (
        message.get('role') == 'user'
        and not metadata.get('masked') and not metadata.get('masked_ranges')
        and not is_soft_deleted_message(message)
        and (metadata.get('thread_info') or {}).get('active_thread') is not False
    )


def _conversation_source_scopes(conversation_id, user_id, *, exclude_message_id=None):
    """The conversation's visible questions with their saved metadata, newest first.

    Each holds the source scope its turn stated, cleared or continued (from 1.0.193). Read from
    the owned partition after the conversation is authorized; hidden questions supply nothing.
    """
    _authorize_context_conversation(conversation_id, user_id)
    messages = config.cosmos_messages_container.query_items(
        query=(
            'SELECT c.id, c.conversation_id, c.role, c.timestamp, c.metadata FROM c '
            'WHERE c.conversation_id = @conversation_id AND c.role = "user" '
            'ORDER BY c.timestamp DESC'
        ),
        parameters=[{'name': '@conversation_id', 'value': conversation_id}],
        partition_key=conversation_id,
    )
    return [
        message for message in messages
        if message.get('id') != exclude_message_id and _visible_question(message)
    ]


def _source_scope_summaries(conversation_id, user_id, scope_messages=None):
    """Each visible question's scope as the ledger names it: by reference, never by ids."""
    if scope_messages is None:
        try:
            scope_messages = _conversation_source_scopes(conversation_id, user_id)
        except AzureError as exc:
            log_event(
                '[ORCHESTRATION] Could not read the conversation\'s source scopes; the ledger names none.',
                level=logging.WARNING, extra={'error_type': type(exc).__name__},
            )
            return {}
    effective = effective_source_scopes(scope_messages)
    summaries = {}
    for message in scope_messages:
        record = message_source_scope(message)
        if record is not None:
            summaries[message['id']] = source_scope_summary(
                record, effective.get(message['id']), message_id=message['id'],
            )
    return summaries


def _run_source_messages(runs, conversation_id):
    """The questions and answers of these runs, with the metadata that says whether each is shown."""
    source_ids = list({
        run[key] for run in runs for key in ('user_message_id', 'assistant_message_id')
        if isinstance(run.get(key), str) and run[key]
    })
    return list(config.cosmos_messages_container.query_items(
        query=(
            'SELECT c.id, c.conversation_id, c.role, c.metadata FROM c WHERE c.conversation_id = @conversation_id '
            'AND ARRAY_CONTAINS(@message_ids, c.id)'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': conversation_id},
            {'name': '@message_ids', 'value': source_ids},
        ],
        partition_key=conversation_id,
    )) if source_ids else []


def _visible_source_ids(sources):
    """The ids of the messages still shown whole: not masked, deleted or on another thread."""
    visible = set()
    for source in sources:
        metadata = source.get('metadata') or {}
        thread = (metadata.get('thread_info') or {}) if isinstance(metadata, dict) else None
        if (
            source.get('role') in ('user', 'assistant')
            and isinstance(metadata, dict) and isinstance(thread, dict)
            and not metadata.get('masked') and not metadata.get('masked_ranges')
            and not metadata.get('is_generated_chat_artifact')
            and not is_soft_deleted_message(source)
            and (metadata.get('saved_analysis') or {}).get('available') is not False
            and thread.get('active_thread') is not False
        ):
            visible.add(source['id'])
    return visible


def _load_ledger(conversation_id, user_id, settings, *, message_ids=None, scope_messages=None):
    """Earlier runs in this conversation, summarised for the planner.

    A ledger that cannot be read is not a reason to refuse to plan; it only means this turn
    plans without knowing what earlier turns found, which is the behaviour before the ledger
    existed rather than a failure.
    """
    if not conversation_id:
        return build_run_ledger([], settings=settings)
    try:
        limit = int(settings.get('chat_orchestration_ledger_max_runs', 10))
    except (TypeError, ValueError):
        limit = 10
    if limit <= 0:
        return build_run_ledger([], settings=settings)
    try:
        runs = list_conversation_runs(conversation_id, user_id, limit=min(limit, 50))
    except Exception as exc:
        log_event(
            "[ORCHESTRATION] Could not read the run ledger; planning without it.",
            extra={'conversation_id': conversation_id, 'exception_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return build_run_ledger([], settings=settings)
    # A derived intent or clarification can repeat redacted text even when the message
    # snapshot excludes it. Omit the whole ledger entry when its source turn is hidden.
    _authorize_context_conversation(conversation_id, user_id)
    try:
        sources = _run_source_messages(runs, conversation_id)
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION] Could not revalidate earlier run context; omitting the ledger.',
            level=logging.WARNING, extra={'error_type': type(exc).__name__},
        )
        return {'runs': [], 'answered_questions': [], 'truncated': True}
    sources = sanitize_saved_analysis_messages(sources, user_id)
    inherited_contexts = _remember_analysis_history_contexts(sources)
    visible = _visible_source_ids(sources)
    runs = [
        run for run in runs
        if run.get('user_message_id') in visible
        and (not run.get('assistant_message_id') or run['assistant_message_id'] in visible)
        and (message_ids is None or run.get('user_message_id') in message_ids)
    ]
    safe_runs = []
    for run in runs:
        try:
            contexts = run.get('analysis_result_contexts') or (
                run.get('conversation_context') or {}
            ).get('analysis_result_contexts') or []
            for context in contexts:
                load_saved_analysis(user_id, context)
                if context not in inherited_contexts:
                    inherited_contexts.append(context)
            safe_runs.append(run)
        except (PermissionError, ValueError, LookupError, AzureError):
            continue
    ledger = build_run_ledger(
        safe_runs, settings=settings, answered_questions=collect_answered_questions(safe_runs),
        source_scopes=_source_scope_summaries(conversation_id, user_id, scope_messages),
        # A turn whose plan was refused has no run; its question, visible, holds the failure
        # (from 1.0.200).
        planning_questions=[
            question for question in scope_messages or ()
            if message_ids is None or question.get('id') in message_ids
        ],
    )
    if inherited_contexts:
        ledger['analysis_result_contexts'] = inherited_contexts
        if has_request_context():
            prior = list(getattr(g, 'orchestration_analysis_result_contexts', []) or [])
            g.orchestration_analysis_result_contexts = prior + [item for item in inherited_contexts if item not in prior]
    return ledger


def _remember_analysis_history_contexts(messages):
    contexts = []
    for message in messages:
        if ((message.get('metadata') or {}).get('saved_analysis') or {}).get('available') is False:
            continue
        for context in analysis_result_contexts(message):
            if context not in contexts:
                contexts.append(context)
    if has_request_context() and contexts:
        prior = list(getattr(g, 'orchestration_analysis_result_contexts', []) or [])
        g.orchestration_analysis_result_contexts = prior + [item for item in contexts if item not in prior]
    return contexts


# The conversations a hand-over's proof or a planner's decision has confirmed, by conversation
# and user, while one runs (``_confirming_conversation_reads``; from 1.0.165).
_CONVERSATION_CONFIRMATIONS = ContextVar('orchestration_conversation_confirmations', default=None)


def _confirming_conversation_reads(function):
    """Within the call, each check of the conversation that only reads accepts a confirmation.

    A proof of retained work and a planner's context build each authorize the conversation
    in every helper they call: the saved snapshot, the ledger, each checkpoint the proof reads.
    Within one such call each authorization is a ``Confirmation`` of the last
    ``CONFIRMATION_SECONDS`` (functions_orchestration_confirmation), so the conversation is
    read once an interval, not once a helper. Nothing outside the call is changed.
    """
    @wraps(function)
    def confirming(*args, **kwargs):
        if _CONVERSATION_CONFIRMATIONS.get() is not None:
            return function(*args, **kwargs)
        token = _CONVERSATION_CONFIRMATIONS.set({})
        try:
            return function(*args, **kwargs)
        finally:
            _CONVERSATION_CONFIRMATIONS.reset(token)
    return confirming


def _authorize_context_conversation(conversation_id, user_id):
    confirmations = _CONVERSATION_CONFIRMATIONS.get()
    if confirmations is None:
        return _read_context_conversation(conversation_id, user_id)
    key = conversation_id, user_id
    confirmation = confirmations.get(key)
    if confirmation is None:
        confirmation = confirmations[key] = Confirmation(
            lambda: _read_context_conversation(conversation_id, user_id),
        )
    return confirmation()


def _read_context_conversation(conversation_id, user_id):
    try:
        conversation = config.cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id
        )
    except CosmosResourceNotFoundError:
        raise ConversationContextError('That conversation could not be opened.') from None
    if conversation.get('user_id') != user_id or conversation.get('orchestration_deleted'):
        raise ConversationContextError('That conversation could not be opened.')
    authorize_conversation_source_access(conversation, user_id)
    return conversation


WORKFLOW_REPLAY_RUN_MANAGED_CODE = 'workflow_replay_run_managed'


def _plan_replay():
    """The saved-plan replay module, imported on first use like the proposal decisions module."""
    import functions_workflow_plan_replay

    return functions_workflow_plan_replay


def _is_workflow_replay_run(record):
    """A saved-workflow plan replay is started, retried and cancelled only by its workflow run."""
    return isinstance(record, dict) and bool(record.get('workflow_replay'))


def _workflow_replay_run_message():
    return _plan_replay().REFUSAL_MESSAGES[WORKFLOW_REPLAY_RUN_MANAGED_CODE]


def _workflow_replay_run_payload():
    return {'error': _workflow_replay_run_message(), 'code': WORKFLOW_REPLAY_RUN_MANAGED_CODE}


def _load_conversation_snapshot(
    conversation_id, user_id, settings, *, turn_id=None, before_message_id=None
):
    """Read history from the owned partition, never from the browser's loaded page."""
    _authorize_context_conversation(conversation_id, user_id)
    parameters = [{'name': '@conversation_id', 'value': conversation_id}]
    before_clause = ''
    if before_message_id:
        try:
            before = config.cosmos_messages_container.read_item(
                item=before_message_id, partition_key=conversation_id
            )
        except CosmosResourceNotFoundError:
            raise ConversationContextError('This request needs a new plan.') from None
        if (
            before.get('conversation_id') != conversation_id
            or before.get('role') != 'user'
            or not before.get('timestamp')
        ):
            raise ConversationContextError('This request needs a new plan.')
        before_clause = ' AND c.timestamp < @before_timestamp'
        parameters.append({'name': '@before_timestamp', 'value': before['timestamp']})

    limit = history_message_limit(settings)
    if not limit:
        return build_conversation_snapshot([], settings)
    scan_limit = min(HISTORY_SCAN_LIMIT, limit * 2 + 1)
    messages = list(config.cosmos_messages_container.query_items(
        query=(
            f'SELECT TOP {scan_limit} * FROM c '
            'WHERE c.conversation_id = @conversation_id '
            'AND c.role IN ("user", "assistant") '
            'AND (NOT IS_DEFINED(c.metadata.masked) OR c.metadata.masked != true) '
            'AND (NOT IS_DEFINED(c.metadata.is_generated_chat_artifact) '
            'OR c.metadata.is_generated_chat_artifact != true) '
            'AND (NOT IS_DEFINED(c.metadata.thread_info.active_thread) '
            'OR c.metadata.thread_info.active_thread != false)'
            f'{before_clause} ORDER BY c.timestamp DESC'
        ),
        parameters=parameters,
        partition_key=conversation_id,
    ))
    messages = checked_history_messages(messages, for_model=True)
    messages = sanitize_saved_analysis_messages(messages, user_id)
    snapshot = build_conversation_snapshot(
        messages, settings, turn_id=turn_id, truncated=len(messages) >= scan_limit
    )
    selected_ids = {message['id'] for message in snapshot.get('messages') or []}
    contexts = _remember_analysis_history_contexts([
        message for message in messages if message.get('id') in selected_ids
    ])
    if contexts:
        snapshot['analysis_result_contexts'] = contexts
    return snapshot


def _validate_saved_conversation_context(snapshot, conversation_id, user_id, *, full_message_ids=None):
    _authorize_context_conversation(conversation_id, user_id)
    entries = snapshot.get('messages') if isinstance(snapshot, dict) else None
    if not isinstance(entries, list) or len(entries) > HISTORY_MAX_MESSAGES:
        raise ConversationContextError('This request needs a new plan.')
    message_ids = [
        entry['id'] for entry in entries
        if isinstance(entry, dict) and isinstance(entry.get('id'), str) and entry['id']
    ]
    if len(message_ids) != len(entries) or len(set(message_ids)) != len(message_ids):
        raise ConversationContextError('This request needs a new plan.')
    messages = list(config.cosmos_messages_container.query_items(
        query=(
            'SELECT * FROM c WHERE c.conversation_id = @conversation_id '
            'AND ARRAY_CONTAINS(@message_ids, c.id)'
        ),
        parameters=[
            {'name': '@conversation_id', 'value': conversation_id},
            {'name': '@message_ids', 'value': message_ids},
        ],
        partition_key=conversation_id,
    )) if message_ids else []
    messages = checked_history_messages(messages, for_model=True)
    messages = sanitize_saved_analysis_messages(messages, user_id)
    contexts = snapshot.get('analysis_result_contexts') or []
    for context in contexts:
        load_saved_analysis(user_id, context)
    validated = validate_conversation_snapshot(
        {key: value for key, value in snapshot.items() if key != 'analysis_result_contexts'},
        messages,
    )
    current_contexts = _remember_analysis_history_contexts(messages)
    if contexts or current_contexts:
        validated['analysis_result_contexts'] = contexts + [item for item in current_contexts if item not in contexts]
    if full_message_ids is not None:
        return resolve_conversation_source_messages(validated, messages, full_message_ids)
    return validated


def _messages_the_person_typed(conversation_id, user_id):
    """The reader the planner's rule on addresses uses for the person's earlier messages (1.0.268)."""
    def read(message_ids):
        return [
            message['content']
            for message in _answers_as_they_stand(message_ids, conversation_id, user_id, typed_only=True)
        ]

    return read


def _answers_as_they_stand(message_ids, conversation_id, user_id, *, typed_only=False):
    """These answers with their current text, wherever each is in the conversation (from 1.0.262).

    With ``typed_only`` they are user messages instead, and only those this person typed (1.0.268).

    The checks are the history's own: a message that is masked, removed, blocked, replaced or
    that cannot be read is not returned, and masked parts are taken out of one that is. Nothing
    here ends a turn: an answer that cannot be checked is one the plan is not told to read.
    """
    if not message_ids:
        return []

    def unreadable(exc):
        facts = {**workflow_log_context(conversation_id=conversation_id), 'error_type': type(exc).__name__}
        if typed_only:
            log_event(
                '[ORCHESTRATION] Could not check an earlier message; nothing in the plan is taken from it.',
                level=logging.WARNING, extra={**facts, 'stage': 'person_messages'},
            )
            return
        log_event(
            '[ORCHESTRATION] Could not check an answer the request acts on; no plan is held to it.',
            level=logging.WARNING, extra={**facts, 'stage': 'acts_on_answers'},
        )

    try:
        _authorize_context_conversation(conversation_id, user_id)
        saved = list(config.cosmos_messages_container.query_items(
            query=(
                'SELECT * FROM c WHERE c.conversation_id = @conversation_id '
                'AND ARRAY_CONTAINS(@message_ids, c.id)'
            ),
            parameters=[
                {'name': '@conversation_id', 'value': conversation_id},
                {'name': '@message_ids', 'value': message_ids},
            ],
            partition_key=conversation_id,
        ))
    except Exception as exc:
        unreadable(exc)
        return []
    current = []
    for message in saved:
        if typed_only and not typed_by_person(message, user_id):
            continue
        try:
            checked = checked_history_messages([message], for_model=True)
            for item in sanitize_saved_analysis_messages(checked, user_id):
                shown = normalize_history_message(item)
                if shown is not None:
                    current.append(shown)
        except Exception as exc:
            # One answer that cannot be checked never hides another.
            unreadable(exc)
    return current


def _conversation_context_for_run(record, user_id, settings):
    conversation_id = record['conversation_id']
    _authorize_context_conversation(conversation_id, user_id)
    if history_message_limit(settings) == 0 and (record.get('conversation_context') or {}).get('messages'):
        raise ConversationContextError('Conversation history is disabled. Create a new request without prior content.')
    for context in record.get('analysis_result_contexts') or []:
        load_saved_analysis(user_id, context)
    if record.get('user_message_id'):
        try:
            current = config.cosmos_messages_container.read_item(
                item=record['user_message_id'], partition_key=conversation_id
            )
        except CosmosResourceNotFoundError:
            raise ConversationContextError('This request needs a new plan.') from None
        normalized = normalize_history_message(current)
        if (
            not normalized
            or normalized['role'] != 'user'
            or current.get('conversation_id') != conversation_id
            or (
                record.get('user_message_fingerprint')
                and normalized['fingerprint'] != record['user_message_fingerprint']
            )
            or (
                not record.get('user_message_fingerprint')
                and normalized['content'] != record.get('user_message')
            )
        ):
            raise ConversationContextError('This request needs a new plan.')
    if 'conversation_context' in record:
        return _validate_saved_conversation_context(
            record['conversation_context'], conversation_id, user_id
        )
    if not record.get('user_message_id'):
        raise ConversationContextError('This older request needs a new plan.')
    return _load_conversation_snapshot(
        conversation_id, user_id, settings, before_message_id=record['user_message_id']
    )


def _request_identity(user_id=None, seeded_agent=None, conversation_id=None):
    """Capture the request-scoped identity a run needs, before any thread starts.

    ``execute_plan`` runs on a worker thread with no Flask request context: no ``g``, no
    ``session``, no ``current_app``. An adapter that reached for ``session`` there would
    raise, and one that quietly defaulted instead would be worse -- ``user_roles`` gates the
    ``UrlAccessUser`` and ``DeepResearchUser`` app roles, so guessing it would either deny a
    permitted user or, far worse, admit one who is not.

    So the values are read here, on the request thread, and carried explicitly on the run
    context. Roles come from the session the same way the classic chat route reads them,
    which keeps one source of truth for what a role claim looks like.

    A workflow's task has no session. It runs under the principal its worker bound for this
    ``conversation_id``, and that principal's roles are the ones used (from 1.0.413). A caller
    with neither has no roles.
    """
    principal = current_workflow_identity(user_id, conversation_id) if conversation_id else None
    if principal is not None:
        return {
            'user_email': _text(principal.email) or None,
            'user_roles': list(principal.roles),
            'user_enable_agents': True,
        }
    try:
        info = get_current_user_info() or {}
    except Exception:
        info = {}
    try:
        roles = (session.get('user') or {}).get('roles', [])
    except Exception:
        # No session to read (an unusual transport, or a torn-down context). Absent roles
        # must read as "no roles", never as "unknown, allow anyway".
        roles = []

    # The classic /chats composer toolbar button stores its Model-vs-Agent dropdown state
    # in user_settings.settings.enable_agents. The V2 interface has no such toggle, and
    # orchestration is a V2-only feature whose agent availability is governed by Semantic
    # Kernel, the orchestration capability allowlist, and the user's accessible catalog.
    return {
        'user_email': _text(info.get('email')) or None,
        'user_roles': list(roles) if isinstance(roles, (list, tuple, set)) else [],
        'user_enable_agents': True,
    }


def _save_message(conversation_id, role, content, metadata=None, extra=None, message_id=None, persist=None):
    """Write one message, returning its id.

    ``extra`` carries the citation fields an assistant message needs. They are top-level
    rather than nested in metadata because that is where every existing reader looks for
    them -- the renderer, the citation lookup and the used-document tracking alike.
    """
    message_id = message_id or f"{role}_{uuid.uuid4().hex}"
    document = {
        'id': message_id,
        'conversation_id': conversation_id,
        'role': role,
        'content': content or '',
        'timestamp': _now_iso(),
    }
    if isinstance(extra, dict):
        document.update(extra)
    if metadata:
        document['metadata'] = metadata

    try:
        if persist:
            persist(document)
        else:
            config.cosmos_messages_container.upsert_item(document)
    except Exception as exc:
        log_event(
            '[ORCHESTRATION] Could not save a message.',
            extra={'message_role': role, 'exception_type': type(exc).__name__},
            level=logging.ERROR,
        )
        return None
    return message_id


def _validate_turn_memory_context(turn_context, user_id, conversation_id):
    validate_memory_context(
        _authorize_context_conversation(conversation_id, user_id), user_id,
        turn_context.get('memory_audience'), turn_context.get('memory_scope'),
    )


def _with_source_scope(workspace_search, record):
    """Save a turn's source scope where the composer restores the chat's chips from."""
    workspace_search = dict(workspace_search or {})
    workspace_search['source_scope'] = deepcopy(record)
    selection = ((record.get('request') or {}) if record.get('state') == 'stated' else {}).get(
        'document_source_selection'
    )
    if selection is not None:
        workspace_search['document_source_selection'] = deepcopy(selection)
    else:
        workspace_search.pop('document_source_selection', None)
    return workspace_search


def _record_turn_sources(conversation, scope_record, message_id):
    """Index the documents this question named as its sources, once they are saved on it."""
    scope_record = scope_record if isinstance(scope_record, dict) else {}
    if scope_record.get('state') != 'stated':
        return
    selection = (scope_record.get('request') or {}).get('document_source_selection') or {}
    document_ids = [
        source.get('id') for source in selection.get('sources') or []
        if isinstance(source, dict) and source.get('kind') == 'document'
    ]
    record_document_usage(conversation, document_ids, USE_KIND_SELECTED, message_id=message_id)
    if document_ids:
        from functions_saved_blocks import attach_selected_blocks

        attach_selected_blocks(
            conversation, conversation.get('user_id'), None, message_id=message_id, selected_document_ids=document_ids,
        )


def _save_turn_message(
    conversation_id, user_id, turn_id, message, previous=None, prompt_selection=None,
    content_check=None, image_references=None, planning=None, source_scope=None,
):
    """A stable ID makes retries and revised plans reuse their original user message.

    Returns the message id, its fingerprint and its saved source scope record (None for a
    question saved before records). ``source_scope`` is written on a new question, and replaces
    the record of an existing one when a form answer stated its sources.
    """
    conversation = _authorize_context_conversation(conversation_id, user_id)
    message_id = (previous or {}).get('user_message_id') or (
        planning_question_id(conversation_id, turn_id)
    )

    def validate(stored):
        normalized = normalize_history_message(stored)
        if (
            not normalized or normalized['role'] != 'user'
            or stored.get('conversation_id') != conversation_id
            or normalized['content'] != message
            or (
                (previous or {}).get('user_message_fingerprint')
                and normalized['fingerprint'] != previous['user_message_fingerprint']
            )
        ):
            raise ConversationContextError('This turn changed. Submit a new request.')
        return normalized

    try:
        stored = config.cosmos_messages_container.read_item(
            item=message_id, partition_key=conversation_id
        )
    except CosmosResourceNotFoundError:
        stored = None
    if stored is not None:
        normalized = validate(stored)
        saved_scope = message_source_scope(stored)
        replace_scope = source_scope is not None and source_scope != saved_scope
        if content_check or image_references or replace_scope:
            metadata = stored.setdefault("metadata", {})
            if content_check:
                metadata[CHECK_METADATA] = deepcopy(content_check)
            if image_references:
                metadata['image_references'] = deepcopy(image_references)
            if replace_scope:
                metadata['workspace_search'] = _with_source_scope(metadata.get('workspace_search'), source_scope)
                saved_scope = source_scope
            patch_chat_message_metadata(
                config.cosmos_messages_container, stored,
                fields=(CHECK_METADATA, 'image_references', 'workspace_search'),
            )
            if replace_scope:
                _record_turn_sources(conversation, saved_scope, message_id)
        return message_id, normalized['fingerprint'], saved_scope
    # The flat turn id is what ties a reloaded thread back to its run: the live card stamps
    # the same field on its optimistic bubble, and a message fetched from the server has
    # nothing to match against without it. It belongs on every orchestrated question, not
    # only the ones that happened to carry a saved prompt.
    metadata = {
        'orchestration': {'turn_id': turn_id},
        'orchestration_turn_id': turn_id,
        'workspace_search': _with_source_scope({
            'public_workspace_selection': (current_public_chat_scope(user_id) or {}).get('selection'),
            'public_source_policy': current_public_source_policy(user_id),
        }, source_scope or source_scope_record('none')),
    }
    if prompt_selection:
        metadata['prompt_selection'] = prompt_selection
    if content_check:
        metadata[CHECK_METADATA] = deepcopy(content_check)
    if image_references:
        metadata['image_references'] = deepcopy(image_references)
    if planning is not None:
        metadata[PLANNING_METADATA] = deepcopy(planning)

    def create_question(document):
        try:
            config.cosmos_messages_container.create_item(document)
        except exceptions.CosmosResourceExistsError:
            validate(config.cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id))

    saved = _save_message(
        conversation_id, 'user', message,
        metadata=metadata,
        message_id=message_id,
        persist=create_question,
    )
    if not saved:
        raise ConversationContextError('The user message could not be saved.')
    stored = config.cosmos_messages_container.read_item(item=saved, partition_key=conversation_id)
    saved_scope = message_source_scope(stored)
    _record_turn_sources(conversation, saved_scope, saved)
    return saved, validate(stored)['fingerprint'], saved_scope


def _validate_checkpoint_artifacts(artifacts, conversation_id, user_id):
    _authorize_context_conversation(conversation_id, user_id)
    for artifact in artifacts:
        artifact_id = artifact.get('artifact_message_id') if isinstance(artifact, dict) else None
        if not artifact_id:
            return False
        try:
            message = config.cosmos_messages_container.read_item(item=artifact_id, partition_key=conversation_id)
        except CosmosResourceNotFoundError:
            return False
        metadata = message.get('metadata') or {}
        if (
            message.get('conversation_id') != conversation_id or metadata.get('masked')
            or metadata.get('deleted') or message.get('deleted')
            or message.get('user_id', user_id) != user_id
        ):
            return False
        expires = artifact.get('expires_at') or metadata.get('expires_at')
        if expires:
            try:
                if datetime.fromisoformat(expires.replace('Z', '+00:00')) <= datetime.now(timezone.utc):
                    return False
            except (ValueError, TypeError):
                return False
    return True


def _checkpoint_artifact_versions(artifacts, conversation_id, user_id):
    if not _validate_checkpoint_artifacts(artifacts, conversation_id, user_id):
        raise CheckpointError('context_unavailable')
    return {
        artifact['artifact_message_id']: fingerprint(config.cosmos_messages_container.read_item(
            item=artifact['artifact_message_id'], partition_key=conversation_id,
        ))
        for artifact in artifacts
    }


def _revision_workflow_planning(outcome):
    """The workflow context an automatic revision was planned from, to store beside its plan.

    The per-user limit may have been counted again while planning, and the next attempt's checks
    read the stored context (from 1.0.377). Empty when the turn has none.
    """
    return workflow_planning_option((outcome.get('turn_context') or {}).get('workflow_planning'))


def _current_workflow_planning(record, user_id, settings, conversation_id=None):
    """The turn's stored workflow planning context, with its privacy read again now.

    None when both workflow capabilities are off or the turn has no such context, so the run's
    capability context is exactly what it was before workflow proposals existed. A conversation
    that became shared since planning makes both workflow capabilities unavailable.
    """
    stored = record.get('workflow_planning')
    if not workflow_planning_configured(settings) or not isinstance(stored, dict):
        return None
    conversation = _authorize_context_conversation(conversation_id or record['conversation_id'], user_id)
    return refresh_workflow_planning_privacy(stored, conversation, user_id)


@_confirming_conversation_reads
def _validate_retry_context(record, user_id, settings, *, preparing=False):
    """Rebuild the same authorized execution inputs without invoking a model."""
    conversation_id = record['conversation_id']
    contract_version = plan_contract_version(record['plan'])
    snapshot = _conversation_context_for_run(record, user_id, settings)
    services = _orchestration_services(user_id, conversation_id, settings=settings)
    seeds = record.get('seeds') or {}
    resolve_elicitation_references(seeds.get('elicitation_references') or [], user_id, conversation_id, settings=settings)
    identity = _request_identity(user_id, seeded_agent=seeds.get('agent'), conversation_id=conversation_id)
    agents = resolve_agent_catalog(
        user_id, seeds=seeds, settings=settings, user_groups=seeds.get('active_group_ids') or None,
    ) if identity.get('user_enable_agents', True) else []
    actions = resolve_action_catalog(
        user_id, seeds=seeds, settings=settings, user_groups=seeds.get('active_group_ids') or None,
        user_roles=identity.get('user_roles') or [],
    )
    allowed_urls = revision_allowed_urls(record)
    workflow_planning = _current_workflow_planning(record, user_id, settings, conversation_id)
    required = {step['capability_id'] for step in record['plan'].get('steps') or [] if step.get('enabled', True)}
    available = set(resolve_available_capability_ids(
        settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'), candidate_ids=required,
        request_context=_capability_request_context(
            user_id, identity, record.get('user_message'), agents, actions, allowed_user_urls=allowed_urls,
            **workflow_planning_option(workflow_planning),
            **services.capability_request_bindings(),
        ),
        contract_version=contract_version, export_catalog=services.export_catalog(),
    ))
    if required - available:
        raise CheckpointError('context_unavailable')
    _validate_turn_memory_context(record, user_id, conversation_id)
    memory = load_orchestration_memory(
        user_id, _authorize_context_conversation(conversation_id, user_id),
        build_elicitation_user_request(record.get('resolved_message') or record.get('user_message'), record.get('answered_questions')),
        settings=settings, seeds=seeds, expected_audience=record.get('memory_audience'),
        conversation_context=snapshot,
    )
    validate_auto_bindings(
        record['plan'], seeds, settings,
        lambda selected, current: resolve_orchestration_model(current, user_id=user_id, seeds=selected, identity_context=identity),
    )
    model = resolve_orchestration_model(
        settings, user_id=user_id, seeds=answer_selection(record['plan'], seeds), identity_context=identity,
    )
    def read_conversation_for_public_chat(requested_conversation_id):
        if requested_conversation_id != conversation_id:
            raise PermissionError("That conversation is not available.")
        return _authorize_context_conversation(requested_conversation_id, user_id)

    try:
        principal = capture_execution_identity(user_id, conversation_id)
        context = RunContext(
            run_id=record['id'], plan_id=record['plan'].get('plan_id'),
            conversation_id=conversation_id, user_id=user_id,
            attempt_index=record.get('attempt_index') or 1,
            attempt_root_run_id=record.get('attempt_root_run_id') or record['id'],
            signed_in_session=getattr(principal, 'bridge', None) is not None,
            plan_contract_version=contract_version,
            user_message=record.get('user_message'), user_message_id=record.get('user_message_id'),
            answered_questions=record.get('answered_questions') or [],
            elicitation_references=seeds.get('elicitation_references') or [],
            selected_document_ids=seeds.get('document_ids') or [],
            seeds=seeds,
            original_seeds=record.get('original_seeds') or {},
            resolved_message=record.get('resolved_message') or record.get('user_message'),
            # A workflow's task is bound to its own search words (from 1.0.413: without them no
            # next attempt of a task matched the binding it was saved with).
            web_search_request=record.get('web_search_request'),
            request_resolution=record.get('request_resolution'),
            conversation_context=snapshot, context_message_ids=(record.get('request_resolution') or {}).get('message_ids'),
            analysis_result_contexts=record.get('analysis_result_contexts'),
            allowed_user_urls=allowed_urls, memory_context=memory, doc_scope=seeds.get('doc_scope') or 'all',
            tags=seeds.get('tags') or None, document_filter_mode=seeds.get('document_filter_mode') or None,
            active_group_ids=seeds.get('active_group_ids') or None,
            active_group_id=(seeds.get('active_group_ids') or [None])[0],
            active_public_workspace_id=(seeds.get('active_public_workspace_ids') or [None])[0],
            active_public_workspace_ids=seeds.get('active_public_workspace_ids') or None,
            agent_catalog=agents, action_catalog=actions, user_enable_agents=identity.get('user_enable_agents', True),
            user_roles=identity.get('user_roles'), user_email=identity.get('user_email'),
            gpt_model=model.deployment, model_context={
                'model_id': model.model_id, 'endpoint_id': model.endpoint_id,
                'provider': model.provider, 'model_deployment': model.deployment,
            },
            agent_execution_identity=principal,
            # The turn's zone on every turn, as execution gives it (from 1.0.6).
            **workflow_run_options(workflow_planning, record.get('time_zone')),
        )
        context.resolve_public_chat_workspace_ids = resolve_public_chat_workspace_ids
        context.read_conversation_for_public_chat = read_conversation_for_public_chat
        context.validate_checkpoint_artifacts = lambda artifacts: _validate_checkpoint_artifacts(artifacts, conversation_id, user_id)
        context.checkpoint_artifact_versions = lambda artifacts: _checkpoint_artifact_versions(artifacts, conversation_id, user_id)
        context.result_service = services.results
        context.result_aliases = admitted_result_aliases(record, services.results)
        context.external_source_admission = services.external_source_admission
        context.external_source_preflight = services.external_source_preflight
        context.capture_external_source_configuration = services.capture_external_source_configuration
        context.export_catalog = services.export_catalog()
        context.composition_profiles = composition_profiles()
        context.native_bridge_for_step = services.native_bridge_for_step
        context.rendering_service = services.rendering
        return validate_resume(
            record, context, settings,
            lambda: _authorize_context_conversation(conversation_id, user_id),
            source_run_id=record['id'] if preparing else None,
        )
    finally:
        model.close()


def _plan_edit_error(exc):
    if isinstance(exc, LegacyPlanError) or (
        isinstance(exc, RecoveryError) and exc.code == LEGACY_PLAN_CODE
    ):
        payload = {'error': LEGACY_PLAN_MESSAGE, 'code': LEGACY_PLAN_CODE}
        log_event(
            '[ORCHESTRATION] A saved legacy plan was refused.',
            level=logging.INFO, extra={'error_type': type(exc).__name__, 'code': LEGACY_PLAN_CODE},
        )
        return payload, 409
    if isinstance(exc, PlanRevisionError):
        payload = {'error': exc.message, 'code': exc.code}
        if exc.current_run_id:
            payload['current_run_id'] = exc.current_run_id
        status = exc.status_code
    elif isinstance(exc, ConversationReferenceError):
        payload = {'error': exc.public_message, 'code': exc.code}
        status = exc.status_code
    elif isinstance(exc, OrchestrationMemoryError):
        payload = {'error': exc.message, 'code': exc.code}
        status = 409 if exc.code in ('memory_audience_changed', 'memory_scope_unavailable') else 503
    elif isinstance(exc, ElicitationContextError):
        payload = {'error': 'The answers were not valid.', 'code': 'invalid_request', 'details': [exc.message]}
        if exc.field:
            payload['field_errors'] = {exc.field: exc.message}
        status = 400
    elif isinstance(exc, ConversationContextError):
        payload = {
            'error': 'Conversation context changed or is unavailable. Create a new plan.',
            'code': 'plan_changed',
        }
        status = 409
    elif isinstance(exc, PlannerError) and model_limit_failure(exc) is not None:
        limited = model_limit_stop(exc, get_settings(), 'Your previous plan is unchanged: the change was not planned')
        payload = {'error': limited['message'], 'code': limited['code'], **limited['limit']}
        status = 429
    elif isinstance(exc, PlannerError):
        payload = {
            'error': 'The requested change could not be planned. Your previous plan is unchanged. Please retry.',
            'code': 'unavailable',
        }
        status = 503
    elif isinstance(exc, CatalogResolutionError):
        payload = {'error': exc.message, 'code': exc.code}
        status = 409 if exc.code == 'selected_agent_unavailable' else 503
    elif isinstance(exc, CapabilityResolutionError):
        payload = {
            'error': 'Available capabilities could not be loaded. Your previous plan is unchanged. Please retry.',
            'code': 'capability_context_unavailable',
        }
        status = 503
    elif isinstance(exc, (
        ExternalIdentityServiceError, ExternalConfigurationServiceError, ScreeningError,
    )) and not isinstance(exc, DocumentHeldError):
        payload = {
            'error': 'Current source access could not be verified. Your previous plan is unchanged. Please retry.',
            'code': 'source_access_unavailable',
        }
        status = 503
    elif isinstance(exc, (PlanValidationError, ResultContractError, PermissionError, DocumentHeldError, OutputError)):
        payload = {
            'error': 'Saved inputs or access changed. Review or recreate the plan.',
            'code': 'plan_changed',
        }
        status = 409
    else:
        payload = {
            'error': 'The plan change could not be confirmed. Reload the plan or retry to recover its saved state.',
            'code': 'unavailable',
        }
        status = 503
    log_event(
        '[ORCHESTRATION] Plan editor request could not be completed.',
        level=logging.WARNING, extra={'error_type': type(exc).__name__, 'code': payload['code']},
    )
    return payload, status


class AttemptRefused(Exception):
    """An attempt the server does not start: what its caller is told, and the HTTP status for it."""

    def __init__(self, payload, status):
        super().__init__(payload.get('code') or payload.get('error'))
        self.payload = payload
        self.status = status
        self.code = payload.get('code')


@dataclass(frozen=True)
class AdmittedAttempt:
    """A saved plan whose inputs, access and operations were just proved, ready to be claimed."""

    record: dict
    snapshot: dict
    identity: dict
    execution_identity: object
    services: object


@dataclass(frozen=True)
class PreparedAttempt:
    """A claimed attempt: its ``execution``, or the ``frames`` it already ended with."""

    execution: object = None
    frames: tuple = ()


def _admit_attempt(data, user_id, settings):
    """Prove a saved plan may run now, for whoever runs it. Raises ``AttemptRefused``.

    One admission boundary for a plan a person runs, a plan the server starts and the attempt
    that follows a failed one. It reads the caller's identity and needs no HTTP request.
    """
    if not isinstance(data, dict) or 'plan' in data:
        raise AttemptRefused({'error': 'Run the saved plan by its ID, not a submitted plan.'}, 400)
    run_id = _text(data.get('run_id'))
    conversation_id = _text(data.get('conversation_id'))
    if not run_id:
        raise AttemptRefused({'error': 'A run id is required.'}, 400)

    try:
        record = get_orchestration_run(run_id, user_id, conversation_id=conversation_id, strict=True)
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] Execution admission could not read the saved plan.',
            level=logging.ERROR, extra={'run_id': run_id, 'error_type': type(exc).__name__},
        )
        raise AttemptRefused({'error': 'The saved plan is unavailable. Please retry.'}, 503)
    if not record:
        # Ownership is enforced inside the store, so a run belonging to somebody else is
        # indistinguishable from one that does not exist. That is the intent.
        raise AttemptRefused({'error': 'Run not found.'}, 404)
    if _is_workflow_replay_run(record):
        # Never run a frozen replay with this session's roles; its workflow run drives it.
        raise AttemptRefused(_workflow_replay_run_payload(), 409)

    plan = record.get('plan') or {}
    try:
        contract_version = plan_contract_version(plan)
    except PlanValidationError as exc:
        raise AttemptRefused(*_plan_edit_error(exc)) from exc
    if record.get('started_at') or record.get('status') in (PLAN_STATUS_RUNNING, PLAN_STATUS_COMPLETED):
        raise AttemptRefused({'error': 'This plan has already been run.', 'code': 'already_run'}, 409)

    conversation_id = conversation_id or _text(record.get('conversation_id'))
    try:
        snapshot = _conversation_context_for_run(record, user_id, settings)
        services = _orchestration_services(
            user_id, conversation_id or record['conversation_id'], settings=settings,
        )
        existing_results = admitted_result_aliases(record, services.results)
        workflow_planning = _current_workflow_planning(record, user_id, settings, conversation_id)
        if record.get('retry_of_run_id'):
            if data.get('edits'):
                raise CheckpointError('recovery_changed')
            _validate_retry_context(record, user_id, settings)
    except CheckpointError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] Execution resume refused changed recovery state.',
            level=logging.WARNING, extra={
                **workflow_log_context(
                    run_id=run_id, conversation_id=conversation_id,
                    turn_id=record.get('turn_id'),
                ),
                'stage': exc.stage or 'execution_resume',
                'validation_code': exc.code, 'validation_rule': exc.validation_rule,
                'producer_capability_id': exc.producer_capability_id,
            },
        )
        # The checkpoint's own code says which of those it was (from 1.0.61): the server ends
        # an attempt of its own that can never pass, and hands back one that can.
        raise AttemptRefused({
            'error': 'Saved progress or access changed. Create a new plan.', 'code': 'recovery_unavailable',
            'reason_code': exc.code,
        }, 409)
    except ConversationContextError as exc:
        # Which message of the plan's saved conversation is not what it was, by what
        # happened to it and whose it is. Not logged before 0.261.514.
        log_event(
            '[ORCHESTRATION_RUNS] Execution admission refused a changed conversation.',
            level=logging.WARNING, extra={
                **workflow_log_context(
                    run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id'),
                ),
                'stage': 'execution_admission', 'validation_code': 'plan_changed',
                'validation_rule': getattr(exc, 'reason', None),
                'message_role': getattr(exc, 'role', None),
                'attempt_index': record.get('attempt_index') or 1,
            },
        )
        raise AttemptRefused({
            'error': 'Conversation context changed or is unavailable. Create a new plan.',
            'code': 'plan_changed',
        }, 409)
    except (
        ResultContractError, PermissionError, ScreeningError, OutputError, OutputStorageError,
        ExternalIdentityServiceError, ExternalConfigurationServiceError,
    ) as exc:
        raise AttemptRefused(*_plan_edit_error(exc)) from exc
    except AzureError as exc:
        log_event(
            '[ORCHESTRATION] Could not load conversation context for execution.',
            level=logging.ERROR, extra={'error_type': type(exc).__name__},
        )
        raise AttemptRefused({'error': 'Conversation history could not be loaded. Please retry.'}, 503)
    # A record without a saved snapshot is hydrated once. Finalization validates this
    # exact snapshot rather than silently loading a different history and discarding it.
    record = {**record, 'conversation_context': snapshot}

    seeds = record.get('seeds') if isinstance(record.get('seeds'), dict) else {}
    try:
        resolve_elicitation_references(
            seeds.get('elicitation_references') or [],
            user_id, conversation_id, settings=settings,
        )
    except ElicitationContextError as exc:
        raise AttemptRefused({
            'error': 'Some accepted answer context is no longer available.',
            'code': 'plan_changed',
            'details': [exc.message],
        }, 409)

    user_message = _text(record.get('user_message')) or _text(
        (plan.get('intent') or {}).get('summary')
    )
    # A saved task's request is not chat input, and its first attempt was not checked as one.
    input_check = None if record.get('workflow_execution') else check_chat_content(
        orchestration_input_text(user_message, record.get("answered_questions")),
        "chat_input", user_id=user_id, settings=settings,
    )
    if input_check is not None and input_check.blocked:
        record_blocked_chat_attempt(input_check, user_id, conversation_id)
        raise AttemptRefused({"error": input_check.notice, "blocked": True}, 422)
    if input_check is not None and input_check.metadata:
        _save_turn_message(
            conversation_id, user_id, record["turn_id"], record["user_message"],
            previous=record,
            content_check={
                **input_check.metadata,
                "source": {"kind": "orchestration_turn", "run_id": run_id},
            },
        )
    allowed_user_urls = revision_allowed_urls({
        **record, 'user_message': user_message, 'conversation_context': snapshot,
    })

    # Captured here, where the caller's identity is bound: the attempt runs on a thread that
    # may have neither a session nor the workflow's principal.
    identity = _request_identity(user_id, seeded_agent=seeds.get('agent'), conversation_id=conversation_id)
    agent_execution_identity = capture_execution_identity(user_id, conversation_id)

    # Resolved again rather than read back off the plan. Planning and running are
    # separate requests, and an agent the user could reach when the plan was made is not
    # necessarily one they can reach now -- the same reason document authorization is
    # rechecked before the answer is composed. Still once per run, never per step.
    try:
        agent_catalog = resolve_agent_catalog(
            user_id, seeds=seeds, settings=settings,
            user_groups=seeds.get('active_group_ids') or None,
        ) if identity.get('user_enable_agents', True) else []
        action_catalog = resolve_action_catalog(
            user_id, seeds=seeds, settings=settings,
            user_groups=seeds.get('active_group_ids') or None,
            user_roles=identity.get('user_roles') or [],
        )
        effective_plan = apply_plan_edits(
            deepcopy(plan), data.get('edits', record.get('edit_narrowing')),
            existing_results=existing_results, contract_version=contract_version,
            export_catalog=services.export_catalog(), composition_profiles=composition_profiles(),
        )
        required_steps = {
            step['capability_id'] for step in effective_plan.get('steps') or []
            if step.get('enabled', True)
        }
        available_steps = set(resolve_available_capability_ids(
            settings, allowed_ids=settings.get('chat_orchestration_enabled_capabilities'),
            candidate_ids=required_steps,
            request_context=_capability_request_context(
                user_id, identity, user_message, agent_catalog, action_catalog,
                allowed_user_urls=allowed_user_urls,
                **workflow_planning_option(workflow_planning),
                **services.capability_request_bindings(),
            ),
            contract_version=contract_version, export_catalog=services.export_catalog(),
        ))
        if required_steps - available_steps:
            raise AttemptRefused({
                'error': 'A planned operation is no longer available. Review or recreate the plan.',
                'code': 'plan_changed',
            }, 409)
    except (
        CatalogResolutionError, CapabilityResolutionError, AzureError,
        ExternalIdentityServiceError, ExternalConfigurationServiceError,
    ) as exc:
        log_event(
            '[ORCHESTRATION] Execution capability context could not be loaded.',
            level=logging.WARNING, extra={'reason': 'capability_context_failed', 'error_type': type(exc).__name__},
        )
        raise AttemptRefused({
            'error': exc.message if isinstance(exc, (CatalogResolutionError, CapabilityResolutionError))
            else 'Available capabilities could not be loaded. Please retry.',
            'code': exc.code if isinstance(exc, CatalogResolutionError) else 'capability_context_unavailable',
        }, 409 if isinstance(exc, CatalogResolutionError) and exc.code == 'selected_agent_unavailable' else 503)
    except PlanValidationError as exc:
        raise AttemptRefused(*_plan_edit_error(exc)) from exc
    return AdmittedAttempt(record, snapshot, identity, agent_execution_identity, services)


def _prepare_attempt(
    record, data, user_id, settings, snapshot, identity, execution_identity, services, *,
    server_continuation=False, authorize=None,
):
    """Claim a saved plan and prepare its execution. Raises ``AttemptRefused``.

    ``server_continuation`` is set only when the server starts an attempt it prepared to follow
    a failed one. That claim keeps the approval the attempt was prepared with; every other claim
    is the person running the plan, and records them as its approver (from 1.0.50).
    ``authorize`` is the check made before each write of the attempt, when its caller has more to
    ask than that the conversation is still the person's.
    """
    # Initialize the shared web/scheduler runner only after the run is authorized.
    from functions_orchestration_execution import HarnessExecutionError, prepare_harness_execution

    run_id, conversation_id = record['id'], record['conversation_id']
    try:
        claimed = claim_plan_run(
            run_id, user_id, conversation_id, plan_id=data.get('plan_id'),
            expected_version=data.get('expected_version'), edits=data.get('edits'),
            conversation_context=snapshot,
            result_alias_resolver=lambda current: admitted_result_aliases(current, services.results),
            export_catalog=services.export_catalog(), composition_profiles=composition_profiles(),
            settings=settings,
            reviewed_regeneration=data.get('reviewed_regeneration') is True,
            server_continuation=server_continuation is True,
        )
    except (
        PlanRevisionError, AzureError, ResultContractError, PermissionError,
        ScreeningError, ExternalIdentityServiceError, ExternalConfigurationServiceError,
        CapabilityResolutionError, PlanValidationError,
    ) as exc:
        raise AttemptRefused(*_plan_edit_error(exc)) from exc
    if claimed.get('requires_fresh_review'):
        set_retry_attempt_state(
            config.cosmos_messages_container, conversation_id, claimed.get('user_message_id'), 'running',
            run_id=claimed['run_id'], expected_states={'awaiting_review'},
        )
    lease = ExecutionLease(
        claimed, authorize or (lambda: _authorize_context_conversation(conversation_id, user_id)),
        message_container=config.cosmos_messages_container,
    )
    try:
        execution = prepare_harness_execution(
            claimed, settings=settings, identity_context=identity,
            execution_identity=execution_identity, lease=lease,
        )
    except HarnessExecutionError as exc:
        log_event(
            '[ORCHESTRATION_RUNS] Execution preparation did not produce an executable run.',
            level=logging.WARNING, extra={
                **workflow_log_context(
                    run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id'),
                ),
                'stage': 'execution_prepare', 'execution_code': exc.code,
                'durable_status': exc.durable_status, 'error_type': type(exc).__name__,
            },
        )
        if exc.durable_status is not None and exc.final_frames:
            return PreparedAttempt(frames=tuple(exc.final_frames))
        raise AttemptRefused({
            'error': 'Execution could not start. Reload the run to check its saved status.',
            'code': exc.code,
        }, 503)
    except (
        CheckpointError, RecoveryError, ConversationContextError, PermissionError, AzureError,
    ) as exc:
        # Never turn an unconfirmed claim into permission to modify another worker.
        try:
            lease.close(release=True)
        except (CheckpointError, RecoveryError, ConversationContextError, PermissionError, AzureError) as close_error:
            log_event(
                '[ORCHESTRATION_RUNS] Execution preparation lease is no longer writable.',
                level=logging.WARNING, extra={
                    **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                    'stage': 'execution_close', 'error_type': type(close_error).__name__,
                },
            )
        log_event(
            '[ORCHESTRATION_RUNS] This execution could not be prepared.',
            level=logging.ERROR, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id),
                'stage': getattr(exc, 'stage', None) or 'execution_prepare',
                'validation_code': getattr(exc, 'code', None),
                'validation_rule': getattr(exc, 'validation_rule', None),
                'producer_capability_id': getattr(exc, 'producer_capability_id', None),
                'error_type': type(exc).__name__,
            },
        )
        raise AttemptRefused({
            'error': 'Execution could not start. Reload the run to check its saved status.',
            'code': 'recovery_unavailable',
        }, 503)
    # A plan the person approved by hand starts here. Its question says so from now on, so
    # the end of the run is settled on it as for a plan the server started (from 1.0.3).
    try:
        mark_planning_run_started(
            config.cosmos_messages_container, conversation_id, record.get('user_message_id'), record.get('turn_id'),
        )
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_RUNS] A question could not be marked as running.',
            level=logging.WARNING, extra={
                **workflow_log_context(run_id=run_id, conversation_id=conversation_id, turn_id=record.get('turn_id')),
                'stage': 'execution_prepare', 'error_type': type(exc).__name__,
            },
        )
    return PreparedAttempt(execution)
