# history.py
"""Conversation history as a reader may see it now.

The document access rules live in ``content_screening.access``. Showing a stored conversation also
refreshes checked messages and cleans generated files, which are built on those rules, so it sits
above them.
"""

from collections.abc import Mapping
from copy import deepcopy
from importlib import import_module

from content_screening.access import (
    PROVENANCE_FIELD,
    _current_user_id,
    _screened,
    assert_current_request_sources_available,
    assert_document_available,
    assert_document_chunks_available,
    document_provenance,
)
from content_screening.contracts import SCREENING_FIELD, ScreeningError, public_screening_summary


def refresh_workspace_attachment(message, user_id=None):
    """Replace workspace-backed history with only the currently admitted text."""
    metadata = message.get("metadata") if isinstance(message.get("metadata"), Mapping) else {}
    attachment = metadata.get("workspace_attachment") or {}
    document_id = message.get("workspace_document_id") or (
        attachment.get("document_id") if isinstance(attachment, Mapping) else None
    )
    if not document_id or message.get("role") not in {"file", "image"}:
        return message
    user_id = _current_user_id(user_id)
    document = assert_document_available(document_id, user_id, purpose="history")
    if not _screened(document):
        return message
    helpers = import_module("functions_documents")
    chunks = helpers.get_ordered_document_chunks(
        document["id"], user_id=user_id, group_id=document.get("group_id"),
        public_workspace_id=document.get("public_workspace_id"),
    )
    chunks = assert_document_chunks_available(chunks, document, user_id)
    text = "\n\n".join(chunk.get("chunk_text", "") for chunk in chunks)
    safe = {
        key: deepcopy(message[key]) for key in (
            "id", "conversation_id", "timestamp", "created_at", "updated_at",
            "is_table", "active_thread", "thread_id",
        ) if key in message
    }
    safe.update({
        "role": "file", "content": "", "file_content": text, "extracted_text": text,
        "filename": document.get("file_name"), "file_name": document.get("file_name"),
        "workspace_document_id": document["id"], "file_content_source": "workspace",
        "vision_analysis": {}, PROVENANCE_FIELD: document_provenance(document),
        "metadata": {
            **({"thread_info": deepcopy(metadata["thread_info"])} if "thread_info" in metadata else {}),
            "workspace_attachment": {
                "document_id": document["id"], "file_name": document.get("file_name"),
                "scope": document_provenance(document)["scope_type"],
                "group_id": document.get("group_id"),
                "public_workspace_id": document.get("public_workspace_id"),
                "status": document.get("status"), SCREENING_FIELD: public_screening_summary(document),
                PROVENANCE_FIELD: document_provenance(document),
            },
        },
    })
    return safe


def public_history_messages(messages, user_id=None):
    """Return conversation history without rechecking where generated content came from.

    Assistant and tool messages, and the citations stored with them, take their access
    from the conversation the caller already authorized, so their sources are never
    checked again. A file or image message backed by a workspace document is an input
    read: only that message is replaced when the reader can no longer open the document
    or it is held.
    """
    # This read boundary already has conversation authorization. Keep the chat
    # adapter out of the document contracts' import/bootstrap dependency chain.
    from functions_chat_content_checks import strip_private_chat_checks

    user_id = _current_user_id(user_id)
    safe_messages = []
    flask = import_module("flask")
    for message in messages or []:
        if not isinstance(message, Mapping):
            continue
        request_context = flask.has_request_context()
        previous_error = getattr(flask.g, "content_screening_error", None) if request_context else None
        previous_sources = dict(getattr(flask.g, "content_screening_sources", {}) or {}) if request_context else {}
        try:
            if (message.get("metadata") or {}).get("content_moderation"):
                from functions_chat_checked_history import refresh_checked_message

                message = refresh_checked_message(message)
            refreshed = refresh_workspace_attachment(message, user_id)
        except (ScreeningError, LookupError, PermissionError):
            if request_context:
                flask.g.content_screening_error = previous_error
                flask.g.content_screening_sources = previous_sources
            safe = {
                key: deepcopy(message[key]) for key in (
                    "id", "conversation_id", "role", "timestamp", "created_at", "updated_at",
                    "workspace_document_id", "thread_id", "active_thread",
                ) if key in message
            }
            safe.update({
                "role": "file" if message.get("role") == "image" else message.get("role"),
                "content": "Source content is unavailable pending document screening and review.",
                "file_content": "", "extracted_text": "",
                "agent_citations": [], "hybrid_citations": [], "web_search_citations": [],
                "content_unavailable": True, "content_screening_error": "document_under_review",
            })
            safe_messages.append(safe)
        else:
            # Generated files keep their container checks (conversation, workflow or
            # orchestration run) and lose only private storage bindings here; their
            # source documents are not rechecked. Operational failures must escape
            # rather than become an unrelated document-screening hold.
            from functions_generated_artifact_sources import sanitize_generated_artifact_history

            safe_messages.append(strip_private_chat_checks(
                deepcopy(sanitize_generated_artifact_history(refreshed, user_id)),
            ))
    assert_current_request_sources_available(user_id)
    return safe_messages
