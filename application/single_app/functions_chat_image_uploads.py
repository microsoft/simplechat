# functions_chat_image_uploads.py
"""Save chat image bytes to the conversation's blob folder.

Version: 1.0.402
Implemented in: 1.0.402

Moved from ``functions_simplechat_operations`` so image generation and image editing can store an
image without importing the chat operations module. It reads the clients and the container name
through the ``config`` module, which are the same objects the old import bound.
"""

import mimetypes
import os
from typing import Any, Dict

import config
from blob_container_readiness import write_blob_with_container_recovery
from functions_appinsights import log_event
from functions_orchestration_execution_policy import require_generated_file_publication_allowed

__all__ = ['_normalize_chat_image_file_name', 'upload_chat_image_bytes_for_user']


def _normalize_chat_image_file_name(file_name: str, content_type: str = "image/png") -> str:
    normalized_file_name = str(file_name or "").replace("\\", "/").split("/")[-1].strip()
    normalized_content_type = str(content_type or "image/png").split(";", 1)[0].strip().lower() or "image/png"
    guessed_extension = mimetypes.guess_extension(normalized_content_type) or ".png"

    if not normalized_file_name:
        return f"chat-image{guessed_extension}"

    base_name, extension = os.path.splitext(normalized_file_name)
    if extension:
        return normalized_file_name

    normalized_base_name = base_name.strip() or normalized_file_name.strip() or "chat-image"
    return f"{normalized_base_name}{guessed_extension}"


def upload_chat_image_bytes_for_user(
    user_id: str,
    conversation_id: str,
    message_id: str,
    file_name: str,
    image_bytes: bytes,
    content_type: str = "image/png",
    image_source: str = "generated",
) -> Dict[str, Any]:
    """Upload chat image bytes to the conversation blob folder and return message fields."""
    require_generated_file_publication_allowed()
    normalized_user_id = str(user_id or "").strip()
    normalized_conversation_id = str(conversation_id or "").strip()
    normalized_message_id = str(message_id or "").strip()
    normalized_content_type = str(content_type or "image/png").split(";", 1)[0].strip() or "image/png"
    normalized_image_source = str(image_source or "generated").strip().lower() or "generated"

    if not normalized_user_id or not normalized_conversation_id or not normalized_message_id:
        raise ValueError("user_id, conversation_id, and message_id are required")
    if not isinstance(image_bytes, (bytes, bytearray)) or not image_bytes:
        raise ValueError("image_bytes are required")

    blob_service_client = config.CLIENTS.get("storage_account_office_docs_client")
    if not blob_service_client:
        raise RuntimeError("Blob storage client not available")

    file_content_bytes = bytes(image_bytes)
    normalized_file_name = _normalize_chat_image_file_name(file_name, normalized_content_type)
    blob_path = (
        f"{normalized_user_id}/{normalized_conversation_id}/images/"
        f"{normalized_message_id}/{normalized_file_name}"
    )
    blob_client = blob_service_client.get_blob_client(
        container=config.storage_account_personal_chat_container_name,
        blob=blob_path,
    )
    write_blob_with_container_recovery(
        blob_service_client, config.storage_account_personal_chat_container_name,
        lambda: blob_client.upload_blob(
            file_content_bytes, overwrite=True,
            metadata={
                "conversation_id": normalized_conversation_id, "user_id": normalized_user_id,
                "message_id": normalized_message_id, "chat_image": "true",
                "image_source": normalized_image_source,
            },
        ),
        before_retry=require_generated_file_publication_allowed, log=log_event,
    )

    log_event(
        "[SIMPLE_CHAT] Chat image saved to blob storage",
        {
            "conversation_id": normalized_conversation_id,
            "message_id": normalized_message_id,
            "blob_container": config.storage_account_personal_chat_container_name,
            "blob_path": blob_path,
            "content_type": normalized_content_type,
            "image_source": normalized_image_source,
            "image_size": len(file_content_bytes),
        },
        debug_only=True,
    )

    return {
        "content": f"/api/image/{normalized_message_id}",
        "filename": normalized_file_name,
        "file_content_source": "blob",
        "blob_container": config.storage_account_personal_chat_container_name,
        "blob_path": blob_path,
        "mime_type": normalized_content_type,
        "image_size": len(file_content_bytes),
    }
