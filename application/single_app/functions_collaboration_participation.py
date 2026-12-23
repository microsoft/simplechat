# functions_collaboration_participation.py
"""Who may read and take part in a shared conversation.

``functions_collaboration`` runs shared conversations and reaches documents and notifications. The
document access checks only need to know whether a person takes part in a conversation, so those
rules live here, below both.
"""

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from collaboration_models import (
    COLLABORATION_KIND,
    COLLABORATION_SOURCE_KIND,
    GROUP_MULTI_USER_CHAT_TYPE,
    MEMBERSHIP_ROLE_MEMBER,
    MEMBERSHIP_STATUS_ACCEPTED,
    MEMBERSHIP_STATUS_PENDING,
    PERSONAL_MULTI_USER_CHAT_TYPE,
    build_collaboration_user_state,
    get_collaboration_user_state_doc_id,
    normalize_collaboration_user,
    utc_now_iso,
)
from config import cosmos_collaboration_conversations_container, cosmos_collaboration_user_state_container
from functions_group import assert_group_role, check_group_status_allows_operation, find_group_by_id
from functions_workspace_agreement import require_workspace_agreement
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError


def is_collaboration_conversation(conversation_doc):
    return bool((conversation_doc or {}).get('conversation_kind') == COLLABORATION_KIND)


def is_personal_collaboration_conversation(conversation_doc):
    return bool((conversation_doc or {}).get('chat_type') == PERSONAL_MULTI_USER_CHAT_TYPE)


def is_group_collaboration_conversation(conversation_doc):
    return bool((conversation_doc or {}).get('chat_type') == GROUP_MULTI_USER_CHAT_TYPE)


def get_collaboration_visibility_mode(conversation_doc):
    scope = (conversation_doc or {}).get('scope', {}) if isinstance((conversation_doc or {}).get('scope'), dict) else {}
    visibility_mode = str(scope.get('visibility_mode') or '').strip().lower()
    if visibility_mode:
        return visibility_mode
    if is_group_collaboration_conversation(conversation_doc):
        return 'group_membership'
    return 'invited_members'


def get_collaboration_conversation(conversation_id):
    return cosmos_collaboration_conversations_container.read_item(
        item=conversation_id,
        partition_key=conversation_id,
    )


def get_collaboration_user_state(user_id, conversation_id):
    return cosmos_collaboration_user_state_container.read_item(
        item=get_collaboration_user_state_doc_id(user_id, conversation_id),
        partition_key=user_id,
    )


def get_collaboration_user_state_or_none(user_id, conversation_id):
    try:
        return get_collaboration_user_state(user_id, conversation_id)
    except CosmosResourceNotFoundError:
        return None


def get_personal_collaboration_participant(conversation_doc, participant_user_id):
    normalized_user_id = str(participant_user_id or '').strip()
    for participant in list((conversation_doc or {}).get('participants', []) or []):
        if str(participant.get('user_id') or '').strip() == normalized_user_id:
            return participant
    return None


def ensure_collaboration_user_state_for_participant(
    conversation_doc,
    participant_summary,
    role,
    membership_status,
    invited_by_user_id=None,
    created_at=None,
):
    normalized_participant = normalize_collaboration_user(participant_summary)
    if not normalized_participant:
        raise PublicValueError('participant_summary is required')

    normalized_conversation_id = str((conversation_doc or {}).get('id') or '').strip()
    if not normalized_conversation_id:
        raise PublicValueError('conversation_id is required')

    timestamp = str(created_at or '').strip() or utc_now_iso()
    state_doc = get_collaboration_user_state_or_none(
        normalized_participant['user_id'],
        normalized_conversation_id,
    )
    if state_doc is None:
        state_doc = build_collaboration_user_state(
            conversation_doc=conversation_doc,
            user_summary=normalized_participant,
            role=role,
            membership_status=membership_status,
            invited_by_user_id=invited_by_user_id,
            created_at=timestamp,
        )
    else:
        state_doc['user_display_name'] = normalized_participant['display_name']
        state_doc['user_email'] = normalized_participant['email']
        state_doc['title_snapshot'] = conversation_doc.get('title')
        state_doc['role'] = str(role or state_doc.get('role') or MEMBERSHIP_ROLE_MEMBER).strip() or MEMBERSHIP_ROLE_MEMBER
        state_doc['membership_status'] = str(
            membership_status or state_doc.get('membership_status') or MEMBERSHIP_STATUS_PENDING
        ).strip() or MEMBERSHIP_STATUS_PENDING
        state_doc['updated_at'] = timestamp
        state_doc['scope_type'] = ((conversation_doc or {}).get('scope') or {}).get('type')
        state_doc['group_id'] = ((conversation_doc or {}).get('scope') or {}).get('group_id')
        state_doc['group_name'] = ((conversation_doc or {}).get('scope') or {}).get('group_name')
        state_doc['chat_type'] = conversation_doc.get('chat_type')
        if invited_by_user_id is not None:
            state_doc['invited_by_user_id'] = str(invited_by_user_id or '').strip()

    if state_doc.get('membership_status') == MEMBERSHIP_STATUS_ACCEPTED and not state_doc.get('joined_at'):
        state_doc['joined_at'] = timestamp

    cosmos_collaboration_user_state_container.upsert_item(state_doc)
    return state_doc


