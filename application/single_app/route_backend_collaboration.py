# route_backend_collaboration.py

import json
import threading
import time
import uuid
from copy import deepcopy

from content_screening.access import build_available_document_response
from content_screening.history import public_history_messages
from content_screening.contracts import ScreeningError
import app_settings_cache
from azure.core.exceptions import AzureError
from azure.core import MatchConditions
from azure.cosmos.exceptions import CosmosAccessConditionFailedError
from flask import Response, current_app, jsonify, redirect, request, session, stream_with_context

import logging
from config import *
from azure.cosmos.exceptions import CosmosResourceNotFoundError
from collaboration_models import (
    COLLABORATION_KIND, MEMBERSHIP_STATUS_PENDING, MESSAGE_KIND_AI_REQUEST,
    add_seconds_to_iso, build_collaboration_message_doc_from_legacy,
    normalize_collaboration_user, utc_now_iso,
)
from cosmos_document_utils import normalize_cosmos_document
from functions_appinsights import log_event
from functions_chat_content_checks import (
    CHECK_CONTEXT_KEY, CHECK_METADATA, blocked_chat_payload, check_chat_content,
    strip_private_chat_checks,
)
from functions_chat_content_review import record_blocked_chat_attempt, refresh_checked_message
from functions_authentication import *
from functions_collaboration import (
    assert_user_can_participate_in_collaboration_conversation,
    assert_user_can_view_collaboration_conversation,
    build_collaboration_image_url,
    create_collaboration_message_notifications,
    create_group_collaboration_conversation_record,
    create_personal_collaboration_conversation_record,
    delete_collaboration_message,
    delete_personal_collaboration_conversation,
    ensure_collaboration_source_conversation,
    ensure_group_collaboration_for_legacy_conversation,
    ensure_personal_collaboration_for_legacy_conversation,
    get_collaboration_conversation,
    get_collaboration_message,
    get_collaboration_user_state,
    invite_personal_collaboration_participants,
    leave_personal_collaboration_conversation,
    list_collaboration_messages,
    list_group_collaboration_conversations_for_user,
    list_personal_collaboration_conversations_for_user,
    mirror_source_message_to_collaboration,
    persist_collaboration_message,
    register_collaboration_event_publisher,
    record_personal_invite_response,
    remove_personal_collaboration_member,
    resolve_collaboration_mentions,
    serialize_collaboration_conversation,
    serialize_collaboration_message,
    sync_collaboration_conversation_metadata_from_source,
    toggle_personal_collaboration_hide,
    toggle_personal_collaboration_pin,
    update_personal_collaboration_member_role,
    update_personal_collaboration_title,
)
from functions_conversation_cache import bump_conversation_cache_version
from functions_collaboration_ai_activity import describe_ai_activity_step
from functions_collaboration_generated_documents import (
    authorize_generated_document_download,
    can_download_generated_document,
    collect_generated_documents,
)
from functions_documents import build_document_download_response
from functions_saved_analysis import sanitize_saved_analysis_messages
from functions_chat_stream_events import (
    USER_MESSAGE_PERSISTED_EVENT_TYPE,
    build_user_message_persisted_stream_event,
)
from functions_group import assert_group_role, check_group_status_allows_operation, find_group_by_id, require_active_group
from functions_image_messages import decode_image_content, get_complete_image_content, is_blob_backed_image_message, is_external_image_url
from functions_message_masking import (
    SUPPORTED_MESSAGE_MASK_ACTIONS,
    apply_message_mask_action,
    copy_message_mask_metadata,
    resolve_mask_display_name,
)
from functions_message_deletion import NOT_SOFT_DELETED_COSMOS_FILTER, is_soft_deleted_message
from functions_saved_images import (
    open_saved_image,
    restore_saved_image,
    revise_saved_image,
    saved_image_version,
)
from functions_saved_blocks import (
    IMAGE_KIND,
    SavedBlockError,
    adopt_saved_blocks,
    has_saved_blocks,
    hydrate_saved_blocks,
    note_block_changed,
    open_saved_block,
    shown_block_revisions,
)
from functions_message_block_revisions import (
    BLOCK_REVISIONS_METADATA_KEY,
    MAX_CHAT_CONTENT_LENGTH as BLOCK_MAX_CHAT_CONTENT_LENGTH,
    ORIGIN_AI,
    ORIGIN_CONTROL,
    ORIGIN_MANUAL,
    BlockRevisionConflictError,
    BlockRevisionError,
    append_block_chat_turn,
    apply_block_revision,
    current_block_source,
    read_block_chat,
    read_block_entry,
    read_block_revisions,
    set_current_revision,
    validate_block_index,
    validate_block_kind,
    validate_source_hash,
)
from functions_block_revision_assist import (
    BlockAssistError,
    assist_reader_message,
    normalize_instruction,
    request_block_edit,
)
from functions_model_connection_requests import read_model_selection
# Aliased because the block revision module above exports the same origin names for its own
# revisions, and the two vocabularies are deliberately separate.
from functions_message_image_revisions import (
    IMAGE_REVISIONS_METADATA_KEY,
    MAX_CHAT_CONTENT_LENGTH as IMAGE_MAX_CHAT_CONTENT_LENGTH,
    ORIGIN_AI as IMAGE_ORIGIN_AI,
    ORIGIN_CONTROL as IMAGE_ORIGIN_CONTROL,
    ORIGIN_PROMPT as IMAGE_ORIGIN_PROMPT,
    ImageRevisionConflictError,
    ImageRevisionError,
    append_image_chat_turn,
    apply_image_revision,
    current_image_prompt,
    normalize_instruction as normalize_image_instruction,
    read_image_chat,
    read_image_revisions,
    resolve_current_revision as resolve_current_image_revision,
    resolve_served_revision,
    serialize_image_revisions,
    set_current_image_revision,
)
from functions_image_edit import revise_image_message
from functions_assist_submissions import (
    SUBMISSION_CONFLICT,
    SUBMISSION_CONFLICT_CODE,
    SUBMISSION_CONFLICT_MESSAGE,
    SUBMISSION_REPLAY,
    SubmissionIdError,
    classify_submission,
    normalize_submission_id,
)
from functions_chat_retry import (
    ChatAttemptStore, ChatRetryError, publish_chat_attempt_message, reconcile_chat_attempts,
)
from functions_image_api_route import ImageGenerationError
from functions_image_generation import image_generation_error_response
from functions_ai_connections import AIConnectionError
from functions_message_visual_styles import (
    UNSET as VISUAL_STYLE_HEIGHT_UNSET,
    VisualStyleError,
    apply_visual_style,
)
from functions_notifications import mark_collaboration_message_notifications_read_for_conversation
from functions_azure_maps import refresh_azure_maps_message_citations
from functions_map_layer_access import hide_layers_in_messages
from functions_message_artifacts import make_json_serializable
from functions_m365_runtime import read_pending_m365_chat_request
from functions_m365_approvals import M365ApprovalRequired, M365PolicyError
from functions_msgraph_pending_actions import get_chat_pending_action_cards, hydrate_m365_pending_action_cards
from functions_simplechat_operations import (
    attach_generated_file_approval_state,
    list_pending_generated_file_approvals_for_user,
    resolve_generated_file_approval_for_user,
)
from functions_orchestration_backing_deletion import delete_orchestration_backing
from functions_settings import get_settings
from functions_prompt_metadata import build_prompt_selection_metadata
from swagger_wrapper import swagger_route, get_auth_security
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError, public_error_message


COLLABORATION_EVENT_HEARTBEAT_SECONDS = 15
COLLABORATION_EVENT_TTL_SECONDS = 3600


def _stream_blob_backed_image_message(message_doc, cache_control='private, max-age=300'):
    """Stream a blob-backed source image for authorized collaboration viewers.

    ``message_doc`` only needs the three blob fields, so a stored image revision -- which uses
    the same key names deliberately -- can be streamed through here directly.
    """
    blob_container = str(message_doc.get('blob_container') or '').strip()
    blob_path = str(message_doc.get('blob_path') or '').strip()
    mime_type = str(message_doc.get('mime_type') or '').strip() or 'image/png'
    if not blob_container or not blob_path:
        raise PublicLookupError('Image not found')

    blob_service_client = CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise RuntimeError('Blob storage client not available')

    blob_client = blob_service_client.get_blob_client(
        container=blob_container,
        blob=blob_path,
    )

    content_length = None
    try:
        blob_properties = blob_client.get_blob_properties()
        content_length = getattr(blob_properties, 'size', None)
    except Exception:
        content_length = None

    def stream_blob_chunks():
        blob_stream = blob_client.download_blob()
        for blob_chunk in blob_stream.chunks():
            yield blob_chunk

    headers = {
        'Cache-Control': cache_control,
    }
    if content_length is not None:
        headers['Content-Length'] = str(content_length)

    return Response(
        stream_with_context(stream_blob_chunks()),
        mimetype=mime_type,
        headers=headers,
    )


class CollaborationEventSession:
    HEARTBEAT_EVENT = ': keep-alive\n\n'

    def __init__(self, conversation_id, heartbeat_interval_seconds=15, session_ttl_seconds=3600):
        self.conversation_id = conversation_id
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.session_ttl_seconds = session_ttl_seconds
        self.cache_key = f'collaboration:{conversation_id}'
        self._condition = threading.Condition()

    def _build_metadata(self):
        return {
            'conversation_id': self.conversation_id,
            'active': True,
            'heartbeat_interval_seconds': self.heartbeat_interval_seconds,
            'updated_at': utc_now_iso(),
        }

    def initialize(self):
        existing_metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
        if existing_metadata:
            app_settings_cache.set_stream_session_meta(
                self.cache_key,
                self._build_metadata(),
                ttl_seconds=self.session_ttl_seconds,
            )
            return

        app_settings_cache.initialize_stream_session_cache(
            self.cache_key,
            self._build_metadata(),
            ttl_seconds=self.session_ttl_seconds,
        )

    def publish(self, event_payload):
        self.initialize()
        event_text = f'data: {json.dumps(event_payload)}\n\n'
        app_settings_cache.append_stream_session_event(
            self.cache_key,
            event_text,
            ttl_seconds=self.session_ttl_seconds,
        )
        app_settings_cache.set_stream_session_meta(
            self.cache_key,
            self._build_metadata(),
            ttl_seconds=self.session_ttl_seconds,
        )
        with self._condition:
            self._condition.notify_all()

    def get_event_cursor(self):
        """Return the next event index before the caller reads persisted history."""
        self.initialize()
        return len(app_settings_cache.get_stream_session_events(self.cache_key, start_index=0) or [])

    def iter_events(self, start_index=0):
        self.initialize()
        next_index = max(int(start_index or 0), 0)
        last_heartbeat_at = time.time()

        while True:
            pending_events = app_settings_cache.get_stream_session_events(
                self.cache_key,
                start_index=next_index,
            ) or []
            if pending_events:
                for event_to_yield in pending_events:
                    next_index += 1
                    last_heartbeat_at = time.time()
                    yield event_to_yield
                continue

            metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
            if not metadata:
                self.initialize()
                metadata = app_settings_cache.get_stream_session_meta(self.cache_key)
            if not metadata:
                return

            heartbeat_interval_seconds = int(
                metadata.get('heartbeat_interval_seconds') or self.heartbeat_interval_seconds
            )
            remaining_heartbeat_seconds = max(
                heartbeat_interval_seconds - (time.time() - last_heartbeat_at),
                0.25,
            )
            with self._condition:
                self._condition.wait(timeout=min(1.0, remaining_heartbeat_seconds))

            if (time.time() - last_heartbeat_at) >= heartbeat_interval_seconds:
                last_heartbeat_at = time.time()
                yield self.HEARTBEAT_EVENT


class CollaborationEventRegistry:
    def __init__(self, heartbeat_interval_seconds=15, session_ttl_seconds=3600):
        self.heartbeat_interval_seconds = heartbeat_interval_seconds
        self.session_ttl_seconds = session_ttl_seconds
        self._sessions = {}
        self._lock = threading.Lock()

    def get_session(self, conversation_id):
        with self._lock:
            session = self._sessions.get(conversation_id)
            if session is None:
                session = CollaborationEventSession(
                    conversation_id=conversation_id,
                    heartbeat_interval_seconds=self.heartbeat_interval_seconds,
                    session_ttl_seconds=self.session_ttl_seconds,
                )
                self._sessions[conversation_id] = session
            session.initialize()
            return session

    def publish(self, conversation_id, event_payload):
        self.get_session(conversation_id).publish(event_payload)


COLLABORATION_EVENT_REGISTRY = CollaborationEventRegistry(
    heartbeat_interval_seconds=COLLABORATION_EVENT_HEARTBEAT_SECONDS,
    session_ttl_seconds=COLLABORATION_EVENT_TTL_SECONDS,
)


def _publish_collaboration_event(conversation_id, event_payload):
    COLLABORATION_EVENT_REGISTRY.publish(conversation_id, event_payload)


register_collaboration_event_publisher(_publish_collaboration_event)


def get_user_state_or_none(user_id, conversation_id):
    try:
        return get_collaboration_user_state(user_id, conversation_id)
    except CosmosResourceNotFoundError:
        return None


def _build_collaboration_event(conversation_id, event_type, payload):
    payload = dict(payload)
    if isinstance(payload.get('message'), dict):
        message = dict(payload['message'])
        message.pop('m365_pending_actions', None)
        if isinstance(message.get('metadata'), dict):
            message['metadata'] = dict(message['metadata'])
            message['metadata'].pop('m365_pending_actions', None)
        payload['message'] = message
    return {
        'conversation_id': conversation_id,
        'event_type': event_type,
        'occurred_at': utc_now_iso(),
        'payload': payload,
    }


AI_ACTIVITY_STEP_MAX_LENGTH = 140
AI_ACTIVITY_NAME_MAX_LENGTH = 120


def _describe_collaboration_ai_target(invocation_target, agent_info):
    """Return the display name and kind of what an AI request asked, for its activity line."""
    target = invocation_target if isinstance(invocation_target, dict) else {}
    name = str(target.get('display_name') or '').strip()
    target_type = str(target.get('target_type') or '').strip().lower()
    if not name and isinstance(agent_info, dict):
        name = str(agent_info.get('display_name') or agent_info.get('name') or '').strip()
        target_type = target_type or 'agent'
    if target_type not in ('agent', 'model', 'image'):
        target_type = 'model'
    return (name or 'Assistant')[:AI_ACTIVITY_NAME_MAX_LENGTH], target_type


