# functions_orchestration_backing_deletion.py
"""Delete a shared conversation's Orchestrate backing when the shared conversation is deleted.

Version: 1.0.392
Implemented in: 1.0.392

Moved unchanged from ``functions_orchestration_collaboration``. Deleting a backing fences its runs
and enrolls their generated files for cleanup, which reaches recovery and the orchestration
bootstrap; those sit above the collaboration storage that orchestrating in a shared conversation
uses. Collaboration deletion takes this function as an argument from its callers (the retention
policy and the collaboration route), so collaboration storage does not import orchestration.
"""

from functions_orchestration_collaboration import is_orchestration_backing


__all__ = ['delete_orchestration_backing']


def delete_orchestration_backing(
    collaboration, *, archiving_enabled, expected_user_id=None,
    conversation_container, message_container,
    archived_conversation_container=None, archived_message_container=None,
    not_found_error=None,
):
    """Delete a shared conversation's Orchestrate backing together with the shared conversation.

    Follows deleting a personal conversation: runs are fenced and their retained files enrolled
    for output cleanup, then messages, thoughts and the record are archived or deleted. A
    co-owner who didn't start the conversation removes it without deleting its creator's plans,
    as with the classic assistant's source conversation. The caller's containers, and the
    exception its container raises for a missing item, are used, and the deletion services load
    only once a backing is found. Returns the backing that was deleted, or None when there is none.
    """
    from azure.cosmos.exceptions import CosmosResourceNotFoundError

    not_found_error = not_found_error or CosmosResourceNotFoundError
    conversation_id = str((collaboration or {}).get('id') or '').strip()
    if not conversation_id:
        return None

    def read_backing():
        try:
            return conversation_container.read_item(item=conversation_id, partition_key=conversation_id)
        except not_found_error:
            return None

    backing = read_backing()
    if not is_orchestration_backing(backing):
        return None
    owner = str(backing.get('user_id') or '').strip()
    if not owner or (expected_user_id and owner != str(expected_user_id).strip()):
        return None

    # Deletion services reach application storage; they load only for a backing to delete.
    from functools import partial
    from datetime import datetime, timezone

    from azure.core import MatchConditions
    from functions_conversation_cache import invalidate_conversation_cache_for_item
    from functions_orchestration_artifacts import is_retained_orchestration_file
    from functions_orchestration_recovery import cleanup_conversation_checkpoints
    from functions_chat_analysis_cleanup import cleanup_chat_analysis_conversation
    from functions_chat_message_blob_files import delete_blob_backed_chat_message_files
    from functions_thoughts import archive_thoughts_for_conversation, delete_thoughts_for_conversation

    if archiving_enabled and (archived_conversation_container is None or archived_message_container is None):
        raise ValueError('Archiving a shared conversation backing needs its archive containers.')

    def authorize():
        current = read_backing()
        return is_orchestration_backing(current) and current.get('user_id') == owner

    cleanup_conversation_checkpoints(
        conversation_id, owner, authorize,
        message_container=message_container,
        conversation_container=conversation_container,
        output_cleanup=partial(_enroll_backing_outputs, owner, conversation_id),
        retain_committed=archiving_enabled,
    )
    messages = list(message_container.query_items(
        query='SELECT * FROM c WHERE c.conversation_id = @conversation_id',
        parameters=[{'name': '@conversation_id', 'value': conversation_id}],
        partition_key=conversation_id,
    ))
    cleanup_chat_analysis_conversation(conversation_id, owner, messages)
    direct_messages = [message for message in messages if not is_retained_orchestration_file(message)]
    if not archiving_enabled:
        delete_blob_backed_chat_message_files(direct_messages, conversation=backing)
    archived_at = datetime.now(timezone.utc).isoformat()
    direct_message_ids = {message['id'] for message in direct_messages}
    for message in messages:
        if archiving_enabled:
            archived_message_container.upsert_item({**message, 'archived_at': archived_at})
        if message['id'] not in direct_message_ids:
            continue
        try:
            message_container.delete_item(message['id'], partition_key=conversation_id)
        except not_found_error:
            # Another deletion path may have removed it between the query and delete.
            pass
    if archiving_enabled:
        archive_thoughts_for_conversation(conversation_id, owner)
        archived_conversation_container.upsert_item({**backing, 'archived_at': archived_at})
    else:
        delete_thoughts_for_conversation(conversation_id, owner)
    current = read_backing()
    if current is not None:
        # Conditional, so a backing that changed after cleanup is left for a retry.
        conversation_container.delete_item(
            item=conversation_id, partition_key=conversation_id,
            etag=current.get('_etag'), match_condition=MatchConditions.IfNotModified,
        )
    invalidate_conversation_cache_for_item(backing, reason='orchestration_backing_deleted')
    return backing


def _enroll_backing_outputs(user_id, conversation_id, run_id):
    """Initialize deletion-only output cleanup for one of the backing's runs."""
    from functions_orchestration_bootstrap import build_orchestration_cleanup_service

    return build_orchestration_cleanup_service(user_id, conversation_id).enroll_run_cleanup(run_id)
