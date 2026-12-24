# functions_action_files.py
"""Save a file an action's function made, in the conversation the call runs for.

Version: 1.0.478
Implemented in: 1.0.478

The one place a plugin saves a file. The plugin declares the function and its formats in
``PUBLISHED_FILE_FORMATS``; nothing else can be saved here. In an orchestrated step the save is recorded
with the step, so the end of the run lists the file from that record. A step that runs again with the
same content, or for an export the same version of the same map, gets the file it already saved.

The storage modules load when a file is saved, not when a plugin is described.
"""

import logging
import re
from hashlib import sha256
from io import BytesIO

from functions_appinsights import log_event
from functions_generated_artifact_address import generated_chat_artifact_address
from functions_orchestration_execution_policy import OrchestrationFilePolicyError, publisher_file_scope
from functions_published_files import PUBLISHED_FILE_CAPABILITY, published_file_card
from public_errors import PublicError, PublicValueError


MAX_FILE_NAME_LENGTH = 100
_UNSAFE_NAME_CHARACTERS = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]+')


class ActionFileError(PublicValueError):
    """The file was not saved. The message says why and is safe to show."""


def action_file_name(file_name, file_format, fallback):
    """A plain file name with the format's extension, whatever the model wrote."""
    stem = _UNSAFE_NAME_CHARACTERS.sub(" ", str(file_name or "").replace("\\", "/").split("/")[-1])
    stem = re.sub(rf"\.({re.escape(file_format)}|json|xml)$", "", " ".join(stem.split()), flags=re.IGNORECASE)
    return f"{stem[:MAX_FILE_NAME_LENGTH].strip(' .') or fallback}.{file_format}"


def _saved_before(address, conversation_id, key, file_format, summary):
    """The card of the file this step already saved under this key, or None."""
    from azure.cosmos.exceptions import CosmosResourceNotFoundError
    from config import cosmos_messages_container

    try:
        message = cosmos_messages_container.read_item(
            item=address["artifact_message_id"], partition_key=conversation_id,
        )
    except CosmosResourceNotFoundError:
        return None
    metadata = message.get("metadata") or {}
    if (
        message.get("role") != "file" or message.get("filename") != address["file_name"]
        or metadata.get("generated_artifact_idempotency_key") != key
    ):
        return None
    return published_file_card(
        {"id": message["id"], "file_name": message["filename"], "output_format": file_format}, conversation_id, summary,
    )


def save_action_file(
    plugin, function_name, *, file_name, content, file_format, user_id, conversation_id, summary="", identity="",
):
    """Save the bytes and return the file's card. Raises ``ActionFileError`` when nothing was saved.

    ``identity`` names what the file is of, for content that differs each time it is written, such as an
    export that states when it was made. Without it the content is its own identity.
    """
    if not user_id or not conversation_id:
        raise ActionFileError("A file can only be saved in a conversation.")
    try:
        with publisher_file_scope(
            plugin.PUBLISHED_FILE_FORMATS, function_name, file_format, user_id=user_id, conversation_id=conversation_id,
        ) as step:
            from functions_simplechat_operations import upload_generated_file_artifact_stream_for_user

            key = ""
            if step is not None:
                source = f"{function_name}:{identity}".encode("utf-8") if identity else content
                key = f"action-file:v1:{step.run_id}:{step.step_id}:{file_format}:" + sha256(
                    file_name.encode("utf-8") + b"\0" + source
                ).hexdigest()
                address = generated_chat_artifact_address(user_id, conversation_id, file_name, key, "")
                saved = _saved_before(address, conversation_id, key, file_format, summary)
                if saved is not None:
                    step.record(saved)
                    return saved
            message = upload_generated_file_artifact_stream_for_user(
                user_id, conversation_id, file_name, BytesIO(content), len(content),
                capability=PUBLISHED_FILE_CAPABILITY, output_format=file_format, summary=summary,
                artifact_idempotency_key=key,
            )["message"]
            card = published_file_card(message, conversation_id, summary)
            if step is not None:
                step.record(card)
            return card
    except OrchestrationFilePolicyError as exc:
        raise ActionFileError("This step may not save a file.") from exc
    except PublicError as exc:
        raise ActionFileError(exc.public_message) from exc
    except Exception as exc:
        # No name, content or place: a map file can be sensitive.
        log_event(
            "[ACTION_FILES] A file could not be saved.",
            extra={"function_name": function_name, "output_format": file_format, "error_type": type(exc).__name__},
            level=logging.ERROR,
        )
        raise ActionFileError("The file could not be saved. Nothing was stored.") from exc