class CollaborationAiActivity:
    """Tell every participant that an AI request is running, what it is doing, and when it ends.

    One instance covers one request. ``started`` and ``finished`` bracket the run, and
    ``step`` repeats the run's latest progress step in plain words
    (``describe_ai_activity_step``), never a thought's technical text or detail. Publishing never
    raises: an activity line is advisory and must not break the answer it describes.
    """

    def __init__(self, conversation_id, display_name, target_type, requested_by, request_message_id, publish=None):
        self.conversation_id = conversation_id
        self.run_id = uuid.uuid4().hex
        self.display_name = display_name
        self.target_type = target_type
        self.requested_by = {
            'user_id': str((requested_by or {}).get('user_id') or '').strip(),
            'display_name': str((requested_by or {}).get('display_name') or '').strip(),
        }
        self.request_message_id = str(request_message_id or '').strip()
        self.status = 'failed'
        self._publish = publish or COLLABORATION_EVENT_REGISTRY.publish
        self._last_step = ''
        self._finished = False

    def _emit(self, event_type, run_payload):
        try:
            self._publish(
                self.conversation_id,
                _build_collaboration_event(self.conversation_id, event_type, {'run': run_payload}),
            )
        except Exception as exc:
            log_event(
                "[COLLABORATION] Could not publish event", extra={"event_type": event_type, "conversation_id": self.conversation_id, "error": str(exc)},
                level=logging.WARNING,
            )

    def started(self):
        self._emit('collaboration.ai.started', {
            'run_id': self.run_id,
            'display_name': self.display_name,
            'target_type': self.target_type,
            'requested_by': self.requested_by,
            'request_message_id': self.request_message_id,
            'started_at': utc_now_iso(),
        })

    def step(self, content):
        step = ' '.join(str(content or '').split())[:AI_ACTIVITY_STEP_MAX_LENGTH]
        if not step or step == self._last_step or self._finished:
            return
        self._last_step = step
        self._emit('collaboration.ai.progress', {'run_id': self.run_id, 'step': step})

    def finished(self):
        if self._finished:
            return
        self._finished = True
        self._emit('collaboration.ai.finished', {'run_id': self.run_id, 'status': self.status})


def _hydrate_collaboration_stream_actions(payload, viewer_user_id, conversation_id):
    """Resolve only record IDs, then remap the UI to the visible shared conversation."""
    creation = payload.get('type') == 'm365_pending_action'
    snapshots = [payload.get('pending_action')] if creation else payload.get('m365_pending_actions')
    if snapshots is None and not creation:
        return payload
    if not isinstance(snapshots, list):
        raise PublicValueError('Invalid Microsoft 365 action references.')
    action_ids = [card.get('id') if isinstance(card, dict) else None for card in snapshots]
    cards = {}
    for offset in range(0, len(action_ids), 100):
        resolved = get_chat_pending_action_cards(
            viewer_user_id, conversation_id,
            request_id=payload.get('request_id') or None,
            action_ids=action_ids[offset:offset + 100],
        )
        cards.update((card['id'], {**card, 'conversation_id': conversation_id}) for card in resolved)
    result = {**payload, 'conversation_id': conversation_id, 'conversation_kind': COLLABORATION_KIND}
    if creation:
        if not cards:
            return None
        result['pending_action'] = next(iter(cards.values()))
    else:
        result['m365_pending_actions'] = list(cards.values())
    return result


def _collaboration_events_for_viewer(events, viewer_user_id, conversation_id):
    """Shared caches carry references; private action details are resolved per subscriber."""
    for event_text in events:
        data_lines = [line[5:].lstrip() for line in event_text.splitlines() if line.startswith('data:')]
        if not data_lines:
            yield event_text
            continue
        event = json.loads('\n'.join(data_lines))
        payload = event.get('payload')
        if isinstance(payload, dict) and isinstance(payload.get('message'), dict):
            # First, so that it holds when the action cards below can't be shown.
            message = hide_layers_in_messages([payload['message']], viewer_user_id)[0]
            if message != payload['message']:
                payload = {**payload, 'message': message}
                event_text = f"data: {json.dumps({**event, 'payload': payload})}\n\n"
            try:
                messages = hydrate_m365_pending_action_cards(
                    [strip_private_chat_checks(refresh_checked_message(message, source="shared"))],
                    viewer_user_id, conversation_id,
                )
            except Exception as error:
                log_event(
                    '[COLLABORATION] Shared Microsoft 365 action cards could not be projected.',
                    extra={'conversation_id': conversation_id, 'exception_type': type(error).__name__},
                    level=logging.WARNING,
                )
                # M365 card projection is optional. Preserve the collaboration
                # message event so one viewer's Graph failure cannot terminate
                # their live conversation stream.
                yield event_text
                continue
            event = {**event, 'payload': {**payload, 'message': messages[0]}}
            yield f'data: {json.dumps(make_json_serializable(event))}\n\n'
        else:
            yield event_text


def _require_collaboration_feature_enabled():
    settings = get_settings()
    if not settings.get('enable_collaborative_conversations', False):
        raise PublicPermissionError('Collaborative conversations are disabled by configuration')
    return settings


def _get_current_collaboration_user():
    current_user = get_current_user_info()
    return normalize_collaboration_user(current_user)


def _normalize_participant_payload(raw_payload):
    if raw_payload is None:
        return []
    if isinstance(raw_payload, dict):
        raw_payload = [raw_payload]

    normalized_participants = []
    for raw_participant in raw_payload:
        participant_summary = normalize_collaboration_user(raw_participant)
        if participant_summary:
            normalized_participants.append(participant_summary)
    return normalized_participants


def _read_matching_collaboration_chat_submission(conversation_id, source_id, user_id, data, content):
    submission_id = normalize_submission_id(data.get('submission_id'))
    if not submission_id:
        return None

    def authorize():
        current = get_collaboration_conversation(conversation_id)
        assert_user_can_participate_in_collaboration_conversation(user_id, current)
        if current.get('source_conversation_id') != source_id:
            raise PublicPermissionError('This shared response is unavailable.')

    record = ChatAttemptStore(
        cosmos_conversation_handoffs_container, cosmos_messages_container,
        actor_id=user_id, conversation_id=source_id, destination_id=conversation_id,
        submission_id=submission_id, authorize=authorize,
    ).read()
    if not record or not record.get('admitted'):
        return None
    if record.get('dispatched') and record.get('state') != 'interrupted':
        raise ChatRetryError('This response was already submitted. Reload its saved state.', code='retry_already_submitted')
    question_id = record.get('destination_user_message_id')
    if not question_id:
        raise ChatRetryError('This shared question is unavailable.', code='chat_result_unavailable', status_code=503)
    question = normalize_cosmos_document(cosmos_collaboration_messages_container.read_item(
        item=question_id, partition_key=conversation_id,
    ))
    if is_soft_deleted_message(question):
        raise ChatRetryError('This shared question is no longer available.', code='message_not_found', status_code=404)
    if (
        question.get('conversation_id') != conversation_id or question.get('role') != 'user'
        or question.get('content') != content
        or ((question.get('metadata') or {}).get('sender') or {}).get('user_id') != user_id
        or (question.get('metadata') or {}).get('source_conversation_id') != source_id
    ):
        raise ChatRetryError('This shared submission changed.', code='submission_conflict')
    return question


def _recover_collaboration_chat_attempts(conversation_doc, viewer_id):
    """Materialize committed output, never execute/cancel a different actor's work."""
    destination_id = conversation_doc['id']
    source_id = str(conversation_doc.get('source_conversation_id') or '').strip()
    if not source_id:
        return

    def authorize():
        current = get_collaboration_conversation(destination_id)
        assert_user_can_view_collaboration_conversation(
            viewer_id, current, allow_pending=True, read_only=True,
        )
        source = cosmos_conversations_container.read_item(item=source_id, partition_key=source_id)
        if (
            current.get('source_conversation_id') != source_id
            or source.get('collaboration_conversation_id') != destination_id
            or source.get('id') != source_id
        ):
            raise PublicPermissionError('This shared response is unavailable.')
        return current

    def publish_destination(store, source_message):
        record = store.read()
        question_id = record.get('destination_user_message_id')
        if not question_id:
            raise ChatRetryError(
                'The saved shared response has no question binding.',
                code='chat_result_unavailable', status_code=503,
            )
        for _ in range(12):
            authorize()
            try:
                question = normalize_cosmos_document(cosmos_collaboration_messages_container.read_item(
                    item=question_id, partition_key=destination_id,
                ))
            except CosmosResourceNotFoundError:
                store._acknowledge(
                    destination_question_state=record['state'], destination_materialized=True,
                )
                return
            if (
                question.get('conversation_id') != destination_id or question.get('role') != 'user'
                or (question.get('metadata') or {}).get('source_conversation_id') != source_id
                or ((question.get('metadata') or {}).get('sender') or {}).get('user_id') != record['user_id']
            ):
                raise PublicPermissionError('This shared question is unavailable.')
            if is_soft_deleted_message(question):
                store._acknowledge(
                    destination_question_state=record['state'], destination_materialized=True,
                )
                return
            metadata = question.setdefault('metadata', {})
            previous = metadata.get('response_attempt') or {}
            if previous.get('submission_id') not in (None, record['submission_id']):
                raise ChatRetryError('This shared submission changed.', code='submission_conflict')
            metadata['response_attempt'] = {
                **previous, 'kind': 'chat', 'submission_id': record['submission_id'],
                'state': record['state'], 'user_message_id': question_id,
            }
            metadata.setdefault('thread_info', deepcopy(record.get('thread_info') or {}))
            try:
                cosmos_collaboration_messages_container.replace_item(
                    item=question_id, body=question, etag=question['_etag'],
                    match_condition=MatchConditions.IfNotModified,
                )
                break
            except CosmosAccessConditionFailedError:
                continue
        else:
            raise ChatRetryError('This shared question changed. Reload it.', code='retry_attempt_changed')
        if source_message is not None:
            # Reuse the canonical/source message IDs; no parallel generation identity.
            candidate = build_collaboration_message_doc_from_legacy(
                destination_id, source_message, {'user_id': record['user_id']},
            )
            if candidate is None:
                raise ChatRetryError('This shared response is unavailable.', code='chat_result_unavailable', status_code=503)
            candidate['id'] = f"{destination_id}_chat_{source_message['id']}"
            candidate['reply_to_message_id'] = question_id
            metadata = candidate.setdefault('metadata', {})
            metadata.update(source_conversation_id=source_id, source_thought_user_id=record['user_id'])
            metadata['response_attempt'] = {
                **metadata['response_attempt'], 'user_message_id': question_id,
            }
            metadata['stopped_user_message_id'] = question_id
            publish_chat_attempt_message(
                cosmos_collaboration_messages_container, candidate, authorize=authorize,
            )
        store._acknowledge(
            destination_question_state=record['state'],
            **({'destination_materialized': True} if record.get('message_id') else {}),
        )

    authorize()
    reconcile_chat_attempts(
        cosmos_conversation_handoffs_container, cosmos_messages_container,
        actor_id=None, conversation_id=source_id, destination_id=destination_id,
        authorize=authorize, publish_destination=publish_destination,
    )