def _bootstrap_collaboration_user_state_from_participant(
    conversation_doc, participant_record, invited_by_user_id=None, *, persist=True,
):
    if not isinstance(participant_record, dict):
        return None

    membership_status = str(participant_record.get('status') or '').strip() or MEMBERSHIP_STATUS_PENDING
    if membership_status not in (MEMBERSHIP_STATUS_ACCEPTED, MEMBERSHIP_STATUS_PENDING):
        return None

    created_at = (
        participant_record.get('joined_at')
        or participant_record.get('invited_at')
        or (conversation_doc or {}).get('created_at')
        or utc_now_iso()
    )
    builder = ensure_collaboration_user_state_for_participant if persist else build_collaboration_user_state
    state_doc = builder(
        conversation_doc,
        participant_record,
        role=participant_record.get('role') or MEMBERSHIP_ROLE_MEMBER,
        membership_status=membership_status,
        invited_by_user_id=invited_by_user_id,
        created_at=created_at,
    )

    if participant_record.get('responded_at'):
        state_doc['responded_at'] = participant_record.get('responded_at')
    if participant_record.get('removed_at'):
        state_doc['removed_at'] = participant_record.get('removed_at')
    if persist:
        cosmos_collaboration_user_state_container.upsert_item(state_doc)
    return state_doc


def assert_user_can_view_collaboration_conversation(user_id, conversation_doc, allow_pending=False, *, read_only=False):
    if not is_collaboration_conversation(conversation_doc):
        raise PublicLookupError('Collaboration conversation not found')

    if is_personal_collaboration_conversation(conversation_doc):
        try:
            user_state = get_collaboration_user_state(user_id, conversation_doc.get('id'))
        except CosmosResourceNotFoundError as exc:
            raise PublicPermissionError('You are not a participant in this collaborative conversation') from exc

        membership_status = user_state.get('membership_status')
        if membership_status == MEMBERSHIP_STATUS_ACCEPTED:
            return {
                'user_state': user_state,
                'membership_status': membership_status,
            }
        if allow_pending and membership_status == MEMBERSHIP_STATUS_PENDING:
            return {
                'user_state': user_state,
                'membership_status': membership_status,
            }
        raise PublicPermissionError('You do not have access to this collaborative conversation')

    if is_group_collaboration_conversation(conversation_doc):
        group_id = str((conversation_doc.get('scope') or {}).get('group_id') or '').strip()
        if not group_id:
            raise PublicLookupError('Group collaborative conversation is missing group context')

        group_doc = find_group_by_id(group_id)
        if not group_doc:
            raise PublicLookupError('Group not found')

        group_role = assert_group_role(
            user_id,
            group_id,
            allowed_roles=('Owner', 'Admin', 'DocumentManager', 'User'),
            agreement='open',
        )
        allowed, reason = check_group_status_allows_operation(group_doc, 'view')
        if not allowed:
            raise PublicPermissionError(reason)

        if get_collaboration_visibility_mode(conversation_doc) == 'group_membership':
            return {
                'group_doc': group_doc,
                'group_role': group_role,
                'membership_status': 'group_member',
                'user_state': get_collaboration_user_state_or_none(user_id, conversation_doc.get('id')),
            }

        user_state = get_collaboration_user_state_or_none(user_id, conversation_doc.get('id'))
        if user_state is None:
            participant = get_personal_collaboration_participant(conversation_doc, user_id)
            user_state = _bootstrap_collaboration_user_state_from_participant(
                conversation_doc,
                participant,
                invited_by_user_id=conversation_doc.get('created_by_user_id'),
                persist=not read_only,
            )

        if user_state is None:
            raise PublicPermissionError('You are not a participant in this shared group conversation')

        membership_status = user_state.get('membership_status')
        if membership_status == MEMBERSHIP_STATUS_ACCEPTED:
            return {
                'group_doc': group_doc,
                'group_role': group_role,
                'user_state': user_state,
                'membership_status': membership_status,
            }
        if allow_pending and membership_status == MEMBERSHIP_STATUS_PENDING:
            return {
                'group_doc': group_doc,
                'group_role': group_role,
                'user_state': user_state,
                'membership_status': membership_status,
            }
        raise PublicPermissionError('You do not have access to this shared group conversation')

    raise PublicPermissionError('Unsupported collaboration conversation type')


