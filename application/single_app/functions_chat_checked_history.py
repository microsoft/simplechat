# functions_chat_checked_history.py
"""Read stored chat messages with the result of their content check applied.

A marked message is read again before anyone sees it, so a removed reply stays removed in shared
and cached copies. Reviewing a message lives in ``functions_chat_content_review``, which is built on
these reads.
"""

from dataclasses import dataclass

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from content_screening.contracts import ScreeningError, ScreeningValidationError
from functions_chat_content_checks import (
    CHECK_METADATA, REMOVED_REPLY_MESSAGE, ChatContentDecision, retract_message_content,
    strip_private_chat_checks,
)


class ChatContentReviewError(ScreeningError):
    code = "chat_content_check_unavailable"
    public_message = "The chat content check could not be completed. Reload and try again."


@dataclass
class ChatReviewStores:
    messages: object
    conversations: object
    shared_messages: object
    shared_conversations: object
    safety: object | None = None
    notifications: object | None = None

    def message_container(self, source):
        if source not in ("chat", "shared"):
            raise ScreeningValidationError("The chat message source is invalid.")
        return self.messages if source == "chat" else self.shared_messages

    def conversation_container(self, source):
        self.message_container(source)
        return self.conversations if source == "chat" else self.shared_conversations


def get_chat_review_stores():
    from config import (
        cosmos_messages_container, cosmos_conversations_container,
        cosmos_collaboration_messages_container, cosmos_collaboration_conversations_container,
        cosmos_safety_container, cosmos_notifications_container,
    )

    return ChatReviewStores(
        cosmos_messages_container, cosmos_conversations_container,
        cosmos_collaboration_messages_container, cosmos_collaboration_conversations_container,
        cosmos_safety_container, cosmos_notifications_container,
    )


def _summary(message):
    return (message.get("metadata") or {}).get(CHECK_METADATA) or {}


def reply_is_retracted(message):
    return bool(((message or {}).get("metadata") or {}).get("content_moderation", {}).get("removed"))


def refresh_checked_message(message, *, source=None, stores=None):
    """Refresh already-authorized marked messages, including stale shared/cache copies."""
    if not isinstance(message, dict):
        return message
    metadata = message.get("metadata") or {}
    if not metadata.get("content_moderation") and not metadata.get(CHECK_METADATA):
        return message
    stores = stores or get_chat_review_stores()
    source = source or ("shared" if "message_kind" in message and "sender" in metadata else "chat")
    source_conversation = metadata.get("source_conversation_id")
    source_message = metadata.get("source_message_id")
    mirrored = source == "shared" and bool(source_conversation and source_message)
    conversation_id = source_conversation if mirrored else message.get("conversation_id")
    message_id = source_message if mirrored else message.get("id")
    if not conversation_id or not message_id:
        raise ChatContentReviewError()
    try:
        current = stores.message_container("chat" if mirrored else source).read_item(
            item=message_id, partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError:
        raise ChatContentReviewError("This message is no longer available.") from None
    if current.get("conversation_id") != conversation_id:
        raise ChatContentReviewError()
    if mirrored:
        if reply_is_retracted(current):
            summary = _summary(current)
            decision = ChatContentDecision(
                "chat_output", "findings", "block", summary,
                current.get("content") or REMOVED_REPLY_MESSAGE,
            )
            return retract_message_content(message, decision)
        return message
    return current


def checked_history_messages(messages, *, stores=None, for_model=False):
    result = []
    for message in messages or []:
        current = refresh_checked_message(message, stores=stores)
        if for_model and _summary(current).get("decision") == "block":
            continue
        result.append(current)
    return result


def retracted_stream_payload(conversation_id, message_id, *, stores=None):
    if not conversation_id or not message_id:
        return None
    stores = stores or get_chat_review_stores()
    try:
        message = stores.messages.read_item(item=message_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        return None
    if message.get("conversation_id") != conversation_id or not reply_is_retracted(message):
        return None
    return {
        "done": True, "role": "safety", "blocked": True, "replace_content": True,
        "conversation_id": conversation_id, "message_id": message_id,
        "content": message["content"], "full_content": message["content"],
        "metadata": strip_private_chat_checks(message.get("metadata") or {}, metadata=True),
        "hybrid_citations": [], "web_search_citations": [], "agent_citations": [],
    }