def _read_source_message_doc(source_conversation_id, source_message_id):
    normalized_conversation_id = str(source_conversation_id or '').strip()
    normalized_message_id = str(source_message_id or '').strip()
    if not normalized_conversation_id or not normalized_message_id:
        raise CosmosResourceNotFoundError(message='Source message not found')

    try:
        return cosmos_messages_container.read_item(
            item=normalized_message_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError:
        query = 'SELECT TOP 1 * FROM c WHERE c.id = @message_id'
        items = list(cosmos_messages_container.query_items(
            query=query,
            parameters=[{'name': '@message_id', 'value': normalized_message_id}],
            enable_cross_partition_query=True,
        ))
        if not items:
            raise
        return items[0]


def _serialize_stream_error(error_message, **extra_fields):
    payload = {'error': str(error_message or 'Streaming request failed')}
    payload.update({key: value for key, value in extra_fields.items() if value is not None})
    return f'data: {json.dumps(payload)}\n\n'


def _resolve_internal_view_function(endpoint_name):
    """Resolve a registered Flask view function, tolerating Blueprint endpoint prefixes.

    Route modules are registered through Blueprints, so a view declared as ``chat_stream_api``
    is stored in ``view_functions`` under its qualified endpoint (``backend_chats.chat_stream_api``).
    Fall back to matching the final endpoint segment so internal bridges keep working whether the
    route was registered on a Blueprint or directly on the application.
    """
    view_functions = getattr(current_app, 'view_functions', None) or {}
    view_function = view_functions.get(endpoint_name)
    if callable(view_function):
        return view_function

    for registered_endpoint, registered_view in view_functions.items():
        if str(registered_endpoint).rsplit('.', 1)[-1] == endpoint_name and callable(registered_view):
            return registered_view

    return None


def _build_collaboration_stream_request_payload(data, source_conversation_id, message_content):
    return {
        'message': message_content,
        'conversation_id': source_conversation_id,
        'hybrid_search': bool(data.get('hybrid_search')),
        'selection_mode': data.get('selection_mode'),
        'document_context_requested': data.get('document_context_requested'),
        'web_search_enabled': bool(data.get('web_search_enabled')),
        'selected_document_id': data.get('selected_document_id'),
        'selected_document_ids': data.get('selected_document_ids') or [],
        'classifications': data.get('classifications'),
        'tags': data.get('tags') or [],
        'image_generation': bool(data.get('image_generation')),
        'doc_scope': data.get('doc_scope'),
        'chat_type': data.get('chat_type', 'user'),
        'active_group_ids': data.get('active_group_ids') or [],
        'active_group_id': data.get('active_group_id'),
        'active_public_workspace_ids': data.get('active_public_workspace_ids') or [],
        'active_public_workspace_id': data.get('active_public_workspace_id'),
        'model_deployment': data.get('model_deployment'),
        'model_id': data.get('model_id'),
        'model_endpoint_id': data.get('model_endpoint_id'),
        'model_provider': data.get('model_provider'),
        'model_scope_type': data.get('model_scope_type'),
        'model_scope_id': data.get('model_scope_id'),
        'prompt_info': data.get('prompt_info'),
        'agent_info': data.get('agent_info'),
        'reasoning_effort': data.get('reasoning_effort'),
        'm365_request_id': data.get('m365_request_id'),
        'retry_user_message_id': data.get('retry_user_message_id'),
        'submission_id': data.get('submission_id'),
    }


def _assert_user_can_mask_collaboration_message(current_user_id, message_doc):
    role = str((message_doc or {}).get('role') or '').strip().lower()
    metadata = (message_doc or {}).get('metadata', {}) if isinstance((message_doc or {}).get('metadata'), dict) else {}
    sender = metadata.get('sender', {}) if isinstance(metadata.get('sender'), dict) else {}
    sender_user_id = str(sender.get('user_id') or '').strip()

    if role in ('assistant', 'safety'):
        return

    if sender_user_id == 'assistant':
        return

    if sender_user_id and sender_user_id == current_user_id:
        return

    raise PublicPermissionError('You can only mask your own shared messages or assistant responses')


def _sync_collaboration_mask_metadata_to_source(message_doc):
    metadata = (message_doc or {}).get('metadata', {}) if isinstance((message_doc or {}).get('metadata'), dict) else {}
    source_conversation_id = str(metadata.get('source_conversation_id') or '').strip()
    source_message_id = str(metadata.get('source_message_id') or '').strip()
    if not source_conversation_id or not source_message_id:
        return

    source_scope = str(metadata.get('source_conversation_scope') or '').strip().lower()
    source_container = cosmos_group_messages_container if source_scope == 'group' else cosmos_messages_container

    try:
        source_message_doc = source_container.read_item(
            item=source_message_id,
            partition_key=source_conversation_id,
        )
    except CosmosResourceNotFoundError:
        log_event(
            '[COLLABORATION_MASKING] Linked source message was not found while syncing mask metadata',
            extra={
                'conversation_id': (message_doc or {}).get('conversation_id'),
                'message_id': (message_doc or {}).get('id'),
                'source_conversation_id': source_conversation_id,
                'source_message_id': source_message_id,
                'source_scope': source_scope or 'personal',
            },
            level=logging.WARNING,
            debug_only=True,
        )
        return

    source_metadata = source_message_doc.setdefault('metadata', {})
    if not isinstance(source_metadata, dict):
        source_metadata = {}
        source_message_doc['metadata'] = source_metadata

    copy_message_mask_metadata(metadata, source_metadata)
    source_container.upsert_item(source_message_doc)


def _sync_collaboration_block_revisions_to_source(message_doc):
    """Copy a shared message's diagram revisions onto the personal message behind it.

    A shared conversation's messages are mirrors: the model's history, the conversation export
    and the owner's own view of the thread are all built from the source message in the personal
    container. Writing an edit only to the mirror would show the new diagram to whoever is
    reading the shared thread while the model, the export and the owner all continued to see the
    original.

    The same problem and the same answer as ``_sync_collaboration_mask_metadata_to_source``
    directly above, which is why they sit together.

    Best effort: the edit has already been stored on the shared message by the time this runs,
    so a missing source message is logged rather than failing a write that succeeded.
    """
    metadata = (message_doc or {}).get('metadata', {}) if isinstance((message_doc or {}).get('metadata'), dict) else {}
    source_conversation_id = str(metadata.get('source_conversation_id') or '').strip()
    source_message_id = str(metadata.get('source_message_id') or '').strip()
    if not source_conversation_id or not source_message_id:
        return

    source_scope = str(metadata.get('source_conversation_scope') or '').strip().lower()
    source_container = cosmos_group_messages_container if source_scope == 'group' else cosmos_messages_container

    try:
        source_message_doc = source_container.read_item(
            item=source_message_id,
            partition_key=source_conversation_id,
        )
    except CosmosResourceNotFoundError:
        log_event(
            '[COLLABORATION_BLOCK_REVISION] Linked source message was not found while syncing revisions',
            extra={
                'conversation_id': (message_doc or {}).get('conversation_id'),
                'message_id': (message_doc or {}).get('id'),
                'source_conversation_id': source_conversation_id,
                'source_message_id': source_message_id,
                'source_scope': source_scope or 'personal',
            },
            level=logging.WARNING,
            debug_only=True,
        )
        return

    source_metadata = source_message_doc.setdefault('metadata', {})
    if not isinstance(source_metadata, dict):
        source_metadata = {}
        source_message_doc['metadata'] = source_metadata

    stored = metadata.get(BLOCK_REVISIONS_METADATA_KEY)
    if stored:
        source_metadata[BLOCK_REVISIONS_METADATA_KEY] = stored
    else:
        source_metadata.pop(BLOCK_REVISIONS_METADATA_KEY, None)

    source_container.upsert_item(source_message_doc)


def _load_collaboration_image_revision_message(user_id, conversation_id, message_id):
    """Return a shared image message together with the source image that holds its bytes.

    A shared image is a mirror. Its bytes live on the source message in the personal container,
    which is what the owner's own view, the export and the collaboration image route all read,
    so a revision has to be applied there rather than to the mirror.

    Participation rather than mere visibility is required, matching the diagram routes: editing
    an image changes what everyone in the thread sees, so it is not something a pending invitee
    should be able to do.
    """
    conversation_doc = get_collaboration_conversation(conversation_id)
    assert_user_can_participate_in_collaboration_conversation(user_id, conversation_doc)

    message_doc = get_collaboration_message(message_id)
    if str(message_doc.get('conversation_id') or '').strip() != str(conversation_id or '').strip():
        raise CosmosResourceNotFoundError(message='Collaborative image not found')

    metadata = message_doc.get('metadata', {}) if isinstance(message_doc.get('metadata'), dict) else {}
    roles = {
        str(message_doc.get('role') or '').strip().lower(),
        str(metadata.get('source_role') or '').strip().lower(),
    }
    if 'image' not in roles:
        raise PublicValueError('That message is not an image')

    source_conversation_id = str(metadata.get('source_conversation_id') or '').strip()
    source_message_id = str(metadata.get('source_message_id') or '').strip()
    if not source_conversation_id or not source_message_id:
        raise CosmosResourceNotFoundError(message='Source image not found')

    source_doc, complete_content = get_complete_image_content(
        cosmos_messages_container,
        source_conversation_id,
        source_message_id,
    )

    return {
        'conversation': conversation_doc,
        'message': message_doc,
        'source': source_doc,
        'source_conversation_id': source_conversation_id,
        'content': complete_content,
    }


def _answer_saved_collaboration_image(conversation_id, message_id, user_id, answer):
    """Tell the other participants about a change to a saved image, and answer the one who made it.

    The item holds the change, so neither stored copy of the message is written.
    """
    if not answer.get('replayed'):
        COLLABORATION_EVENT_REGISTRY.publish(
            conversation_id,
            _build_collaboration_event(
                conversation_id,
                'collaboration.message.image_revised',
                {
                    'message_id': message_id,
                    'image_revisions': make_json_serializable(_without_places(answer['image_revisions'])),
                    'image_url': answer['image_url'],
                    'updated_by_user_id': user_id,
                },
            ),
        )
    return jsonify({
        **answer, 'message_id': message_id, 'conversation_id': conversation_id,
        'image_revisions': make_json_serializable(answer['image_revisions']),
    }), 200


def _without_places(revisions):
    """Versions for everyone at once. Where one was made is worded for a single reader, so it is left out."""
    return {
        **revisions,
        'revisions': [
            {key: value for key, value in revision.items() if key != 'made_in'}
            for revision in revisions.get('revisions') or []
        ],
        **({'artifact': {**revisions['artifact'], 'complete': False}} if revisions.get('artifact') else {}),
    }


def _save_collaboration_image_revisions(
    conversation_id,
    message_id,
    message_doc,
    source_doc,
    user_id,
):
    """Persist an edited shared image to its source, mirror it, and tell the other readers.

    The source is written first because it is the authoritative copy: the bytes, the owner's own
    view and the export all come from it, and the collaboration image route reads it directly.
    The mirror then receives a copy of the revision map so the shared thread can draw the history
    and address the image by revision without a second lookup.

    Should the mirror write fail, the shared view degrades to the untagged image URL, which the
    image route answers with whatever version is current -- so participants still see the edit
    rather than silently seeing the version it replaced.
    """
    cosmos_messages_container.upsert_item(source_doc)

    source_metadata = source_doc.get('metadata') if isinstance(source_doc.get('metadata'), dict) else {}
    stored = (source_metadata or {}).get(IMAGE_REVISIONS_METADATA_KEY)

    metadata = message_doc.setdefault('metadata', {})
    if not isinstance(metadata, dict):
        metadata = {}
        message_doc['metadata'] = metadata
    if stored:
        metadata[IMAGE_REVISIONS_METADATA_KEY] = stored
    else:
        metadata.pop(IMAGE_REVISIONS_METADATA_KEY, None)

    cosmos_collaboration_messages_container.upsert_item(message_doc)
    note_block_changed(source_doc, IMAGE_KIND, 0)

    revisions = serialize_image_revisions(read_image_revisions(source_doc))
    COLLABORATION_EVENT_REGISTRY.publish(
        conversation_id,
        _build_collaboration_event(
            conversation_id,
            'collaboration.message.image_revised',
            {
                'message_id': message_id,
                'image_revisions': make_json_serializable(revisions),
                'image_url': build_collaboration_image_url(
                    conversation_id, message_id, message_doc
                ),
                'updated_by_user_id': user_id,
            },
        ),
    )
    return revisions


def _answer_stored_collaboration_image_submission(
    submission,
    conversation_id,
    message_id,
    source_doc,
):
    """Answer a shared image request its submission id shows was already handled, or return None.

    The shared counterpart of the personal route's check. It answers from the source image,
    which holds the transcript and the versions, so a retry that raced the request it repeats
    sees what that request stored rather than the mirror as it was loaded.
    """
    if submission == SUBMISSION_CONFLICT:
        return jsonify({
            'error': SUBMISSION_CONFLICT_MESSAGE,
            'code': SUBMISSION_CONFLICT_CODE,
        }), 409
    if submission != SUBMISSION_REPLAY:
        return None
    stored_entry = read_image_revisions(source_doc)
    current_revision = resolve_current_image_revision(stored_entry) or {}
    return jsonify({
        'success': True,
        'message_id': message_id,
        'conversation_id': conversation_id,
        'method': current_revision.get('method') or '',
        'model_deployment_name': current_revision.get('model') or '',
        # Only a stored version picks the URL. Without one the source's own content -- the
        # owner's copy -- would come back in its place, and never belongs in a shared reply.
        'image_url': build_collaboration_image_url(
            conversation_id, message_id, source_doc if current_revision else None
        ),
        'image_revisions': make_json_serializable(serialize_image_revisions(stored_entry)),
        'replayed': True,
    }), 200


def _load_collaboration_block_revision_message(user_id, conversation_id, message_id):
    """Return the shared message a block revision request targets, authorizing the caller.

    Participation rather than mere visibility is required, matching the mask route: editing a
    diagram changes what everyone in the thread sees, so it is not something a pending invitee
    should be able to do.
    """
    conversation_doc = get_collaboration_conversation(conversation_id)
    assert_user_can_participate_in_collaboration_conversation(user_id, conversation_doc)

    message_doc = get_collaboration_message(message_id)
    if str(message_doc.get('conversation_id') or '').strip() != str(conversation_id or '').strip():
        raise CosmosResourceNotFoundError(message='Collaborative message not found')

    return message_doc


def _open_collaboration_saved_block(user_id, conversation_id, message_doc, data):
    """The saved item behind the block a request names, or None for a block that isn't saved.

    The copy in the shared thread can lag behind a save made just now on the message it mirrors, so a
    block that looks unsaved is checked there too. Editing the copy alone would undo that save.
    """
    if not has_saved_blocks(message_doc):
        adopt_saved_blocks(message_doc)
    if not has_saved_blocks(message_doc):
        return None
    return open_saved_block(
        user_id, message_doc, data.get('block_kind'), data.get('block_index'), data.get('source_hash') or '',
        conversation=get_collaboration_conversation(conversation_id), shared=True,
        expected_version=data.get('expected_version'),
    )


def _save_collaboration_block_revisions(
    conversation_id, message_id, message_doc, user_id, *, saved_block=None, block=None,
):
    """Persist an edited shared message, mirror it to its source, and tell the other readers."""
    conversation = get_collaboration_conversation(conversation_id)
    if saved_block is not None:
        # The item holds the change. Every participant reads it from there.
        message_doc = saved_block.save(message_doc)
        answered = shown_block_revisions(message_doc, user_id, conversation)
        message_doc = get_collaboration_message(message_id)
        revisions = shown_block_revisions(message_doc, user_id, conversation)
    else:
        cosmos_collaboration_messages_container.upsert_item(message_doc)
        _sync_collaboration_block_revisions_to_source(message_doc)
        note_block_changed(message_doc, (block or {}).get('block_kind'), (block or {}).get('block_index'))
        revisions = answered = shown_block_revisions(message_doc, user_id, conversation)
    COLLABORATION_EVENT_REGISTRY.publish(
        conversation_id,
        _build_collaboration_event(
            conversation_id,
            'collaboration.message.block_revised',
            {
                'message_id': message_id,
                'block_revisions': make_json_serializable(revisions),
                'updated_by_user_id': user_id,
            },
        ),
    )
    return answered


def _read_collaboration_expected_revision_count(data):
    """Return the caller's view of how many revisions exist, or None when it did not say."""
    if 'expected_revision_count' not in data:
        return None
    value = data.get('expected_revision_count')
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BlockRevisionError('expected_revision_count must be a non-negative integer')
    return value


def _find_collaboration_originating_request(conversation_id, message_doc):
    """Return the request that produced a shared message, for grounding a diagram edit.

    The nearest preceding human message in the shared thread. Only that one message is used, and
    it is passed to the model as background rather than as instructions — sending a whole shared
    conversation to redraw one flowchart would be expensive and would hand the model a great
    deal of other people's writing. A message copied in already deleted is skipped.

    Best effort: an edit works perfectly well with no grounding at all, so a failure here is
    swallowed rather than failing the edit.
    """
    timestamp = str((message_doc or {}).get('timestamp') or '').strip()
    if not timestamp:
        return ''
    try:
        rows = list(cosmos_collaboration_messages_container.query_items(
            query=(
                'SELECT TOP 1 c.content FROM c '
                'WHERE c.conversation_id = @conversation_id '
                "AND c.role = 'user' AND c.timestamp < @timestamp "
                f'AND {NOT_SOFT_DELETED_COSMOS_FILTER} '
                'ORDER BY c.timestamp DESC'
            ),
            parameters=[
                {'name': '@conversation_id', 'value': conversation_id},
                {'name': '@timestamp', 'value': timestamp},
            ],
            partition_key=conversation_id,
        ))
    except Exception as exc:
        log_event(
            f'[COLLABORATION_BLOCK_REVISION] Could not read the originating request: {exc}',
            level=logging.WARNING,
            debug_only=True,
        )
        return ''
    return str((rows[0] or {}).get('content') or '').strip() if rows else ''


def register_route_backend_collaboration(bp):
    @bp.after_request
    def public_collaboration_json_response(response):
        if response.is_json:
            response.set_data(current_app.json.dumps(strip_private_chat_checks(response.get_json())))
        return response

    @bp.route('/api/collaboration/file-approvals', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def list_generated_file_approvals_api():
        """List generated files staged in shared conversations that this user may release."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            approvals = list_pending_generated_file_approvals_for_user(current_user['user_id'])
            return jsonify({'approvals': approvals})
        except PermissionError as exc:
            log_event(
                f'[GENERATED_FILE_APPROVALS] Permission denied while listing pending file approvals: {exc}',
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Permission denied'}), 403
        except Exception as exc:
            log_event(
                f'[GENERATED_FILE_APPROVALS] Failed to list pending file approvals: {exc}',
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load pending file approvals'}), 500

    @bp.route(
        '/api/collaboration/file-approvals/<source_conversation_id>/<artifact_message_id>/<decision>',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def resolve_generated_file_approval_api(source_conversation_id, artifact_message_id, decision):
        """Approve or deny one generated file staged in a shared conversation."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            normalized_decision = str(decision or '').strip().lower()
            if normalized_decision not in ('approve', 'deny'):
                return jsonify({'error': 'Decision must be approve or deny'}), 400

            updated_message = resolve_generated_file_approval_for_user(
                user_id=current_user['user_id'],
                source_conversation_id=source_conversation_id,
                artifact_message_id=artifact_message_id,
                decision='approved' if normalized_decision == 'approve' else 'denied',
            )
            message_metadata = updated_message.get('metadata') or {}
            return jsonify({
                'artifact_message_id': updated_message.get('id'),
                'approval_state': message_metadata.get('generated_artifact_approval_state'),
                'resolved_by_name': message_metadata.get('generated_artifact_approval_resolved_by_name'),
                'resolved_at': message_metadata.get('generated_artifact_approval_resolved_at'),
            })
        except LookupError:
            return jsonify({'error': 'Generated file approval not found'}), 404
        except PermissionError as exc:
            log_event(
                f'[GENERATED_FILE_APPROVALS] Permission denied while resolving file approval: {exc}',
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Permission denied'}), 403
        except ValueError as exc:
            log_event(
                f'[GENERATED_FILE_APPROVALS] Invalid request while resolving file approval: {exc}',
                level=logging.WARNING,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Invalid request'}), 400
        except Exception as exc:
            log_event(
                f'[GENERATED_FILE_APPROVALS] Failed to resolve file approval: {exc}',
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to resolve the file approval'}), 500

    @bp.route('/api/collaboration/conversations', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def list_collaboration_conversations_api():
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            scope_filter = str(request.args.get('scope') or 'all').strip().lower()
            include_pending = str(request.args.get('include_pending', 'true')).strip().lower() != 'false'
            conversations = []

            if scope_filter in ('all', 'personal'):
                for conversation_doc, user_state in list_personal_collaboration_conversations_for_user(current_user['user_id']):
                    serialized = serialize_collaboration_conversation(
                        conversation_doc,
                        current_user_id=current_user['user_id'],
                        user_state=user_state,
                    )
                    if include_pending or serialized.get('membership_status') != MEMBERSHIP_STATUS_PENDING:
                        conversations.append(serialized)

            if scope_filter in ('all', 'group'):
                for conversation_doc, user_state in list_group_collaboration_conversations_for_user(current_user['user_id']):
                    serialized = serialize_collaboration_conversation(
                        conversation_doc,
                        current_user_id=current_user['user_id'],
                        user_state=user_state,
                    )
                    if include_pending or serialized.get('membership_status') != MEMBERSHIP_STATUS_PENDING:
                        conversations.append(serialized)

            conversations.sort(
                key=lambda item: item.get('updated_at') or item.get('created_at') or '',
                reverse=True,
            )
            return jsonify({'conversations': conversations}), 200
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='list_collaboration_conversations_api')}), 403
        except Exception as exc:
            log_event(
                f'[COLLABORATION] Failed to list conversations: {exc}',
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load collaborative conversations'}), 500

    @bp.route('/api/collaboration/conversations', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def create_collaboration_conversation_api():
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            conversation_type = str(data.get('conversation_type') or '').strip().lower()
            title = str(data.get('title') or '').strip()

            if conversation_type == 'personal':
                participants_to_invite = _normalize_participant_payload(data.get('participants', []))
                conversation_doc, user_states = create_personal_collaboration_conversation_record(
                    title=title,
                    creator_user=current_user,
                    invited_participants=participants_to_invite,
                )
                creator_state = next(
                    (state for state in user_states if state.get('user_id') == current_user['user_id']),
                    None,
                )
                serialized = serialize_collaboration_conversation(
                    conversation_doc,
                    current_user_id=current_user['user_id'],
                    user_state=creator_state,
                )
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.created',
                        {'conversation': serialized},
                    ),
                )
                return jsonify({'conversation': serialized}), 201

            if conversation_type == 'group':
                group_id = str(data.get('group_id') or '').strip()
                participants_to_invite = _normalize_participant_payload(data.get('participants', []))
                if not group_id:
                    try:
                        group_id = require_active_group(
                            current_user['user_id'],
                            allowed_roles=('Owner', 'Admin', 'DocumentManager', 'User'),
                        )
                    except ValueError:
                        return jsonify({'error': 'group_id is required for group collaborative conversations'}), 400
                    except LookupError:
                        return jsonify({'error': 'Group not found'}), 404
                    except PermissionError:
                        return jsonify({'error': 'Access denied'}), 403

                group_doc = find_group_by_id(group_id)
                if not group_doc:
                    return jsonify({'error': 'Group not found'}), 404

                assert_group_role(
                    current_user['user_id'],
                    group_id,
                    allowed_roles=('Owner', 'Admin', 'DocumentManager', 'User'),
                )
                allowed, reason = check_group_status_allows_operation(group_doc, 'chat')
                if not allowed:
                    return jsonify({'error': reason}), 403

                conversation_doc, user_states = create_group_collaboration_conversation_record(
                    title=title,
                    creator_user=current_user,
                    group_doc=group_doc,
                    invited_participants=participants_to_invite,
                )
                creator_state = next(
                    (state for state in user_states if state.get('user_id') == current_user['user_id']),
                    None,
                )
                serialized = serialize_collaboration_conversation(
                    conversation_doc,
                    current_user_id=current_user['user_id'],
                    user_state=creator_state,
                )
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.created',
                        {'conversation': serialized},
                    ),
                )
                return jsonify({'conversation': serialized}), 201

            return jsonify({'error': 'conversation_type must be personal or group'}), 400
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='create_collaboration_conversation_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='create_collaboration_conversation_api')}), 400
        except Exception as exc:
            log_event(
                f'[COLLABORATION] Failed to create conversation: {exc}',
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to create collaborative conversation'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_collaboration_conversation_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            access_context = assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=True,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=access_context.get('user_state'),
            )
            return jsonify({'conversation': serialized}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='get_collaboration_conversation_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to load conversation", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load collaborative conversation'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/invite-response', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def respond_to_collaboration_invite_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            action = str(data.get('action') or '').strip().lower()
            if action not in ('accept', 'decline'):
                return jsonify({'error': 'action must be accept or decline'}), 400

            conversation_doc, user_state, participant_record = record_personal_invite_response(
                conversation_id,
                current_user['user_id'],
                action,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=user_state,
            )
            event_type = 'collaboration.invite.accepted' if action == 'accept' else 'collaboration.invite.declined'
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    event_type,
                    {
                        'conversation': serialized,
                        'participant': participant_record,
                    },
                ),
            )
            return jsonify({'conversation': serialized}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except (LookupError, PermissionError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='respond_to_collaboration_invite_api')}), 403 if isinstance(exc, PermissionError) else 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to respond to invite", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update invite response'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/members', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def invite_collaboration_members_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            participants_to_add = _normalize_participant_payload(
                data.get('participants', data.get('participant'))
            )
            if not participants_to_add:
                return jsonify({'error': 'participants are required'}), 400

            conversation_doc, state_docs = invite_personal_collaboration_participants(
                conversation_id,
                current_user['user_id'],
                participants_to_add,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
            )
            invited_participants = []
            for state_doc in state_docs:
                invited_participants.append({
                    'user_id': state_doc.get('user_id'),
                    'display_name': state_doc.get('user_display_name'),
                    'email': state_doc.get('user_email'),
                    'membership_status': state_doc.get('membership_status'),
                })
            if invited_participants:
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_id,
                    _build_collaboration_event(
                        conversation_id,
                        'collaboration.member.invited',
                        {
                            'conversation': serialized,
                            'participants': invited_participants,
                        },
                    ),
                )
            return jsonify({'conversation': serialized, 'invited_participants': invited_participants}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='invite_collaboration_members_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='invite_collaboration_members_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to invite members", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to invite collaborative conversation members'}), 500

    @bp.route('/api/collaboration/conversations/from-personal/<conversation_id>/members', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def convert_personal_conversation_to_collaboration_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            participants_to_add = _normalize_participant_payload(
                data.get('participants', data.get('participant'))
            )
            if not participants_to_add:
                return jsonify({'error': 'participants are required'}), 400

            conversation_doc, invited_state_docs, created_new, _ = ensure_personal_collaboration_for_legacy_conversation(
                conversation_id,
                current_user,
                invited_participants=participants_to_add,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
            )
            invited_participants = [
                {
                    'user_id': state_doc.get('user_id'),
                    'display_name': state_doc.get('user_display_name'),
                    'email': state_doc.get('user_email'),
                    'membership_status': state_doc.get('membership_status'),
                }
                for state_doc in invited_state_docs
            ]

            if created_new:
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.created',
                        {'conversation': serialized, 'source_conversation_id': conversation_id},
                    ),
                )

            if invited_participants:
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.member.invited',
                        {
                            'conversation': serialized,
                            'participants': invited_participants,
                            'source_conversation_id': conversation_id,
                        },
                    ),
                )

            return jsonify({
                'conversation': serialized,
                'invited_participants': invited_participants,
                'created': created_new,
                'source_conversation_id': conversation_id,
            }), 201 if created_new else 200
        except M365ApprovalRequired as error:
            return jsonify({**error.payload, 'type': 'm365_approval_required'}), 409
        except M365PolicyError as error:
            return jsonify(error.payload), 409
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='convert_personal_conversation_to_collaboration_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to convert personal conversation", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to convert conversation to collaborative conversation'}), 500

    @bp.route('/api/collaboration/conversations/from-group/<conversation_id>/members', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def convert_group_conversation_to_collaboration_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            participants_to_add = _normalize_participant_payload(
                data.get('participants', data.get('participant'))
            )
            if not participants_to_add:
                return jsonify({'error': 'participants are required'}), 400

            conversation_doc, invited_state_docs, created_new, _ = ensure_group_collaboration_for_legacy_conversation(
                conversation_id,
                current_user,
                invited_participants=participants_to_add,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=get_user_state_or_none(current_user['user_id'], conversation_doc.get('id')),
            )
            invited_participants = [
                {
                    'user_id': state_doc.get('user_id'),
                    'display_name': state_doc.get('user_display_name'),
                    'email': state_doc.get('user_email'),
                    'membership_status': state_doc.get('membership_status'),
                }
                for state_doc in invited_state_docs
            ]

            if created_new:
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.created',
                        {'conversation': serialized, 'source_conversation_id': conversation_id},
                    ),
                )

            if invited_participants:
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_doc.get('id'),
                    _build_collaboration_event(
                        conversation_doc.get('id'),
                        'collaboration.member.invited',
                        {
                            'conversation': serialized,
                            'participants': invited_participants,
                            'source_conversation_id': conversation_id,
                        },
                    ),
                )

            return jsonify({
                'conversation': serialized,
                'invited_participants': invited_participants,
                'created': created_new,
                'source_conversation_id': conversation_id,
            }), 201 if created_new else 200
        except M365ApprovalRequired as error:
            return jsonify({**error.payload, 'type': 'm365_approval_required'}), 409
        except M365PolicyError as error:
            return jsonify(error.payload), 409
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='convert_group_conversation_to_collaboration_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='convert_group_conversation_to_collaboration_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to convert group conversation", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to convert group conversation to collaborative conversation'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/members/<member_user_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def remove_collaboration_member_api(conversation_id, member_user_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc, removed_participant = remove_personal_collaboration_member(
                conversation_id,
                current_user['user_id'],
                member_user_id,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.member.removed',
                    {
                        'conversation': serialized,
                        'participant': removed_participant,
                    },
                ),
            )
            return jsonify({'conversation': serialized, 'removed_participant': removed_participant}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='remove_collaboration_member_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='remove_collaboration_member_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to remove member", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to remove collaborative conversation member'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/members/<member_user_id>/role', methods=['PUT'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def update_collaboration_member_role_api(conversation_id, member_user_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            new_role = str(data.get('role') or '').strip().lower()
            if not new_role:
                return jsonify({'error': 'role is required'}), 400

            conversation_doc, updated_participant = update_personal_collaboration_member_role(
                conversation_id,
                current_user['user_id'],
                member_user_id,
                new_role,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.member.role_updated',
                    {
                        'conversation': serialized,
                        'participant': updated_participant,
                    },
                ),
            )
            return jsonify({'conversation': serialized, 'participant': updated_participant}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='update_collaboration_member_role_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='update_collaboration_member_role_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to update member role", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update collaborative conversation role'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>', methods=['PUT'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def update_collaboration_conversation_title_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            new_title = str(data.get('title') or '').strip()
            if not new_title:
                return jsonify({'error': 'Title is required'}), 400

            conversation_doc = update_personal_collaboration_title(
                conversation_id,
                current_user['user_id'],
                new_title,
            )
            serialized = serialize_collaboration_conversation(
                conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.updated',
                    {'conversation': serialized},
                ),
            )
            return jsonify(serialized), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='update_collaboration_conversation_title_api')}), 403
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='update_collaboration_conversation_title_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to update title", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update collaborative conversation'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/pin', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def toggle_collaboration_conversation_pin_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            _, user_state = toggle_personal_collaboration_pin(conversation_id, current_user['user_id'])
            return jsonify({'success': True, 'is_pinned': bool(user_state.get('is_pinned', False))}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='toggle_collaboration_conversation_pin_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to toggle pin", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to toggle collaborative pin status'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/hide', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def toggle_collaboration_conversation_hide_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            _, user_state = toggle_personal_collaboration_hide(conversation_id, current_user['user_id'])
            return jsonify({'success': True, 'is_hidden': bool(user_state.get('is_hidden', False))}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='toggle_collaboration_conversation_hide_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to toggle hide", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to toggle collaborative hide status'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/delete-action', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def collaboration_delete_action_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            action = str(data.get('action') or '').strip().lower()
            new_owner_user_id = str(data.get('new_owner_user_id') or '').strip() or None

            if action == 'delete':
                conversation_doc = get_collaboration_conversation(conversation_id)
                serialized = serialize_collaboration_conversation(
                    conversation_doc,
                    current_user_id=current_user['user_id'],
                    user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
                )
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_id,
                    _build_collaboration_event(
                        conversation_id,
                        'collaboration.deleted',
                        {
                            'conversation': serialized,
                            'deleted_by_user_id': current_user['user_id'],
                        },
                    ),
                )
                delete_personal_collaboration_conversation(
                    conversation_id, current_user['user_id'],
                    delete_orchestration_backing=delete_orchestration_backing,
                )
                return jsonify({'success': True, 'action': 'delete', 'conversation_id': conversation_id}), 200

            if action == 'leave':
                conversation_doc, removed_participant, promoted_participant = leave_personal_collaboration_conversation(
                    conversation_id,
                    current_user['user_id'],
                    new_owner_user_id=new_owner_user_id,
                )
                serialized = serialize_collaboration_conversation(
                    conversation_doc,
                    current_user_id=current_user['user_id'],
                    user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
                )
                COLLABORATION_EVENT_REGISTRY.publish(
                    conversation_id,
                    _build_collaboration_event(
                        conversation_id,
                        'collaboration.member.removed',
                        {
                            'conversation': serialized,
                            'participant': removed_participant,
                            'promoted_participant': promoted_participant,
                        },
                    ),
                )
                return jsonify({
                    'success': True,
                    'action': 'leave',
                    'conversation': serialized,
                    'removed_participant': removed_participant,
                    'promoted_participant': promoted_participant,
                }), 200

            return jsonify({'error': 'action must be delete or leave'}), 400
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='collaboration_delete_action_api')}), 403
        except (LookupError, ValueError) as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='collaboration_delete_action_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to complete delete action", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update collaborative conversation membership'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/messages', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_collaboration_messages_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=True,
            )
            _recover_collaboration_chat_attempts(conversation_doc, current_user['user_id'])
            event_cursor = COLLABORATION_EVENT_REGISTRY.get_session(conversation_id).get_event_cursor()
            messages = [serialize_collaboration_message(doc) for doc in list_collaboration_messages(conversation_id)]
            messages = refresh_azure_maps_message_citations(messages, current_user['user_id'])
            messages = sanitize_saved_analysis_messages(messages, current_user['user_id'])
            attach_generated_file_approval_state(messages, current_user['user_id'])
            messages = hydrate_saved_blocks(messages, current_user['user_id'], conversation_doc, remember=True)
            messages = hydrate_m365_pending_action_cards(messages, current_user['user_id'], conversation_id)
            messages = public_history_messages(messages, current_user['user_id'])
            return jsonify({'messages': messages, 'event_cursor': event_cursor}), 200
        except ChatRetryError as error:
            return jsonify({'error': error.public_message, 'code': error.code}), error.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except (AzureError, TypeError):
            return jsonify({
                'error': 'Saved shared response state could not be confirmed. Please reload.',
                'code': 'chat_attempt_storage_unavailable',
            }), 503
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='get_collaboration_messages_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to load messages", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load collaborative conversation messages'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/generated-documents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def list_collaboration_generated_documents_api(conversation_id):
        """List the documents agents generated in this conversation, and which the reader may download."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=False,
            )
            settings = get_settings()
            documents = []
            for document in collect_generated_documents(list_collaboration_messages(conversation_id)):
                documents.append({
                    'document_id': document['document_id'],
                    'file_name': document['file_name'],
                    'workspace_scope': document['workspace_scope'],
                    'preview': document['preview'],
                    'message_id': document['message_id'],
                    'created_at': document['created_at'],
                    'can_download': can_download_generated_document(
                        current_user['user_id'], document, settings=settings,
                    ),
                })
            return jsonify({'documents': documents}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            log_event(
                "[COLLABORATION] Permission denied while listing generated documents", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.WARNING,
            )
            return jsonify({'error': 'You do not have access to this conversation'}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to list generated documents", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to list generated documents'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/generated-documents/<document_id>/download',
        methods=['GET'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def download_collaboration_generated_document_api(conversation_id, document_id):
        """Download a document an agent generated in this conversation, under its workspace's rules."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=False,
            )
            # Only a document this conversation produced can be fetched through it.
            document = next(
                (
                    candidate
                    for candidate in collect_generated_documents(list_collaboration_messages(conversation_id))
                    if candidate['document_id'] == document_id
                ),
                None,
            )
            if not document:
                return jsonify({'error': 'Document not found'}), 404
            try:
                document_record, group_id = authorize_generated_document_download(
                    current_user['user_id'], document,
                )
            except LookupError:
                return jsonify({'error': 'Document not found or access denied'}), 404
            return build_document_download_response(
                document_record,
                user_id=current_user['user_id'],
                group_id=group_id,
            )
        except FileNotFoundError:
            return jsonify({'error': 'This document is not available yet.'}), 404
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            log_event(
                "[COLLABORATION] Permission denied while downloading a generated document", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.WARNING,
            )
            return jsonify({'error': 'You do not have permission to download this document'}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to download generated document", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Unable to download document'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/messages/<message_id>/mask', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def mask_collaboration_message_api(conversation_id, message_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            action = str(data.get('action') or '').strip()
            if action not in SUPPORTED_MESSAGE_MASK_ACTIONS:
                return jsonify({'error': 'Invalid action'}), 400

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
            )

            message_doc = get_collaboration_message(message_id)
            if str(message_doc.get('conversation_id') or '').strip() != str(conversation_id or '').strip():
                return jsonify({'error': 'Collaborative message not found'}), 404
            # A copy of a message deleted before the conversation was shared. Unmasking it would
            # reveal deleted content, and the sync below would unmask the original too.
            if is_soft_deleted_message(message_doc):
                return jsonify({'error': 'Collaborative message not found'}), 404

            _assert_user_can_mask_collaboration_message(current_user['user_id'], message_doc)
            user_display_name = resolve_mask_display_name(current_user)

            try:
                apply_message_mask_action(
                    message_doc,
                    action,
                    data.get('selection', {}),
                    current_user['user_id'],
                    user_display_name,
                )
            except ValueError as exc:
                return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='mask_collaboration_message_api')}), 400

            cosmos_collaboration_messages_container.upsert_item(message_doc)
            _sync_collaboration_mask_metadata_to_source(message_doc)

            serialized_message = serialize_collaboration_message(message_doc)
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.message.masked',
                    {
                        'message_id': message_id,
                        'message': serialized_message,
                        'masked': message_doc.get('metadata', {}).get('masked', False),
                        'masked_ranges': message_doc.get('metadata', {}).get('masked_ranges', []),
                        'updated_by_user_id': current_user['user_id'],
                    },
                ),
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'masked': message_doc.get('metadata', {}).get('masked', False),
                'masked_ranges': message_doc.get('metadata', {}).get('masked_ranges', []),
                'message': serialized_message,
            }), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='mask_collaboration_message_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_MASKING] Failed to update mask state", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update shared message mask state'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/block-revision',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def add_collaboration_block_revision_api(conversation_id, message_id):
        """Record a new version of one diagram in a shared message and make it the current one.

        The shared counterpart of the personal route in ``route_backend_chats.py``. A shared
        conversation keeps its messages in a different container, so the two cannot be one
        route; what they must share is the storage rules, which both take from
        ``functions_message_block_revisions``.
        """
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            origin = data.get('origin') or ORIGIN_MANUAL
            # Only a human-driven edit is recorded here. An AI-authored revision is written by
            # the assist route, which is the only place that knows a model produced the source.
            if origin not in (ORIGIN_MANUAL, ORIGIN_CONTROL):
                return jsonify({'error': 'Unsupported revision origin'}), 400

            message_doc = _load_collaboration_block_revision_message(
                current_user['user_id'], conversation_id, message_id
            )
            saved_block = _open_collaboration_saved_block(
                current_user['user_id'], conversation_id, message_doc, data
            )

            try:
                apply_block_revision(
                    message_doc,
                    data.get('block_kind'),
                    data.get('block_index'),
                    data.get('source'),
                    data.get('source_hash') or '',
                    original_source=data.get('original_source') or '',
                    author_id=current_user['user_id'],
                    author_name=resolve_mask_display_name(current_user),
                    origin=origin,
                    note=data.get('note') or '',
                    expected_revision_count=None if saved_block else _read_collaboration_expected_revision_count(data),
                )
            except BlockRevisionConflictError as exc:
                return jsonify({
                    'error': str(exc),
                    'block_revisions': make_json_serializable(shown_block_revisions(
                        message_doc, current_user['user_id'], get_collaboration_conversation(conversation_id),
                    )),
                }), 409
            except BlockRevisionError as exc:
                return jsonify({'error': str(exc)}), 400

            revisions = _save_collaboration_block_revisions(
                conversation_id, message_id, message_doc, current_user['user_id'],
                saved_block=saved_block, block=data,
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'block_revisions': make_json_serializable(revisions),
            }), 200
        except SavedBlockError as refusal:
            return jsonify(make_json_serializable(refusal.payload)), refusal.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='add_collaboration_block_revision_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_BLOCK_REVISION] Failed to store a revision", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update the shared diagram'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/block-revision/current',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def set_collaboration_block_revision_api(conversation_id, message_id):
        """Point one diagram in a shared message at a different one of its stored versions."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            revision_id = str(data.get('revision_id') or '').strip()
            if not revision_id:
                return jsonify({'error': 'revision_id is required'}), 400

            message_doc = _load_collaboration_block_revision_message(
                current_user['user_id'], conversation_id, message_id
            )
            saved_block = _open_collaboration_saved_block(
                current_user['user_id'], conversation_id, message_doc, data
            )

            try:
                set_current_revision(
                    message_doc,
                    data.get('block_kind'),
                    data.get('block_index'),
                    revision_id,
                    data.get('source_hash') or '',
                )
            except BlockRevisionError as exc:
                return jsonify({'error': str(exc)}), 400

            revisions = _save_collaboration_block_revisions(
                conversation_id, message_id, message_doc, current_user['user_id'],
                saved_block=saved_block, block=data,
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'block_revisions': make_json_serializable(revisions),
            }), 200
        except SavedBlockError as refusal:
            return jsonify(make_json_serializable(refusal.payload)), refusal.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='set_collaboration_block_revision_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_BLOCK_REVISION] Failed to restore a revision", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update the shared diagram'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/block-revision/assist',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def assist_collaboration_block_revision_api(conversation_id, message_id):
        """Ask the model to change one diagram in a shared message.

        As on the personal route, the model is given the diagram's current source, that
        diagram's own sub-conversation and the request that produced it — never the
        conversation. In a shared thread that matters more rather than less: the surrounding
        messages belong to other people.
        """
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            try:
                instruction = normalize_instruction(data.get('instruction'))
            except BlockAssistError as exc:
                return jsonify({'error': str(exc)}), 400

            block_kind = data.get('block_kind')
            block_index = data.get('block_index')
            source_hash = data.get('source_hash') or ''
            original_source = data.get('original_source') or ''

            # Validated before the model is called: a malformed request is the caller's fault
            # and should say so rather than costing a completion first.
            try:
                validate_block_kind(block_kind)
                validate_block_index(block_index)
                validate_source_hash(source_hash, required=True)
            except BlockRevisionError as exc:
                return jsonify({'error': str(exc)}), 400
            try:
                submission_id = normalize_submission_id(data.get('submission_id'))
            except SubmissionIdError as exc:
                return jsonify({'error': str(exc)}), 400

            # What the block is called in anything the reader sees, so an error about a chart
            # does not tell them their diagram is broken.
            block_noun = 'chart' if block_kind == 'simplechart' else 'diagram'

            message_doc = _load_collaboration_block_revision_message(
                current_user['user_id'], conversation_id, message_id
            )
            saved_block = _open_collaboration_saved_block(
                current_user['user_id'], conversation_id, message_doc, data
            )

            entry = read_block_entry(message_doc, block_kind, block_index, source_hash)
            current_source = current_block_source(entry, fallback=original_source)
            if not current_source:
                return jsonify({'error': f'The {block_noun} source is required'}), 400

            # Checked only once participation is established, and only against this block's own
            # sub-conversation. A retry of a request already answered is answered from what was
            # stored: no second completion, no second revision and no second event for the room.
            submission = classify_submission(
                (entry or {}).get('chat'), submission_id, instruction, BLOCK_MAX_CHAT_CONTENT_LENGTH
            )
            if submission == SUBMISSION_CONFLICT:
                return jsonify({
                    'error': SUBMISSION_CONFLICT_MESSAGE,
                    'code': SUBMISSION_CONFLICT_CODE,
                }), 409
            if submission == SUBMISSION_REPLAY:
                return jsonify({
                    'success': True,
                    'message_id': message_id,
                    'conversation_id': conversation_id,
                    'source': current_source,
                    'block_revisions': make_json_serializable(shown_block_revisions(
                        message_doc, current_user['user_id'], get_collaboration_conversation(conversation_id),
                    )),
                    'replayed': True,
                }), 200
            try:
                # The model is the asking participant's own: the one their request names,
                # bound for them, or the default when it names none. Never another
                # participant's model.
                result = request_block_edit(
                    get_settings(),
                    current_source,
                    instruction,
                    chat_turns=read_block_chat(entry),
                    originating_request=_find_collaboration_originating_request(
                        conversation_id, message_doc
                    ),
                    block_kind=block_kind,
                    user_id=current_user['user_id'],
                    model_selection=read_model_selection(data),
                )
            except BlockAssistError as exc:
                # The provider's status and codes and the kind of model connection go to the
                # log; the reader gets the generic message.
                log_event(
                    f'[COLLABORATION_BLOCK_REVISION] Ask AI could not update the {block_noun}.',
                    extra={
                        'message_id': message_id,
                        'user_id': current_user['user_id'],
                        'conversation_id': conversation_id,
                        **exc.log_fields(),
                    },
                    level=logging.WARNING,
                )
                return jsonify({
                    'error': assist_reader_message(exc.code, block_kind), 'code': exc.code,
                }), exc.http_status

            try:
                # The revision is written first, so a model reply that is not a storable diagram
                # leaves no transcript behind describing an edit that never happened.
                apply_block_revision(
                    message_doc,
                    block_kind,
                    block_index,
                    result['source'],
                    source_hash,
                    original_source=original_source,
                    author_id=current_user['user_id'],
                    author_name=resolve_mask_display_name(current_user),
                    origin=ORIGIN_AI,
                    note=instruction,
                    expected_revision_count=None if saved_block else _read_collaboration_expected_revision_count(data),
                )
                append_block_chat_turn(
                    message_doc, block_kind, block_index, 'user', instruction, source_hash,
                    submission_id=submission_id,
                )
                append_block_chat_turn(
                    message_doc, block_kind, block_index, 'assistant', result['source'], source_hash,
                    submission_id=submission_id,
                )
            except BlockRevisionConflictError as exc:
                return jsonify({
                    'error': str(exc),
                    'block_revisions': make_json_serializable(shown_block_revisions(
                        message_doc, current_user['user_id'], get_collaboration_conversation(conversation_id),
                    )),
                }), 409
            except BlockRevisionError as exc:
                return jsonify({'error': f'The model returned an unusable {block_noun}: {exc}'}), 502

            revisions = _save_collaboration_block_revisions(
                conversation_id, message_id, message_doc, current_user['user_id'],
                saved_block=saved_block, block=data,
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'source': result['source'],
                'block_revisions': make_json_serializable(revisions),
            }), 200
        except SavedBlockError as refusal:
            return jsonify(make_json_serializable(refusal.payload)), refusal.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='assist_collaboration_block_revision_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_BLOCK_REVISION] Assist raised", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update the shared diagram'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/image-revision',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def add_collaboration_image_revision_api(conversation_id, message_id):
        """Produce a new version of a shared generated image and make it the current one.

        The shared counterpart of ``/api/message/<message_id>/image-revision``, with a request
        and response shape deliberately identical so the client picks an endpoint from the
        conversation's kind and sends the same body either way.

        Unlike the diagram routes there is no separate "save" and "assist" pair, because a
        browser cannot author an image: every version comes from the model.
        """
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            settings = get_settings()
            if not settings.get('enable_image_generation'):
                return jsonify({'error': 'Image generation is not enabled'}), 403

            data = request.get_json(silent=True) or {}
            loaded = _load_collaboration_image_revision_message(
                current_user['user_id'], conversation_id, message_id
            )
            source_doc = loaded['source']
            saved_image = open_saved_image(
                current_user['user_id'], source_doc, conversation=loaded['conversation'],
                shared_message_id=message_id,
            )
            if saved_image is not None:
                return _answer_saved_collaboration_image(
                    conversation_id, message_id, current_user['user_id'],
                    revise_saved_image(
                        saved_image, source_doc, data, settings,
                        author_name=resolve_mask_display_name(current_user),
                        image_url=build_collaboration_image_url(conversation_id, message_id),
                    ),
                )
            try:
                submission_id = normalize_submission_id(data.get('submission_id'))
            except SubmissionIdError as exc:
                return jsonify({'error': str(exc)}), 400

            # Only an instruction produces transcript turns to carry the id, so only an
            # instruction can be recognised as a retry of a request that was already answered.
            # Checked against the source image's own transcript, once participation is known.
            revision_origin = data.get('origin') or IMAGE_ORIGIN_AI
            if revision_origin != IMAGE_ORIGIN_AI:
                submission_id = None
            answered = _answer_stored_collaboration_image_submission(
                classify_submission(
                    read_image_revisions(source_doc).get('chat'),
                    submission_id,
                    data.get('instruction'),
                    IMAGE_MAX_CHAT_CONTENT_LENGTH,
                ),
                conversation_id,
                message_id,
                source_doc,
            )
            if answered:
                return answered

            try:
                result = revise_image_message(
                    settings,
                    source_doc,
                    # The revision is stored beside the image it revises, which belongs to the
                    # conversation's owner rather than to whichever participant asked for it.
                    owner_user_id=str(source_doc.get('user_id') or '').strip(),
                    conversation_id=loaded['source_conversation_id'],
                    complete_content=loaded['content'],
                    origin=revision_origin,
                    operation=data.get('operation', ''),
                    instruction=data.get('instruction') or '',
                    prompt=data.get('prompt') or '',
                    mask_data_url=data.get('mask', ''),
                    mask_regions=data.get('mask_regions') or 0,
                    size=data.get('size') or '',
                    quality=data.get('quality') or '',
                    background=data.get('background') or '',
                    author_id=current_user['user_id'],
                    author_name=resolve_mask_display_name(current_user),
                    expected_revision_count=_read_collaboration_expected_revision_count(data),
                    expected_current_revision_id=data.get('expected_current_revision_id') or '',
                    # Re-read after the model call, which takes seconds. Another participant can
                    # land their own version inside that window, and writing to the copy loaded
                    # before it would silently discard theirs.
                    reload_message=lambda: cosmos_messages_container.read_item(
                        item=str(source_doc.get('id') or ''),
                        partition_key=loaded['source_conversation_id'],
                    ),
                    submission_id=submission_id,
                    # An instruction is read on the asking participant's own chat model.
                    model_selection=read_model_selection(data),
                )
            except ImageRevisionConflictError as exc:
                # A conflict found after the model call was found in the source read again then,
                # which holds the versions that beat this request.
                latest_doc = getattr(exc, 'message_doc', None) or source_doc
                return jsonify({
                    'error': str(exc),
                    'image_revisions': make_json_serializable(
                        serialize_image_revisions(read_image_revisions(latest_doc))
                    ),
                }), 409
            except ImageRevisionError as exc:
                return jsonify({'error': str(exc)}), 400
            except (ImageGenerationError, AIConnectionError) as exc:
                log_event(
                    '[COLLABORATION_IMAGE_REVISION] Image operation failed',
                    extra={'message_id': message_id, 'error_code': exc.code},
                    level=logging.WARNING,
                )
                payload, status = image_generation_error_response(exc)
                return jsonify(payload), status

            # From here on the freshly re-read source document is the one being written.
            source_doc = result['message']
            # Checked again in that document: a retry sent while the request it repeats was still
            # running only finds that request's turns now.
            answered = _answer_stored_collaboration_image_submission(
                result.get('submission'), conversation_id, message_id, source_doc
            )
            if answered:
                return answered

            if result['instruction']:
                try:
                    append_image_chat_turn(
                        source_doc, 'user', result['instruction'], submission_id=submission_id
                    )
                    append_image_chat_turn(
                        source_doc, 'assistant', result['prompt'], submission_id=submission_id
                    )
                except ImageRevisionError:
                    pass  # A revision without a stored prompt adds no chat turns.

            revisions = _save_collaboration_image_revisions(
                conversation_id,
                message_id,
                loaded['message'],
                source_doc,
                current_user['user_id'],
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'method': result['method'],
                'model_deployment_name': result['model'],
                'image_url': build_collaboration_image_url(
                    conversation_id, message_id, loaded['message']
                ),
                'image_revisions': make_json_serializable(revisions),
            }), 200
        except SavedBlockError as refusal:
            return jsonify(refusal.payload), refusal.status_code
        except (ImageGenerationError, AIConnectionError) as exc:
            log_event(
                '[COLLABORATION_IMAGE_REVISION] Saved image operation failed',
                extra={'message_id': message_id, 'error_code': exc.code},
                level=logging.WARNING,
            )
            payload, status = image_generation_error_response(exc)
            return jsonify(payload), status
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative image not found'}), 404
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='add_collaboration_image_revision_api')}), 400
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='add_collaboration_image_revision_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_IMAGE_REVISION] Failed to store a version", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update the shared image'}), 500

    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/image-revision/current',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def set_collaboration_image_revision_api(conversation_id, message_id):
        """Point a shared image at a different one of its stored versions."""
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            revision_id = str(data.get('revision_id') or '').strip()
            if not revision_id:
                return jsonify({'error': 'revision_id is required'}), 400

            loaded = _load_collaboration_image_revision_message(
                current_user['user_id'], conversation_id, message_id
            )
            source_doc = loaded['source']

            saved_image = open_saved_image(
                current_user['user_id'], source_doc, conversation=loaded['conversation'],
                shared_message_id=message_id,
            )
            if saved_image is not None:
                return _answer_saved_collaboration_image(
                    conversation_id, message_id, current_user['user_id'],
                    restore_saved_image(
                        saved_image, source_doc, data,
                        image_url=build_collaboration_image_url(conversation_id, message_id),
                    ),
                )

            try:
                set_current_image_revision(source_doc, revision_id)
            except ImageRevisionError as exc:
                return jsonify({'error': str(exc)}), 400

            revisions = _save_collaboration_image_revisions(
                conversation_id,
                message_id,
                loaded['message'],
                source_doc,
                current_user['user_id'],
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'image_url': build_collaboration_image_url(
                    conversation_id, message_id, loaded['message']
                ),
                'image_revisions': make_json_serializable(revisions),
            }), 200
        except SavedBlockError as refusal:
            return jsonify(refusal.payload), refusal.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative image not found'}), 404
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='set_collaboration_image_revision_api')}), 400
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='set_collaboration_image_revision_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_IMAGE_REVISION] Failed to restore a version", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update the shared image'}), 500



    @bp.route(
        '/api/collaboration/conversations/<conversation_id>/messages/<message_id>/visual-style',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def set_collaboration_message_visual_style_api(conversation_id, message_id):
        """Save or clear the colours and height of one diagram or chart in a shared message.

        The shared counterpart of ``/api/message/<message_id>/visual-style``. That route resolves
        the conversation through the personal container, which a shared conversation is not in, so
        recolouring a chart in a shared thread had no endpoint that could answer it.

        The choice is stored on the shared message and therefore applies for everyone reading the
        conversation, exactly as a mask does. That is why it takes participate-level access rather
        than mere visibility: a read-only viewer recolouring a chart would be changing what the
        other participants see.

        Unlike a mask, this is not copied back to the hidden source message. A mask changes what
        is exported and what the model is later shown; colours change neither, and the owner reads
        the thread through the shared conversation anyway.
        """
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
            )

            message_doc = get_collaboration_message(message_id)
            if str(message_doc.get('conversation_id') or '').strip() != str(conversation_id or '').strip():
                return jsonify({'error': 'Collaborative message not found'}), 404

            try:
                visual_styles = apply_visual_style(
                    message_doc,
                    data.get('block_kind'),
                    data.get('block_index'),
                    data.get('style'),
                    data.get('source_hash') or '',
                    # A body that never mentions the height leaves the stored one alone; one that
                    # sends null is asking for it to be cleared.
                    data.get('height') if 'height' in data else VISUAL_STYLE_HEIGHT_UNSET,
                )
            except VisualStyleError as exc:
                return jsonify({'error': str(exc)}), 400

            cosmos_collaboration_messages_container.upsert_item(message_doc)

            serialized_message = serialize_collaboration_message(message_doc)
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.message.visual_style_updated',
                    {
                        'message_id': message_id,
                        'message': serialized_message,
                        'visual_styles': visual_styles,
                        'updated_by_user_id': current_user['user_id'],
                    },
                ),
            )

            return jsonify({
                'success': True,
                'message_id': message_id,
                'conversation_id': conversation_id,
                'visual_styles': visual_styles,
                'message': serialized_message,
            }), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except LookupError:
            # Raised when the stored conversation document is not a collaborative one, which is
            # indistinguishable from it not being there as far as this request is concerned.
            return jsonify({'error': 'Collaborative message not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='set_collaboration_message_visual_style_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION_VISUAL_STYLE] Failed to update block style", extra={"message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to update shared message visual style'}), 500


    @bp.route('/api/collaboration/conversations/<conversation_id>/images/<message_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_collaboration_image_api(conversation_id, message_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=True,
            )

            message_doc = get_collaboration_message(message_id)
            if str(message_doc.get('conversation_id') or '').strip() != str(conversation_id or '').strip():
                return jsonify({'error': 'Collaborative image not found'}), 404

            message_metadata = message_doc.get('metadata', {}) if isinstance(message_doc.get('metadata'), dict) else {}
            source_conversation_id = str(message_metadata.get('source_conversation_id') or '').strip()
            source_message_id = str(message_metadata.get('source_message_id') or '').strip()
            if not source_conversation_id or not source_message_id:
                return jsonify({'error': 'Source image not found'}), 404

            source_image_doc, complete_content = get_complete_image_content(
                cosmos_messages_container,
                source_conversation_id,
                source_message_id,
            )
            if source_image_doc.get("workspace_document_id"):
                return build_available_document_response(
                    source_image_doc["workspace_document_id"],
                    user_id=current_user["user_id"], purpose="image_preview",
                )

            # Revisions are stored on the source image, which is the authoritative copy for
            # everyone: the owner's own view, the export and this shared view all read it. The
            # `rev` parameter names which version is wanted, and exists because this URL is
            # otherwise identical before and after an edit while being served with an hour of
            # public caching.
            requested_revision = str(request.args.get('rev') or '').strip()
            # An image saved to a workspace keeps its versions with the saved item.
            served_revision = saved_image_version(
                source_image_doc, current_user['user_id'], conversation_doc, requested_revision,
            ) or resolve_served_revision(source_image_doc, requested_revision)
            if served_revision:
                return _stream_blob_backed_image_message(
                    served_revision,
                    cache_control='private, max-age=31536000, immutable'
                    # Someone a saved image is no longer shared with is sent another version than they asked for.
                    if requested_revision and served_revision.get('id', requested_revision) == requested_revision
                    else 'private, max-age=60',
                )

            if is_blob_backed_image_message(source_image_doc):
                return _stream_blob_backed_image_message(source_image_doc)

            if is_external_image_url(complete_content):
                return redirect(complete_content)

            mime_type, image_data = decode_image_content(complete_content)
            return Response(
                image_data,
                mimetype=mime_type,
                headers={
                    'Content-Length': len(image_data),
                    'Cache-Control': 'public, max-age=3600',
                },
            )
        except ScreeningError as error:
            return jsonify({"error": error.public_message, "error_code": error.code}), error.status_code
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative image not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='get_collaboration_image_api')}), 403
        except ValueError as exc:
            return jsonify({'error': public_error_message(exc, 'This request could not be completed. Check the details and try again.', context='get_collaboration_image_api')}), 400
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to load image", extra={"conversation_id": conversation_id, "message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to load collaborative image'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/messages', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def post_collaboration_message_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            message_content = str(data.get('content') or '').strip()
            reply_to_message_id = str(data.get('reply_to_message_id') or '').strip() or None
            if not message_content:
                return jsonify({'error': 'content is required'}), 400

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(current_user['user_id'], conversation_doc)
            input_check = check_chat_content(message_content, "chat_input", user_id=current_user["user_id"])
            if input_check.blocked:
                record_blocked_chat_attempt(input_check, current_user["user_id"], conversation_id)
                return jsonify({"error": input_check.notice, "blocked": True}), 422
            mentioned_participants = resolve_collaboration_mentions(
                conversation_doc,
                data.get('mentioned_participants'),
            )
            prompt_selection = build_prompt_selection_metadata(data.get('prompt_info'), message_content)
            message_doc, updated_conversation_doc = persist_collaboration_message(
                conversation_doc,
                current_user,
                message_content,
                reply_to_message_id=reply_to_message_id,
                mentioned_participants=mentioned_participants,
                extra_metadata={
                    **({'prompt_selection': prompt_selection} if prompt_selection else {}),
                    **({CHECK_METADATA: input_check.metadata} if input_check.metadata else {}),
                },
            )
            create_collaboration_message_notifications(updated_conversation_doc, message_doc)
            serialized_message = serialize_collaboration_message(message_doc)
            serialized_conversation = serialize_collaboration_conversation(
                updated_conversation_doc,
                current_user_id=current_user['user_id'],
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.message.created',
                    {
                        'conversation': serialized_conversation,
                        'message': serialized_message,
                    },
                ),
            )
            return jsonify({'conversation': serialized_conversation, 'message': serialized_message}), 201
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='post_collaboration_message_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to post message", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to post collaborative conversation message'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/stream', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def stream_collaboration_message_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            message_content = str(data.get('content') or data.get('message') or '').strip()
            reply_to_message_id = str(data.get('reply_to_message_id') or '').strip() or None
            if not message_content:
                return jsonify({'error': 'content is required'}), 400

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(current_user['user_id'], conversation_doc)
            input_check = check_chat_content(message_content, "chat_input", user_id=current_user["user_id"])
            if input_check.blocked:
                record_blocked_chat_attempt(input_check, current_user["user_id"], conversation_id)
                return Response(
                    f"data: {json.dumps(blocked_chat_payload(input_check, conversation_id=conversation_id))}\n\n",
                    mimetype="text/event-stream",
                )
            source_conversation_doc, conversation_doc = ensure_collaboration_source_conversation(
                conversation_doc,
                current_user,
            )
            source_conversation_id = str((source_conversation_doc or {}).get('id') or '').strip()
            if not source_conversation_id:
                return jsonify({'error': 'Failed to initialize collaboration AI context'}), 500

            mentioned_participants = resolve_collaboration_mentions(
                conversation_doc,
                data.get('mentioned_participants'),
            )
            invocation_target = data.get('invocation_target') if isinstance(data.get('invocation_target'), dict) else None
            extra_metadata = {}
            if input_check.metadata:
                extra_metadata[CHECK_METADATA] = input_check.metadata
            if invocation_target:
                extra_metadata['ai_invocation_target'] = invocation_target
            prompt_selection = build_prompt_selection_metadata(data.get('prompt_info'), message_content)
            if prompt_selection:
                extra_metadata['prompt_selection'] = prompt_selection

            m365_resume_id = str(data.get('m365_request_id') or '').strip()
            if m365_resume_id:
                pending_request = read_pending_m365_chat_request(
                    current_user['user_id'], m365_resume_id, source_conversation_id,
                )
                prior_message_id = (pending_request.get('payload') or {}).get('m365_collaboration_message_id')
                if not prior_message_id:
                    return jsonify({'error': 'The shared continuation is unavailable.'}), 409
                user_message_doc = get_collaboration_message(prior_message_id)
                if (
                    not user_message_doc
                    or user_message_doc.get('conversation_id') != conversation_id
                    or user_message_doc.get('content') != message_content
                ):
                    return jsonify({'error': 'The shared continuation no longer matches this request.'}), 409
                updated_conversation_doc = conversation_doc
                data['retry_user_message_id'] = pending_request.get('user_message_id')
            else:
                user_message_doc = _read_matching_collaboration_chat_submission(
                    conversation_id, source_conversation_id, current_user['user_id'], data, message_content,
                )
                updated_conversation_doc = conversation_doc
                if user_message_doc is None:
                    user_message_doc, updated_conversation_doc = persist_collaboration_message(
                        conversation_doc,
                        current_user,
                        message_content,
                        reply_to_message_id=reply_to_message_id,
                        mentioned_participants=mentioned_participants,
                        message_kind=MESSAGE_KIND_AI_REQUEST,
                        extra_metadata=extra_metadata,
                    )
                    user_message_doc.setdefault('metadata', {})['source_conversation_id'] = source_conversation_id
                    cosmos_collaboration_messages_container.upsert_item(user_message_doc)
                    create_collaboration_message_notifications(updated_conversation_doc, user_message_doc)
            serialized_user_message = serialize_collaboration_message(user_message_doc)
            serialized_user_conversation = serialize_collaboration_conversation(
                updated_conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.message.created',
                    {
                        'conversation': serialized_user_conversation,
                        'message': serialized_user_message,
                    },
                ),
            )

            session_snapshot = dict(session)
            content_check_context = request.environ.get(CHECK_CONTEXT_KEY)
            source_owner_user = normalize_collaboration_user({
                'user_id': updated_conversation_doc.get('created_by_user_id'),
                'display_name': updated_conversation_doc.get('created_by_display_name'),
            }) or current_user
            stream_request_payload = _build_collaboration_stream_request_payload(
                data,
                source_conversation_id,
                message_content,
            )
            stream_request_payload['m365_collaboration_message_id'] = user_message_doc['id']
            pending_cards = {}
            pending_request_id = None
            target_name, target_type = _describe_collaboration_ai_target(
                invocation_target, data.get('agent_info'),
            )
            ai_activity = CollaborationAiActivity(
                conversation_id,
                target_name,
                target_type,
                requested_by=current_user,
                request_message_id=serialized_user_message.get('id'),
            )

            def collaboration_stream_error(error_message, **extra_fields):
                """Serialize a stream error that stays attributed to this shared conversation.

                Every failure in this bridge belongs to the collaboration conversation, not the
                hidden source conversation, so ``conversation_kind`` is always included. The
                browser recovery path keys off it to reload through the collaboration endpoint
                instead of the personal one, which does not know this conversation id.
                """
                return _serialize_stream_error(
                    error_message,
                    user_message_id=serialized_user_message.get('id'),
                    message_persisted=True,
                    conversation_id=conversation_id,
                    conversation_kind=COLLABORATION_KIND,
                    m365_pending_actions=list(pending_cards.values()) or None,
                    request_id=pending_request_id,
                    **extra_fields,
                )

            def generate_stream():
                ai_activity.started()
                try:
                    yield build_user_message_persisted_stream_event(
                        conversation_id,
                        serialized_user_message.get('id'),
                    )
                    internal_stream_view = _resolve_internal_view_function('chat_stream_api')
                    if not callable(internal_stream_view):
                        log_event(
                            '[COLLABORATION] Chat streaming view function could not be resolved for the collaboration stream bridge',
                            extra={
                                'conversation_id': conversation_id,
                                'endpoint_name': 'chat_stream_api',
                            },
                            level=logging.ERROR,
                        )
                        yield collaboration_stream_error('Chat streaming endpoint is unavailable')
                        return

                    buffer = ''
                    with current_app.test_request_context('/api/chat/stream', method='POST', json=stream_request_payload):
                        # Server-only canonical destination: a stop can precede creation
                        # of the hidden source conversation, without trusting a client owner/id.
                        request.environ['simplechat.chat_control_destination_id'] = conversation_id
                        if content_check_context is not None:
                            request.environ[CHECK_CONTEXT_KEY] = content_check_context
                        session.clear()
                        session.update(session_snapshot)
                        internal_response = current_app.make_response(internal_stream_view())

                        if int(internal_response.status_code or 500) >= 400:
                            try:
                                error_payload = internal_response.get_json(silent=True) or {}
                            except Exception:
                                error_payload = {}
                            yield collaboration_stream_error(
                                error_payload.get('error') or error_payload.get('message') or 'Failed to start collaboration AI workflow',
                                agent_credential_recovery=error_payload.get('agent_credential_recovery'),
                                error_code=error_payload.get('error_code'),
                            )
                            return

                        def transform_event_block(event_block):
                            nonlocal pending_request_id
                            normalized_event_block = str(event_block or '')
                            if not normalized_event_block.strip():
                                return None

                            if normalized_event_block.lstrip().startswith(':'):
                                return normalized_event_block + '\n\n'

                            data_lines = [
                                line for line in normalized_event_block.split('\n')
                                if line.startswith('data:')
                            ]
                            if not data_lines:
                                return normalized_event_block + '\n\n'

                            json_text = '\n'.join(line[5:].lstrip() for line in data_lines)
                            try:
                                stream_payload = json.loads(json_text)
                            except json.JSONDecodeError:
                                return normalized_event_block + '\n\n'

                            credential_event = stream_payload.get('type') == 'action_credentials_required' or any(
                                line.strip() == 'event: action_credentials_required'
                                for line in normalized_event_block.split('\n')
                            )
                            if credential_event:
                                # This response belongs only to its requesting actor.
                                # Never publish a credential DTO to the shared event registry.
                                from functions_action_credentials import authorize_request, safe_request

                                pending = stream_payload.get('credential_request') or {}
                                item, manifest = authorize_request(current_user['user_id'], pending.get('id'))
                                if (
                                    item['conversation_id'] != source_conversation_id
                                    or item['continuation'].get('collaboration_message_id') != user_message_doc['id']
                                ):
                                    return collaboration_stream_error('This action sign-in request is no longer available.')
                                return f'data: {json.dumps({"type": "action_credentials_required", "credential_request": safe_request(item, manifest)})}\n\n'

                            ai_activity.step(describe_ai_activity_step(stream_payload))

                            if stream_payload.get('type') == 'm365_pending_action' or 'm365_pending_actions' in stream_payload:
                                stream_payload = _hydrate_collaboration_stream_actions(
                                    stream_payload, current_user['user_id'], conversation_id,
                                )
                                if stream_payload is None:
                                    return None
                                pending_request_id = stream_payload.get('request_id') or pending_request_id
                                cards = (
                                    [stream_payload['pending_action']]
                                    if stream_payload.get('type') == 'm365_pending_action'
                                    else stream_payload['m365_pending_actions']
                                )
                                pending_cards.update((card['id'], card) for card in cards)
                                if stream_payload.get('type') == 'm365_pending_action':
                                    stream_payload['m365_source_user_message_id'] = stream_payload.get('user_message_id')
                                    stream_payload['user_message_id'] = serialized_user_message.get('id')
                                    COLLABORATION_EVENT_REGISTRY.publish(
                                        conversation_id,
                                        _build_collaboration_event(
                                            conversation_id, 'collaboration.m365.pending_action',
                                            {
                                                'm365_pending_action_ids': [card['id'] for card in cards],
                                                'request_id': pending_request_id,
                                            },
                                        ),
                                    )
                                    return f'data: {json.dumps(make_json_serializable(stream_payload))}\n\n'

                            if stream_payload.get('type') in {'m365_approval_required', 'm365_sign_in_required'}:
                                pending_payload = {
                                    **stream_payload,
                                    'conversation_id': conversation_id,
                                    'm365_source_user_message_id': stream_payload.get('user_message_id'),
                                    'user_message_id': user_message_doc['id'],
                                    'message_persisted': True,
                                }
                                return f"data: {json.dumps(pending_payload)}\n\n"

                            if (
                                stream_payload.get('error')
                                and not (
                                    stream_payload.get('message_persisted')
                                    and stream_payload.get('message_id')
                                )
                            ):
                                return collaboration_stream_error(
                                    stream_payload.get('error'),
                                    partial_content=stream_payload.get('partial_content'),
                                    agent_credential_recovery=stream_payload.get('agent_credential_recovery'),
                                    error_code=stream_payload.get('error_code'),
                                )
                            if stream_payload.get('error'):
                                stream_payload['done'] = True

                            if stream_payload.get('type') == USER_MESSAGE_PERSISTED_EVENT_TYPE:
                                return None

                            if not stream_payload.get('done'):
                                return f'data: {json.dumps(make_json_serializable(stream_payload))}\n\n'

                            source_message_id = str(stream_payload.get('message_id') or '').strip()
                            if stream_payload.get('cancelled') or stream_payload.get('canceled'):
                                ai_activity.status = 'cancelled'
                                if not source_message_id:
                                    transformed_payload = {
                                        **stream_payload,
                                        'conversation_id': conversation_id,
                                        'message_id': None,
                                        'user_message_id': serialized_user_message.get('id'),
                                        'message_persisted': False,
                                        'reload_messages': False,
                                    }
                                    return f'data: {json.dumps(make_json_serializable(transformed_payload))}\n\n'

                            if not source_message_id:
                                return collaboration_stream_error(
                                    'AI workflow completed without a source assistant message',
                                )

                            source_user_message_id = str(stream_payload.get('user_message_id') or '').strip()
                            if source_user_message_id:
                                try:
                                    saved_user_message_doc = cosmos_collaboration_messages_container.read_item(
                                        item=serialized_user_message.get('id'),
                                        partition_key=conversation_id,
                                    )
                                    saved_user_message_doc['metadata'] = {
                                        **dict(saved_user_message_doc.get('metadata', {}) or {}),
                                        'source_message_id': source_user_message_id,
                                        'source_conversation_id': source_conversation_id,
                                        'source_thought_user_id': current_user['user_id'],
                                    }
                                    cosmos_collaboration_messages_container.upsert_item(saved_user_message_doc)
                                except Exception:
                                    pass  # Linking the source message is best effort; the message is already saved.

                            try:
                                source_message_doc = _read_source_message_doc(source_conversation_id, source_message_id)
                            except CosmosResourceNotFoundError:
                                return collaboration_stream_error(
                                    'Failed to load the generated assistant response',
                                )

                            collaboration_conversation_doc = updated_conversation_doc

                            try:
                                source_conversation_doc = cosmos_conversations_container.read_item(
                                    item=source_conversation_id,
                                    partition_key=source_conversation_id,
                                )
                                collaboration_conversation_doc, _ = sync_collaboration_conversation_metadata_from_source(
                                    collaboration_conversation_doc,
                                    source_conversation_doc,
                                )
                            except CosmosResourceNotFoundError:
                                source_conversation_doc = None
                            except Exception:
                                source_conversation_doc = None

                            if ((source_message_doc.get('metadata') or {}).get('response_attempt') or {}).get('submission_id'):
                                _recover_collaboration_chat_attempts(
                                    collaboration_conversation_doc, current_user['user_id'],
                                )
                                mirrored_message_doc = cosmos_collaboration_messages_container.read_item(
                                    item=f"{conversation_id}_chat_{source_message_id}",
                                    partition_key=conversation_id,
                                )
                                final_conversation_doc = get_collaboration_conversation(conversation_id)
                            else:
                                mirrored_message_doc, final_conversation_doc, _ = mirror_source_message_to_collaboration(
                                    collaboration_conversation_doc,
                                    source_message_doc,
                                    source_owner_user,
                                    reply_to_message_id=serialized_user_message.get('id'),
                                    extra_metadata={
                                        'source_conversation_id': source_conversation_id,
                                        'source_thought_user_id': current_user['user_id'],
                                    },
                                )
                            if not mirrored_message_doc:
                                return collaboration_stream_error(
                                    'Failed to mirror the assistant response into the collaboration conversation',
                                )

                            create_collaboration_message_notifications(final_conversation_doc, mirrored_message_doc)
                            serialized_assistant_message = serialize_collaboration_message(mirrored_message_doc)
                            serialized_final_conversation = serialize_collaboration_conversation(
                                final_conversation_doc,
                                current_user_id=current_user['user_id'],
                                user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
                            )
                            COLLABORATION_EVENT_REGISTRY.publish(
                                conversation_id,
                                _build_collaboration_event(
                                    conversation_id,
                                    'collaboration.message.created',
                                    {
                                        'conversation': serialized_final_conversation,
                                        'message': serialized_assistant_message,
                                    },
                                ),
                            )
                            if ai_activity.status != 'cancelled':
                                ai_activity.status = 'completed'
                            serialized_assistant_message = hydrate_m365_pending_action_cards(
                                [serialized_assistant_message], current_user['user_id'], conversation_id,
                            )[0]

                            transformed_payload = {
                                **stream_payload,
                                'conversation_id': conversation_id,
                                'conversation_title': serialized_final_conversation.get('title'),
                                'conversation_kind': serialized_final_conversation.get('conversation_kind'),
                                'chat_type': serialized_final_conversation.get('chat_type'),
                                'classification': serialized_final_conversation.get('classification', []),
                                'context': serialized_final_conversation.get('context', []),
                                'scope_locked': serialized_final_conversation.get('scope_locked'),
                                'locked_contexts': serialized_final_conversation.get('locked_contexts', []),
                                'message_id': serialized_assistant_message.get('id'),
                                'user_message_id': serialized_user_message.get('id'),
                                'model_deployment_name': serialized_assistant_message.get('model_deployment_name') or stream_payload.get('model_deployment_name'),
                                'augmented': serialized_assistant_message.get('augmented', False),
                                'hybrid_citations': serialized_assistant_message.get('hybrid_citations', []),
                                'web_search_citations': serialized_assistant_message.get('web_search_citations', []),
                                'citation_tracking_version': serialized_assistant_message.get('citation_tracking_version'),
                                'cited_hybrid_citations': serialized_assistant_message.get('cited_hybrid_citations', []),
                                'cited_web_search_citations': serialized_assistant_message.get('cited_web_search_citations', []),
                                'agent_citations': serialized_assistant_message.get('agent_citations', []),
                                'm365_citations': serialized_assistant_message.get('m365_citations', []),
                                'agent_display_name': serialized_assistant_message.get('agent_display_name'),
                                'agent_name': serialized_assistant_message.get('agent_name'),
                                'full_content': serialized_assistant_message.get('content') if serialized_assistant_message.get('role') != 'image' else stream_payload.get('full_content', ''),
                                'image_url': serialized_assistant_message.get('content') if serialized_assistant_message.get('role') == 'image' else stream_payload.get('image_url'),
                                'reload_messages': bool(stream_payload.get('error')),
                                'm365_pending_actions': serialized_assistant_message.get(
                                    'm365_pending_actions', list(pending_cards.values()),
                                ),
                            }
                            return f'data: {json.dumps(make_json_serializable(transformed_payload))}\n\n'

                        for chunk in internal_response.response:
                            if chunk is None:
                                continue

                            chunk_text = chunk.decode('utf-8') if isinstance(chunk, (bytes, bytearray)) else str(chunk)
                            buffer += chunk_text.replace('\r', '')

                            while '\n\n' in buffer:
                                event_block, buffer = buffer.split('\n\n', 1)
                                transformed_block = transform_event_block(event_block)
                                if transformed_block:
                                    yield transformed_block

                        if buffer.strip():
                            transformed_block = transform_event_block(buffer.strip())
                            if transformed_block:
                                yield transformed_block
                except Exception as exc:
                    log_event(
                        "[COLLABORATION] Failed to stream AI message", extra={"conversation_id": conversation_id, "error": str(exc)},
                        level=logging.ERROR,
                        exceptionTraceback=True,
                    )
                    yield collaboration_stream_error('Failed to stream collaborative AI response')
                finally:
                    # Also reached when the requester disconnects: nothing more will arrive
                    # through this request, so its activity line must not outlive it.
                    ai_activity.finished()

            return Response(stream_with_context(generate_stream()), mimetype='text/event-stream')
        except ChatRetryError as error:
            return jsonify({'error': error.public_message, 'code': error.code}), error.status_code
        except SubmissionIdError:
            return jsonify({'error': 'Invalid response submission.', 'code': 'invalid_submission'}), 400
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='stream_collaboration_message_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to start AI stream", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to start collaborative AI workflow'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/stream/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def cancel_collaboration_message_stream_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(current_user['user_id'], conversation_doc)

            source_conversation_id = str((conversation_doc or {}).get('source_conversation_id') or '').strip()
            data = request.get_json(silent=True) or {}
            if not isinstance(data, dict):
                return jsonify({'error': 'Invalid stop request.', 'outcome': 'unconfirmed'}), 400
            if not source_conversation_id and not data.get('submission_id'):
                return jsonify({'error': 'No active AI stream is available for this collaboration'}), 404
            cancel_reason = str(data.get('reason') or 'user_requested').strip() or 'user_requested'

            from functions_chat_stream_registry import CHAT_STREAM_REGISTRY

            if data.get('submission_id'):
                def authorize_attempt():
                    current = get_collaboration_conversation(conversation_id)
                    assert_user_can_participate_in_collaboration_conversation(current_user['user_id'], current)

                attempt_store = ChatAttemptStore(
                    cosmos_conversation_handoffs_container, cosmos_messages_container,
                    actor_id=current_user['user_id'], conversation_id=None, destination_id=conversation_id,
                    submission_id=data.get('submission_id'), authorize=authorize_attempt,
                )
                result = attempt_store.cancel()
                try:
                    stream_session = CHAT_STREAM_REGISTRY.get_session(
                        current_user['user_id'], attempt_store.conversation_id,
                        active_only=True, submission_id=attempt_store.submission_id,
                    )
                    if stream_session:
                        stream_session.request_cancel(reason='user_requested')
                except (AzureError, RuntimeError, TypeError):
                    log_event('[COLLABORATION] Stop accepted; worker notification was unavailable.', level=logging.WARNING)
                return jsonify({'success': True, **result}), 200

            stream_session = CHAT_STREAM_REGISTRY.get_session(
                current_user['user_id'],
                source_conversation_id,
                active_only=True,
            )
            if not stream_session:
                return jsonify({'error': 'No active AI stream is available for this collaboration'}), 404
            if getattr(stream_session, 'submission_id', None):
                return jsonify({'error': 'The response submission identity is required.', 'outcome': 'unconfirmed'}), 400

            stream_status = stream_session.request_cancel(reason=cancel_reason) or {}
            return jsonify({
                'success': True,
                'cancel_requested': True,
                'source_conversation_id': source_conversation_id,
                **stream_status,
                'outcome': 'accepted',
            }), 200
        except (ChatRetryError, SubmissionIdError) as error:
            return jsonify({
                'error': error.public_message if isinstance(error, ChatRetryError) else 'Invalid response submission.',
                'outcome': 'unconfirmed',
            }), error.status_code if isinstance(error, ChatRetryError) else 400
        except AzureError:
            return jsonify({'error': 'Stopping could not be confirmed. Please retry.', 'outcome': 'unconfirmed'}), 503
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='cancel_collaboration_message_stream_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to cancel AI stream", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to cancel collaborative AI stream'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/messages/<message_id>', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def delete_collaboration_message_api(conversation_id, message_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            deleted_message_doc, updated_conversation_doc = delete_collaboration_message(
                conversation_id,
                message_id,
                current_user['user_id'],
            )
            serialized_conversation = serialize_collaboration_conversation(
                updated_conversation_doc,
                current_user_id=current_user['user_id'],
                user_state=get_user_state_or_none(current_user['user_id'], conversation_id),
            )
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.message.deleted',
                    {
                        'conversation': serialized_conversation,
                        'message_id': message_id,
                        'deleted_by_user_id': current_user['user_id'],
                        'deleted_message': {
                            'id': deleted_message_doc.get('id'),
                            'sender_user_id': (
                                ((deleted_message_doc.get('metadata') or {}).get('sender') or {}).get('user_id')
                            ),
                        },
                    },
                ),
            )
            return jsonify({
                'success': True,
                'deleted_message_ids': [message_id],
                'archived': False,
                'conversation': serialized_conversation,
            }), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative message not found'}), 404
        except LookupError as exc:
            return jsonify({'error': public_error_message(exc, 'That item was not found.', context='delete_collaboration_message_api')}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='delete_collaboration_message_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to delete message", extra={"conversation_id": conversation_id, "message_id": message_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to delete collaborative conversation message'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/mark-read', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def mark_collaboration_conversation_read_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=True,
            )
            notifications_marked_read = mark_collaboration_message_notifications_read_for_conversation(
                current_user['user_id'],
                conversation_id,
            )
            bump_conversation_cache_version(current_user['user_id'], reason="collaboration_marked_read")

            return jsonify({
                'success': True,
                'conversation_id': conversation_id,
                'notifications_marked_read': notifications_marked_read,
            }), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='mark_collaboration_conversation_read_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to mark conversation read", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to mark collaborative conversation read'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/typing', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def collaboration_typing_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            data = request.get_json(silent=True) or {}
            is_typing = bool(data.get('is_typing', True))
            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(current_user['user_id'], conversation_doc)

            typing_payload = {
                'user': current_user,
                'is_typing': is_typing,
                'expires_at': add_seconds_to_iso(utc_now_iso(), 8),
            }
            COLLABORATION_EVENT_REGISTRY.publish(
                conversation_id,
                _build_collaboration_event(
                    conversation_id,
                    'collaboration.typing.updated',
                    typing_payload,
                ),
            )
            return jsonify({'success': True}), 200
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='collaboration_typing_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to publish typing event", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to publish typing event'}), 500

    @bp.route('/api/collaboration/conversations/<conversation_id>/events', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def collaboration_events_api(conversation_id):
        try:
            _require_collaboration_feature_enabled()
            current_user = _get_current_collaboration_user()
            if not current_user:
                return jsonify({'error': 'User not authenticated'}), 401

            conversation_doc = get_collaboration_conversation(conversation_id)
            assert_user_can_view_collaboration_conversation(
                current_user['user_id'],
                conversation_doc,
                allow_pending=True,
            )

            start_index = request.args.get('start_index', 0)
            event_session = COLLABORATION_EVENT_REGISTRY.get_session(conversation_id)
            return Response(
                stream_with_context(_collaboration_events_for_viewer(
                    event_session.iter_events(start_index=start_index), current_user['user_id'], conversation_id,
                )),
                mimetype='text/event-stream',
                headers={
                    'Cache-Control': 'no-cache',
                    'X-Accel-Buffering': 'no',
                    'Connection': 'keep-alive',
                },
            )
        except CosmosResourceNotFoundError:
            return jsonify({'error': 'Collaborative conversation not found'}), 404
        except PermissionError as exc:
            return jsonify({'error': public_error_message(exc, 'You do not have permission to do that.', context='collaboration_events_api')}), 403
        except Exception as exc:
            log_event(
                "[COLLABORATION] Failed to attach event stream", extra={"conversation_id": conversation_id, "error": str(exc)},
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to attach collaborative event stream'}), 500
