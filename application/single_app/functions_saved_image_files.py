# functions_saved_image_files.py
"""The files behind saved images: one per version, in the storage of the workspace that owns the image.

An image's record names no file, so nothing that works on uploaded files can reach one. The location is
kept with each version in ``functions_artifact_content`` and never sent to a browser. The conversation an
image came from keeps its own file, so neither depends on the other.
"""

import logging
import os
import tempfile
import uuid
from copy import deepcopy

from azure.core.exceptions import ResourceNotFoundError

import config
from blob_container_readiness import write_blob_with_container_recovery
from functions_appinsights import log_event
from functions_image_edit import load_current_image_bytes, load_image_bytes_from_blob, store_revision_image
from functions_message_image_revisions import (
    IMAGE_REVISIONS_METADATA_KEY,
    _seed_entry,
    read_current_index,
    read_image_revisions,
    read_revisions,
    revision_blob_location,
)


_EXTENSIONS = {"image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}
_LOCATION_FIELDS = ("blob_container", "blob_path", "mime_type")


def _client():
    return config.CLIENTS.get("storage_account_office_docs_client")


def image_storage_available():
    return _client() is not None


def image_extension(mime_type):
    return _EXTENSIONS.get(str(mime_type or "").lower(), ".png")


def served_image_type(mime_type):
    """The type a file is sent to a browser as: a picture type, whatever the record says."""
    known = str(mime_type or "").lower()
    return known if known in _EXTENSIONS else "image/png"


def store_image_file(scope, artifact_id, image_bytes, mime_type):
    """Write one version's file and return its location. Every file gets a name of its own."""
    client = _client()
    if client is None:
        raise RuntimeError("File storage is not set up.")
    kind, owner_id = scope.split(":", 1)
    container = (
        config.storage_account_group_documents_container_name if kind == "group"
        else config.storage_account_user_documents_container_name
    )
    path = f"{owner_id}/artifacts/{artifact_id}/{uuid.uuid4().hex}{image_extension(mime_type)}"
    blob = client.get_blob_client(container=container, blob=path)
    write_blob_with_container_recovery(
        client, container,
        lambda: blob.upload_blob(bytes(image_bytes), overwrite=True, metadata={"artifact_id": artifact_id}),
        log=log_event,
    )
    return {"blob_container": container, "blob_path": path, "mime_type": mime_type or "image/png"}


def load_version_file(revision):
    """A version's type and bytes, or None when it has no file of its own."""
    location = revision_blob_location(revision)
    if location is None:
        return None
    return location["mime_type"], load_image_bytes_from_blob(location["blob_container"], location["blob_path"])


def delete_version_files(revisions):
    """Remove the files of versions nothing shows any more. A file left behind is logged, never an error."""
    client = _client()
    for revision in revisions:
        location = revision_blob_location(revision)
        if location is None or client is None:
            continue
        try:
            client.get_blob_client(container=location["blob_container"], blob=location["blob_path"]).delete_blob()
        except ResourceNotFoundError:
            continue
        except Exception as error:
            log_event(
                "[SAVED_IMAGES] The file of a removed version could not be deleted.",
                extra={"revision_id": revision.get("id"), "error_type": type(error).__name__},
                level=logging.WARNING,
            )


def image_history(message):
    """An image's versions as its message holds them, the original first: ``(revisions, current id, chat)``."""
    entry = read_image_revisions(message)
    if not read_revisions(entry):
        entry = _seed_entry(message, "")
        # The same id each time, so a save that is repeated finds what it stored before.
        entry["revisions"][0]["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"image-original:{message['id']}"))
        entry["revisions"][0]["timestamp"] = str(message.get("timestamp") or "") or entry["revisions"][0]["timestamp"]
    revisions = [deepcopy(revision) for revision in read_revisions(entry)]
    chat = [dict(turn) for turn in entry.get("chat") or [] if isinstance(turn, dict)]
    return revisions, revisions[read_current_index(entry)]["id"], chat


def copy_version_files(scope, artifact_id, revisions, *, message=None, content=""):
    """The same versions, each with a file of its own in the workspace.

    A version without a file is the image as the message holds it.
    """
    copied = []
    try:
        for revision in revisions:
            found = load_version_file(revision)
            if found is None:
                metadata = {
                    key: value for key, value in ((message or {}).get("metadata") or {}).items()
                    if key != IMAGE_REVISIONS_METADATA_KEY
                }
                found = load_current_image_bytes({**(message or {}), "metadata": metadata}, content)
            mime_type, image_bytes = found
            location = store_image_file(scope, artifact_id, image_bytes, mime_type)
            kept = {key: value for key, value in revision.items() if key not in _LOCATION_FIELDS}
            copied.append({**kept, **location})
    except Exception:
        delete_version_files(copied)
        raise
    return copied


def copy_to_conversation(revision, *, owner_user_id, conversation_id, message_id):
    """Give a conversation its own file of a version, before the saved image goes."""
    mime_type, image_bytes = load_version_file(revision)
    return store_revision_image(
        owner_user_id=owner_user_id, conversation_id=conversation_id, message_id=message_id,
        image_bytes=image_bytes, mime_type=mime_type,
    )


def describe_image(revision, analyze):
    """What the image model sees in a version, or an empty result when it can't say.

    ``analyze(path)`` runs the application's image analysis on a file.
    """
    found = load_version_file(revision)
    if found is None:
        return {}
    mime_type, image_bytes = found
    handle, path = tempfile.mkstemp(suffix=image_extension(mime_type))
    try:
        with os.fdopen(handle, "wb") as image_file:
            image_file.write(image_bytes)
        seen = analyze(path)
    finally:
        os.remove(path)
    if not isinstance(seen, dict) or "error" in seen or not isinstance(seen.get("description"), str):
        return {}
    text = seen.get("text")
    return {
        "description": seen["description"][:6000],
        "visible_text": text[:3000] if isinstance(text, str) else "",
    }
