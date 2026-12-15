# functions_chat_artifact_access.py
"""Load the message of a generated chat file for a person who may open it."""

from azure.cosmos.exceptions import CosmosResourceNotFoundError

from config import cosmos_conversations_container, cosmos_messages_container
from content_screening.access import assert_document_available
from functions_collaboration_participation import build_conversation_participation_context
from functions_generated_file_approvals import assert_generated_file_approval_allows_download
from functions_simplechat_operations import assert_generated_chat_artifact_is_published_for_user


def _get_authorized_chat_artifact_message(user_id, conversation_id, message_id):
    normalized_conversation_id = str(conversation_id or '').strip()
    normalized_message_id = str(message_id or '').strip()
    if not normalized_conversation_id or not normalized_message_id:
        raise ValueError('conversation_id and message_id are required')

    try:
        conversation_item = cosmos_conversations_container.read_item(
            item=normalized_conversation_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise LookupError('Conversation not found') from exc

    # Shared conversations are owned by their creator, so participants fail a plain ownership
    # comparison. Authorize them against the linked shared conversation instead.
    build_conversation_participation_context(user_id, conversation_item)

    try:
        message_item = cosmos_messages_container.read_item(
            item=normalized_message_id,
            partition_key=normalized_conversation_id,
        )
    except CosmosResourceNotFoundError as exc:
        raise LookupError('Chat artifact not found') from exc

    metadata = message_item.get('metadata', {}) or {}
    if message_item.get('role') != 'file' or not metadata.get('is_generated_chat_artifact', False):
        raise LookupError('Chat artifact not found')

    if str(message_item.get('file_content_source') or '').strip().lower() != 'blob':
        raise LookupError('Chat artifact content is unavailable')

    if not str(message_item.get('blob_container') or '').strip() or not str(message_item.get('blob_path') or '').strip():
        raise LookupError('Chat artifact content is unavailable')

    # Enforced independently of the export manifest checks below so a staged artifact stays
    # unreachable for every caller, including the participant who requested it.
    assert_generated_file_approval_allows_download(user_id, message_item)
    assert_generated_chat_artifact_is_published_for_user(user_id, message_item)
    # A generated file takes its access from this conversation, so the documents it was
    # made from are not rechecked. A workspace link names the active representation,
    # and reading that workspace document is an input read.
    if message_item.get("workspace_document_id"):
        assert_document_available(message_item["workspace_document_id"], user_id, purpose="chat_file")
    return message_item
