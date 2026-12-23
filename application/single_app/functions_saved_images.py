# functions_saved_images.py
"""Showing and changing generated images saved to a workspace.

Saving, reading in place, approval and deleting are shared with charts and diagrams in
``functions_saved_blocks``. What is different about an image is here: its versions are files, served
through the application, and a new one is always made by the image model.
"""

import re

from functions_artifact_content import read_head, read_revision
from functions_assist_submissions import (
    SUBMISSION_CONFLICT,
    SUBMISSION_CONFLICT_CODE,
    SUBMISSION_CONFLICT_MESSAGE,
    SUBMISSION_REPLAY,
    SubmissionIdError,
    classify_submission,
    normalize_submission_id,
)
from functions_image_edit import revise_image_message
from functions_image_references import _default_document_reader, _default_image_loader
from functions_map_artifacts import record_scope
from functions_message_image_revisions import (
    IMAGE_REVISIONS_METADATA_KEY,
    MAX_CHAT_CONTENT_LENGTH,
    ORIGIN_AI,
    ImageRevisionError,
    append_image_chat_turn,
    read_image_revisions,
    resolve_current_revision,
    resolve_image_message_content,
    saved_image_reference,
    serialize_image_revisions,
    set_current_image_revision,
)
from functions_model_connection_requests import read_model_selection
from functions_saved_blocks import (
    IMAGE_HASH,
    IMAGE_KIND,
    SavedBlockError,
    _access,
    _read_conversation,
    _remove_unused_files,
    list_attached_blocks,
    open_saved_block,
    read_block_record,
)
from functions_saved_image_files import (
    delete_version_files,
    image_extension,
    load_version_file,
    store_image_file,
)


DOWNLOAD_NAME_LIMIT = 80


# --- Showing --------------------------------------------------------------------------------------


def _version(record, access, shown_revision_id, revision_id):
    """One stored version a person may see: any while the item is live for them, else the one last shown."""
    head = read_head(record["id"])
    if head is None:
        return None
    if access is None:
        revision_id = shown_revision_id
    elif revision_id not in head["revision_ids"]:
        revision_id = head["current_revision_id"]
    return read_revision(record["id"], revision_id) if revision_id else None


def saved_image_version(message, user_id, conversation, revision_id=""):
    """The stored version to serve for an image message, or None when the message's own image applies.

    ``conversation`` is one the person can open and the message belongs to. Someone the item is no longer
    shared with gets the one version the conversation last showed them, whichever they ask for.
    """
    entry = read_image_revisions(message)
    artifact = saved_image_reference(entry)
    if artifact is None:
        return None
    record = read_block_record(artifact["document_id"], artifact.get("workspace") or "")
    if record is None:
        return None
    return _version(
        record, _access(user_id, record, conversation), (entry.get("shown") or {}).get("revision_id"), revision_id,
    )


def with_saved_version(message):
    """The message with the item's current version as its own, for code that reads an image's bytes.

    The caller has checked that the person can read the message's conversation.
    """
    if saved_image_reference(read_image_revisions(message)) is None:
        return message
    conversation = _read_conversation(message["conversation_id"])
    revision = saved_image_version(message, conversation.get("user_id"), conversation)
    if revision is None:
        return message
    return {**message, "metadata": {
        **(message.get("metadata") or {}), IMAGE_REVISIONS_METADATA_KEY: {"current": 0, "revisions": [revision]},
    }}


def readable_image(user_id, document_id, workspace="", *, conversation=None, revision_id=""):
    """``(record, version)`` of a saved image opened from Documents, or from a conversation it was added to."""
    record = read_block_record(document_id, workspace)
    if record is not None and record["artifact_type"] == IMAGE_KIND:
        access = _access(user_id, record)
        shown = ""
        if access is None and conversation is not None:
            shown = next((
                item["revision_id"] for item in list_attached_blocks(user_id, conversation, remember=False)
                if item["document_id"] == document_id
            ), "")
        if access is not None or shown:
            revision = _version(record, access, shown, revision_id)
            if revision is not None:
                return record, revision
    # One answer for a missing image and one the person can't open, so neither is confirmed.
    raise SavedBlockError("This item isn't available.", 404)


def read_saved_image_file(document_id, user_id, *, group_id=None):
    """``(document, bytes)`` of a saved image, or None for a document that isn't one."""
    workspace = f"group:{group_id}" if group_id else "personal"
    record = read_block_record(document_id, workspace)
    if record is None or record["artifact_type"] != IMAGE_KIND:
        return None
    try:
        record, revision = readable_image(user_id, document_id, workspace)
    except SavedBlockError as error:
        raise LookupError("The saved image is not available.") from error
    mime_type, image_bytes = load_version_file(revision)
    return {"file_name": download_name(record["title"], mime_type)}, image_bytes


def _read_reference_document(document_id, user_id, *, group_id=None, public_workspace_id=None, **options):
    """A document chosen as a reference image. A saved image has no file of its own in Documents."""
    saved = None if public_workspace_id else read_saved_image_file(document_id, user_id, group_id=group_id)
    return saved or _default_document_reader(
        document_id, user_id, group_id=group_id, public_workspace_id=public_workspace_id, **options,
    )