def assert_user_can_participate_in_collaboration_conversation(user_id, conversation_doc, *, read_only=False):
    access_context = assert_user_can_view_collaboration_conversation(
        user_id,
        conversation_doc,
        allow_pending=False,
        read_only=read_only,
    )

    if is_group_collaboration_conversation(conversation_doc):
        group_doc = access_context.get('group_doc')
        allowed, reason = check_group_status_allows_operation(group_doc, 'chat')
        if not allowed:
            raise PublicPermissionError(reason)
        require_workspace_agreement(group_doc, user_id, 'chat')

    return access_context


def is_collaboration_source_conversation(conversation_item):
    """Return True when a personal conversation is the hidden backing store of a shared one."""
    normalized_item = conversation_item or {}
    return bool(
        str(normalized_item.get('conversation_kind') or '').strip() == COLLABORATION_SOURCE_KIND
        or str(normalized_item.get('collaboration_conversation_id') or '').strip()
    )


def get_collaboration_conversation_for_source(conversation_item):
    """Load the shared conversation that owns a collaboration source conversation."""
    collaboration_conversation_id = str(
        (conversation_item or {}).get('collaboration_conversation_id') or ''
    ).strip()
    if not collaboration_conversation_id:
        return None

    try:
        return get_collaboration_conversation(collaboration_conversation_id)
    except CosmosResourceNotFoundError:
        return None


def build_conversation_participation_context(user_id, conversation_item):
    """Authorize one caller against a personal conversation or its linked shared conversation.

    Ordinary personal conversations stay owner-only. Collaboration source conversations are
    always owned by the shared conversation creator, so every other participant fails a plain
    ownership comparison even though they are legitimate members. Those callers are authorized
    against the linked collaboration conversation instead, mirroring the chat upload path in
    ``route_frontend_chats._resolve_chat_upload_context``.

    Returns a context describing how access was granted so callers can distinguish an owner
    acting on their own conversation from a participant acting inside a shared one.
    """
    normalized_user_id = str(user_id or '').strip()
    normalized_item = conversation_item or {}
    owner_user_id = str(normalized_item.get('user_id') or '').strip()
    conversation_id = str(normalized_item.get('id') or '').strip()

    if normalized_user_id and owner_user_id == normalized_user_id:
        return {
            'user_id': normalized_user_id,
            'conversation_id': conversation_id,
            'owner_user_id': owner_user_id,
            'is_owner': True,
            'is_collaboration_source': is_collaboration_source_conversation(normalized_item),
            'collaboration_conversation': None,
            'collaboration_conversation_id': str(
                normalized_item.get('collaboration_conversation_id') or ''
            ).strip(),
            'collaboration_access': None,
            'group_id': '',
            'group_role': '',
        }

    collaboration_conversation = get_collaboration_conversation_for_source(normalized_item)
    if not collaboration_conversation:
        raise PublicPermissionError('You can only access your own conversations')

    collaboration_access = assert_user_can_participate_in_collaboration_conversation(
        normalized_user_id,
        collaboration_conversation,
    )

    group_id = ''
    if is_group_collaboration_conversation(collaboration_conversation):
        group_id = str(
            (collaboration_conversation.get('scope') or {}).get('group_id') or ''
        ).strip()

    return {
        'user_id': normalized_user_id,
        'conversation_id': conversation_id,
        'owner_user_id': owner_user_id,
        'is_owner': False,
        'is_collaboration_source': True,
        'collaboration_conversation': collaboration_conversation,
        'collaboration_conversation_id': str(collaboration_conversation.get('id') or '').strip(),
        'collaboration_access': collaboration_access,
        'group_id': group_id,
        'group_role': str((collaboration_access or {}).get('group_role') or '').strip(),
    }
