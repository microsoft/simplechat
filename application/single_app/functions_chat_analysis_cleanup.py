# functions_chat_analysis_cleanup.py
"""Remove the saved Analyze results a chat owns when its messages or conversation are deleted.

Version: 1.0.392
Implemented in: 1.0.392

Moved unchanged from ``functions_saved_analysis`` so the conversation deletion paths can clean up
Analyze writes without importing saved-analysis formatting, which reaches orchestration and the
workflow runner.
"""

from collections.abc import Mapping

from functions_analysis_access import AnalysisResultUnavailable


__all__ = ['cleanup_chat_analysis_conversation', 'cleanup_chat_analysis_messages']


def cleanup_chat_analysis_messages(
    messages, *, conversation_id, owner_user_id=None, delete_result=None, delete_thoughts=None,
    fence_result=None,
):
    """Remove owned chat results, never an upstream workflow or mirrored result."""
    if delete_result is None:
        from functions_workflow_result_store import delete_chat_analysis_results
        delete_result = delete_chat_analysis_results
    targets = set()
    for message in messages:
        metadata = message.get("metadata") or {}
        pending_attempt = metadata.get("analysis_attempt_message_id")
        if message.get("role") == "user" and pending_attempt is not None:
            user_info = metadata.get("user_info") or {}
            actor = message.get("user_id") or user_info.get("user_id") or user_info.get("userId") or user_info.get("oid")
            if not isinstance(pending_attempt, str) or not pending_attempt or not isinstance(actor, str) or not actor:
                raise AnalysisResultUnavailable("analysis_lineage_invalid")
            if fence_result is None:
                from functions_workflow_result_store import fence_chat_analysis_results
                fence_result = fence_chat_analysis_results
            fence_result(actor, conversation_id, pending_attempt)
            targets.add((actor, pending_attempt))
        if any(metadata.get(field) for field in ("saved_analysis", "saved_analyses", "analysis_result_contexts")):
            if delete_thoughts is None:
                from functions_thoughts import delete_thoughts_for_message
                delete_thoughts = delete_thoughts_for_message
            user_info = metadata.get("user_info") or {}
            thought_owners = {
                value for value in (
                    owner_user_id, user_info.get("user_id"), user_info.get("userId"),
                    metadata.get("source_thought_user_id"),
                ) if value
            }
            for user_id in thought_owners:
                delete_thoughts(message["id"], user_id)
        descriptors = list(metadata.get("saved_analyses") or [])
        if metadata.get("saved_analysis"):
            descriptors.append(metadata["saved_analysis"])
        for descriptor in descriptors:
            binding = descriptor.get("binding") if isinstance(descriptor, Mapping) else None
            if (
                isinstance(binding, Mapping) and binding.get("kind") == "chat"
                and binding.get("conversation_id") == conversation_id
                and binding.get("message_id") == message.get("id")
            ):
                targets.add((binding["user_id"], binding["message_id"]))
        if (
            message.get("role") == "assistant"
            and ((metadata.get("document_action") or {}).get("type") == "analyze"
                 or (metadata.get("analyze") or {}).get("enabled"))
        ):
            user_info = metadata.get("user_info") or {}
            producer_user_id = user_info.get("user_id") or user_info.get("userId") or owner_user_id
            if producer_user_id:
                targets.add((producer_user_id, message["id"]))
    for user_id, message_id in targets:
        delete_result(user_id, conversation_id, message_id)


def cleanup_chat_analysis_conversation(conversation_id, owner_user_id, messages, *, delete_result=None):
    """Clean committed and interrupted Analyze writes before deleting their chat."""
    has_analysis = any(
        any((message.get("metadata") or {}).get(field) for field in ("saved_analysis", "saved_analyses"))
        or (message.get("metadata") or {}).get("analysis_attempt_message_id")
        or ((message.get("metadata") or {}).get("document_action") or {}).get("type") == "analyze"
        or ((message.get("metadata") or {}).get("analyze") or {}).get("enabled")
        for message in messages
    )
    if not has_analysis:
        return
    if delete_result is None:
        from functions_workflow_result_store import delete_chat_analysis_results
        delete_result = delete_chat_analysis_results
    owners = {owner_user_id} if owner_user_id else set()
    for message in messages:
        metadata = message.get("metadata") or {}
        user_info = metadata.get("user_info") or {}
        user_id = user_info.get("user_id") or user_info.get("userId")
        if user_id:
            owners.add(user_id)
        descriptors = list(metadata.get("saved_analyses") or [])
        if metadata.get("saved_analysis"):
            descriptors.append(metadata["saved_analysis"])
        for descriptor in descriptors:
            binding = descriptor.get("binding") if isinstance(descriptor, Mapping) else None
            if isinstance(binding, Mapping) and binding.get("kind") == "chat" and binding.get("conversation_id") == conversation_id:
                owners.add(binding["user_id"])
    for user_id in owners:
        delete_result(user_id, conversation_id)