def _load_reference_message(message, content):
    return _default_image_loader(with_saved_version(message), content)


# How reference images are read, for ``resolve_image_references``, with saved images among them.
REFERENCE_READERS = {"document_reader": _read_reference_document, "image_loader": _load_reference_message}


def download_name(title, mime_type):
    name = re.sub(r"[^\w .()-]+", " ", str(title or ""))
    return f"{' '.join(name.split())[:DOWNLOAD_NAME_LIMIT].strip(' .') or 'image'}{image_extension(mime_type)}"


# --- Changing -------------------------------------------------------------------------------------


def open_saved_image(user_id, message, *, conversation, shared_message_id=""):
    """The edit for an image that is a saved item, or None for one that keeps its own versions.

    In a shared conversation ``message`` is the original behind the one people see, and
    ``shared_message_id`` names the one they see.
    """
    if saved_image_reference(read_image_revisions(message)) is None:
        return None
    edit = open_saved_block(
        user_id, message, IMAGE_KIND, 0, IMAGE_HASH, conversation=conversation, shared=bool(shared_message_id),
        check=False,
    )
    if edit is not None and shared_message_id:
        edit.made_in.update(conversation_id=conversation["id"], message_id=shared_message_id)
    return edit


def _discard_files(document_id, files):
    """Delete files made for a version that was not stored. One that was, before a later step failed, stays."""
    head = read_head(document_id) if files else None
    if head is None:
        delete_version_files(files)
    else:
        _remove_unused_files(document_id, head, files)


def image_answer(edit, message, image_url, **extra):
    """What an image route answers with. The versions are the ones ``edit`` prepared for its reader."""
    entry = read_image_revisions(edit.presented(message))
    current = resolve_current_revision(entry) or {}
    return {
        "success": True, "message_id": message["id"], "method": current.get("method") or "",
        "model_deployment_name": current.get("model") or "",
        "image_url": resolve_image_message_content(message, image_url),
        "image_revisions": serialize_image_revisions(entry), **extra,
    }


def revise_saved_image(edit, message, request, settings, *, author_name, image_url):
    """Make a new version of a saved image and store it with the item. Returns the route's answer.

    ``request`` is the body of an image revision request. A version made on one that is no longer the
    newest is refused before the model is called, and again before it is stored.
    """
    origin = request.get("origin") or ORIGIN_AI
    try:
        submission_id = normalize_submission_id(request.get("submission_id")) if origin == ORIGIN_AI else None
    except SubmissionIdError as error:
        raise SavedBlockError(str(error)) from error

    def answered(state):
        if state == SUBMISSION_CONFLICT:
            raise SavedBlockError(SUBMISSION_CONFLICT_MESSAGE, 409, code=SUBMISSION_CONFLICT_CODE)
        return image_answer(edit, message, image_url, replayed=True) if state == SUBMISSION_REPLAY else None

    replay = answered(classify_submission(
        read_image_revisions(message).get("chat"), submission_id, request.get("instruction"), MAX_CHAT_CONTENT_LENGTH,
    ))
    if replay:
        return replay
    edit.check(message, request.get("expected_version"))

    unused = []

    def store_image(image_bytes, mime_type):
        location = store_image_file(record_scope(edit.record), edit.record["id"], image_bytes, mime_type)
        unused.append(location)
        return location

    try:
        result = revise_image_message(
            settings, message, owner_user_id="", conversation_id="", origin=origin,
            operation=request.get("operation", ""), instruction=request.get("instruction") or "",
            prompt=request.get("prompt") or "", mask_data_url=request.get("mask", ""),
            mask_regions=request.get("mask_regions") or 0, size=request.get("size") or "",
            quality=request.get("quality") or "", background=request.get("background") or "",
            author_id=edit.user_id, author_name=author_name, reload_message=lambda: edit.reload(message),
            submission_id=submission_id, model_selection=read_model_selection(request), store_image=store_image,
        )
        replay = answered(result["submission"])
        if replay:
            return replay
        if result["instruction"] and result["prompt"]:
            append_image_chat_turn(message, "user", result["instruction"], submission_id=submission_id)
            append_image_chat_turn(message, "assistant", result["prompt"], submission_id=submission_id)
        edit.save(message)
        unused.clear()
    except ImageRevisionError as error:
        raise SavedBlockError(str(error)) from error
    finally:
        _discard_files(edit.record["id"], unused)
    return image_answer(edit, message, image_url)


def restore_saved_image(edit, message, request, *, image_url):
    """Make an earlier version of a saved image the current one, for everyone it is shown to."""
    edit.check(message, request.get("expected_version"))
    try:
        set_current_image_revision(message, request.get("revision_id"))
    except ImageRevisionError as error:
        raise SavedBlockError(str(error)) from error
    edit.save(message)
    return image_answer(edit, message, image_url)
