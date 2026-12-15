# functions_personal_conversation_access.py
"""Create a personal conversation, and load one only for a person who may act in it."""

import uuid
from datetime import datetime

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from collaboration_models import is_shared_conversation_backing
from config import cosmos_conversations_container
from functions_activity_logging import log_conversation_creation
from functions_collaboration_participation import build_conversation_participation_context
from functions_conversation_cache import invalidate_conversation_cache_for_item


def _create_personal_conversation(user_id, conversation_id=None):
    """Create and persist a new personal conversation owned by the current user."""
    resolved_conversation_id = str(conversation_id or uuid.uuid4())
    conversation_item = {
        'id': resolved_conversation_id,
        'user_id': user_id,
        'last_updated': datetime.utcnow().isoformat(),
        'title': 'New Conversation',
        'context': [],
        'tags': [],
        'strict': False,
        'chat_type': 'new'
    }
    cosmos_conversations_container.upsert_item(conversation_item)

    log_conversation_creation(
        user_id=user_id,
        conversation_id=resolved_conversation_id,
        title='New Conversation',
        workspace_type='personal'
    )

    conversation_item['added_to_activity_log'] = True
    cosmos_conversations_container.upsert_item(conversation_item)
    invalidate_conversation_cache_for_item(conversation_item, reason="conversation_created")
    return conversation_item


def _resolve_authorized_conversation_context(user_id, conversation_id):
    """Load a conversation plus the access context that authorized the caller.

    Shared conversations are backed by a hidden source conversation owned by the shared
    conversation creator, so participants can never satisfy a plain ownership comparison even
    though they are legitimate members. The returned context distinguishes an owner acting in
    their own conversation from a participant acting inside a shared one, which downstream
    artifact writes use to decide whether an approval is required.
    """
    try:
        # bac-check: ignore - this is the access check: build_conversation_participation_context below refuses the caller.
        conversation_item = cosmos_conversations_container.read_item(
            item=conversation_id,
            partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise LookupError(f"Conversation {conversation_id} not found") from exc
    # Orchestrate's backing record shares its shared conversation's id. Chat in a shared
    # conversation runs through the shared conversation, never directly in that record.
    if is_shared_conversation_backing(conversation_item):
        raise LookupError(f"Conversation {conversation_id} not found")

    access_context = build_conversation_participation_context(user_id, conversation_item)
    return conversation_item, access_context


def _authorize_personal_conversation_access(user_id, conversation_id):
    """Load a personal conversation and ensure the caller may act in it."""
    conversation_item, _ = _resolve_authorized_conversation_context(user_id, conversation_id)
    return conversation_item
