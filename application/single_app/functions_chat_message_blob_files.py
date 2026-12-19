# functions_chat_message_blob_files.py
"""Delete the blob-backed files and working memory that chat messages reference.

Version: 1.0.392
Implemented in: 1.0.392

Moved from ``functions_simplechat_operations`` so conversation deletion, retention and
collaboration cleanup can remove chat files without importing the chat operations module. It reads
the config values through the ``config`` module, which are the same objects the old import bound.
"""

from typing import Any, Dict, Iterable, Optional

import config
from conversation_memory_lifecycle import delete_referenced_conversation_memory
from functions_appinsights import log_event
from functions_conversation_memory import MemoryContext


__all__ = ['delete_blob_backed_chat_message_files']


def delete_blob_backed_chat_message_files(
    messages: Iterable[Dict[str, Any]],
    raise_on_error: bool = False,
    conversation: Optional[Dict[str, Any]] = None,
) -> int:
    """Delete blob-backed chat files referenced by the provided message documents."""
    messages = list(messages or [])
    memory_context = None
    if conversation and conversation.get("m365_working_memory"):
        memory_context = MemoryContext(
            config.TENANT_ID, conversation["user_id"], conversation["id"], conversation["user_id"],
        )
    blob_service_client = config.CLIENTS.get("storage_account_office_docs_client")
    has_memory = memory_context is not None or any(
        isinstance(message, dict) and message.get("artifact_kind") == "conversation_memory"
        for message in messages
    )
    if blob_service_client is None and has_memory:
        # Cleanup uses the same configured account even when citation display is disabled.
        from functions_settings import get_settings
        blob_service_client = config.build_enhanced_citations_blob_service_client(get_settings())
    if not blob_service_client:
        if raise_on_error or memory_context is not None or any(
            message.get("artifact_kind") == "conversation_memory"
            for message in messages if isinstance(message, dict)
        ):
            raise RuntimeError("Blob storage client is unavailable for chat file cleanup")
        return 0

    deleted_count = delete_referenced_conversation_memory(
        messages,
        blob_service_client,
        tenant_id=config.TENANT_ID,
        read_conversation=lambda conversation_id: config.cosmos_conversations_container.read_item(
            item=conversation_id, partition_key=conversation_id,
        ),
        log_event=log_event,
        conversation_context=memory_context,
    )
    deleted_targets = set()

    for message in messages or []:
        if not isinstance(message, dict):
            continue

        if str(message.get("file_content_source") or "").strip().lower() != "blob":
            continue

        blob_container = str(message.get("blob_container") or "").strip()
        blob_path = str(message.get("blob_path") or "").strip()
        if not blob_container or not blob_path:
            continue

        target = (blob_container, blob_path)
        if target in deleted_targets:
            continue

        try:
            blob_client = blob_service_client.get_blob_client(
                container=blob_container,
                blob=blob_path,
            )
            if not blob_client.exists():
                deleted_targets.add(target)
                continue

            blob_client.delete_blob()
            deleted_targets.add(target)
            deleted_count += 1
        except Exception as exc:
            if raise_on_error:
                raise
            log_event(
                "[SIMPLE_CHAT] Failed to delete blob-backed chat file",
                {
                    "blob_container": blob_container,
                    "blob_path": blob_path,
                    "error": str(exc),
                },
                debug_only=True,
            )

    return deleted_count
