# functions_conversation_reference_runtime.py
"""Operation-bound wiring for private conversation references; no startup client creation."""

from copy import deepcopy

from functions_conversation_references import (
    ConversationReferenceError, ConversationReferenceService, normalize_conversation_references,
)


def get_conversation_reference_service():
    # Config owns these clients; resolve them only after web/scheduler bootstrap completes.
    from config import cosmos_conversations_container, cosmos_messages_container
    from functions_chat_checked_history import checked_history_messages

    return ConversationReferenceService(
        cosmos_conversations_container,
        cosmos_messages_container,
        project_messages=lambda messages: checked_history_messages(messages, for_model=True),
    )


def authorize_private_conversation(user_id, conversation_id):
    return get_conversation_reference_service().authorize(user_id, conversation_id)


def search_conversation_references(user_id, query="", offset=0, limit=10, search_content=False, exclude_conversation_id=None):
    return get_conversation_reference_service().search(
        user_id, query, offset=offset, limit=limit, search_content=search_content,
        exclude_conversation_id=exclude_conversation_id,
    )


def resolve_conversation_references(user_id, references, query="", destination_id=None, max_tokens=4000):
    return get_conversation_reference_service().resolve(
        user_id, references, query, destination_id=destination_id, max_tokens=max_tokens,
    )


def resolve_conversation_snapshot(user_id, references, *, query='', destination_id=None, snapshot=None, resolver=None):
    """Keep excerpts stable while rechecking current access, deletion and masking on reuse."""
    if resolver is None:
        resolver = resolve_conversation_references
    references = normalize_conversation_references(references)
    if snapshot is None:
        return resolver(user_id, references, query=query, destination_id=destination_id, max_tokens=4000)
    selected = {}
    for excerpt in snapshot.get('excerpts') or []:
        selected.setdefault(excerpt['conversation_id'], []).append(excerpt['message_id'])
    narrowed = [
        {**reference, **({'message_ids': selected[reference['id']]} if selected.get(reference['id']) else {})}
        for reference in references
    ]
    current = resolver(user_id, narrowed, query='', destination_id=destination_id, max_tokens=4000)
    current_by_id = {
        (item['conversation_id'], item['message_id']): item for item in current.get('excerpts') or []
    }
    for previous in snapshot.get('excerpts') or []:
        now = current_by_id.get((previous['conversation_id'], previous['message_id']))
        if now is None or any(now.get(key) != previous.get(key) for key in ('role', 'content', 'timestamp')):
            raise ConversationReferenceError(
                'conversation_reference_changed',
                'Conversation evidence changed or became unavailable. Start a new run to refresh it.', 409,
            )
    return deepcopy(snapshot)
