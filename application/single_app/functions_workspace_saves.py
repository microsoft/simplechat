# functions_workspace_saves.py
"""Saving the files a conversation makes to a workspace: where they go, how far each got, and when.

Three callers share one answer to "where does this file belong":

- the automatic save, for people who chose to always save (``functions_artifact_save_mode``),
- the state both interfaces draw the Save to workspace control from,
- the save itself, which ``functions_artifact_publication`` performs and records on the file.

A saved file is an ordinary document. Its receipt on the file's own message is the only record of the
save, so nothing here keeps a second copy of that state.
"""

import logging
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor

from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import current_app, has_app_context

from config import (
    cosmos_conversations_container,
    cosmos_group_documents_container,
    cosmos_messages_container,
    cosmos_public_documents_container,
    cosmos_user_documents_container,
)
from functions_appinsights import log_event
from functions_artifact_publication import (
    RECEIPTS_FIELD,
    decide_artifact_publication,
    enroll_legacy_artifact_publication,
    group_save_is_direct,
    is_direct_group_save,
    publish_generated_chat_artifact_for_user,
    workspace_save_request_id,
)
from functions_artifact_publication_readiness import PUBLICATION_BINDING
from functions_artifact_save_mode import ARTIFACT_SAVE_ALWAYS, read_artifact_save_mode
from functions_collaboration_participation import (
    build_conversation_participation_context,
    get_collaboration_conversation_for_source,
    is_group_collaboration_conversation,
)
from functions_documents import allowed_file
from functions_generated_file_approvals import (
    APPROVAL_STATE_PENDING,
    get_generated_file_approval_state,
)
from functions_group import (
    check_group_status_allows_operation,
    find_group_by_id,
    get_user_role_in_group,
)
from functions_settings import get_settings, get_user_settings
from public_errors import PublicLookupError, PublicValueError
from utils_cache import invalidate_group_search_cache


STATE_NOT_SAVED = "not_saved"
STATE_SAVED = "saved"
STATE_WAITING = "waiting_approval"
STATE_REJECTED = "rejected"
STATE_REMOVED = "removed"
STATE_UNCONFIRMED = "unconfirmed"
STATE_BLOCKED = "blocked"
# When a file has more than one save, the one that says most about where it is now.
_STATE_ORDER = (STATE_SAVED, STATE_WAITING, STATE_UNCONFIRMED, STATE_REJECTED, STATE_REMOVED)

REASON_DOWNLOAD_APPROVAL_PENDING = "download_approval_pending"
REASON_DOWNLOAD_NOT_APPROVED = "download_not_approved"
REASON_FILE_TYPE = "file_type_not_allowed"
REASON_WORKSPACE_CLOSED = "workspace_uploads_closed"
REASON_NO_WORKSPACE = "no_workspace"
REASON_NO_FILE_STORAGE = "no_file_storage"

MAX_FILES_PER_REQUEST = 100

# A file can be stored before its conversation or its run is: a first turn names its workspace only when
# it ends, and a background export marks its files ready just before it saves itself. The automatic save
# looks again after each of these waits, then leaves the file to the control.
AUTOMATIC_SAVE_WAITS = (5, 15, 45, 120, 300, 600)

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workspace-save")


class NotSettledYet(Exception):
    """The conversation or the file's own run isn't saved yet, so where or whether to save is unknown."""


def _text(value):
    return str(value or "").strip()


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _metadata(message):
    return _mapping(_mapping(message).get("metadata"))


# --- Where a conversation's files go ---------------------------------------------------------------


def _primary_context(conversation, scope=None):
    return next(
        (
            entry for entry in conversation.get("context") or []
            if isinstance(entry, Mapping) and entry.get("type") == "primary" and scope in (None, entry.get("scope"))
        ),
        {},
    )


def _conversation_group_id(conversation):
    """The group a conversation belongs to, or an empty string for a conversation that has none."""
    if _text(conversation.get("collaboration_conversation_id")):
        shared = get_collaboration_conversation_for_source(conversation) or {}
        if is_group_collaboration_conversation(shared):
            return _text(_mapping(shared.get("scope")).get("group_id"))
        return ""
    if not _is_group_conversation(conversation):
        return ""
    if is_group_collaboration_conversation(conversation):
        return _text(_mapping(conversation.get("scope")).get("group_id"))
    return _text(_primary_context(conversation, "group").get("id")) or _text(conversation.get("group_id"))


def conversation_scope(conversation):
    """The workspace a conversation belongs to: ``group:<id>``, or ``user:<id>`` of whoever owns it.

    Takes a personal conversation or a shared one's own record.
    """
    group_id = _conversation_group_id(conversation)
    return f"group:{group_id}" if group_id else (
        f"user:{_text(conversation.get('user_id')) or _text(conversation.get('created_by_user_id'))}"
    )


def _is_group_conversation(conversation):
    if _text(conversation.get("collaboration_conversation_id")):
        return is_group_collaboration_conversation(get_collaboration_conversation_for_source(conversation) or {})
    chat_type = _text(conversation.get("chat_type")).lower()
    if not chat_type:
        # Conversations older than the field are typed by their primary workspace, as both interfaces do.
        return _primary_context(conversation).get("scope") == "group"
    return chat_type.startswith("group")


def resolve_save_destination(user_id, conversation, settings=None):
    """Where this person's saves from a conversation go, or None when there is no workspace for them.

    A group conversation saves to its group. Everything else, a public workspace conversation
    included, saves to the person's own workspace.
    """
    settings = settings if settings is not None else get_settings() or {}
    if not _is_group_conversation(conversation):
        if not settings.get("enable_user_workspace", True):
            return None
        return {
            "workspace_scope": "personal", "name": "My workspace", "approval_required": False, "open": True,
        }
    group_id = _conversation_group_id(conversation)
    group = find_group_by_id(group_id) if group_id and settings.get("enable_group_workspaces", False) else None
    if not group or not get_user_role_in_group(group, user_id):
        return None
    allowed, _reason = check_group_status_allows_operation(group, "upload")
    return {
        "workspace_scope": "group", "group_id": group_id, "name": _text(group.get("name")) or "Group workspace",
        "approval_required": not group_save_is_direct(user_id, group_id), "open": bool(allowed),
    }


# --- How far a file got ----------------------------------------------------------------------------


def _receipt_document(receipt):
    container = {
        "personal": cosmos_user_documents_container, "group": cosmos_group_documents_container,
        "public": cosmos_public_documents_container,
    }.get(_mapping(receipt.get("destination")).get("workspace_scope"))
    if container is None:
        return None
    try:
        return container.read_item(item=receipt["document_id"], partition_key=receipt["document_id"])
    except CosmosResourceNotFoundError:
        return None


def _receipt_state(receipt, document):
    choice = _mapping(receipt.get("decision")).get("choice")
    stages = _mapping(receipt.get("stages"))
    if choice == "rejected":
        return STATE_REJECTED
    if choice == "cancelled":
        return None
    if document is None:
        return STATE_REMOVED if stages.get("create") == "complete" else STATE_UNCONFIRMED
    promotion = document.get("generated_artifact_promotion_status")
    if promotion == "pending_approval":
        return STATE_WAITING
    if promotion == "approval_failed":
        return STATE_UNCONFIRMED
    queue = "queue" if receipt["destination"]["workspace_scope"] == "personal" else "approval_queue"
    if stages.get(queue) != "complete" and (queue == "queue" or is_direct_group_save(receipt)):
        return STATE_UNCONFIRMED
    return STATE_SAVED


def _visible_receipts(user_id, message, destination):
    """The person's own saves, and anyone's save of this file to the conversation's group."""
    group_id = destination.get("group_id") if destination else None
    receipts = _mapping(_metadata(message).get(RECEIPTS_FIELD)).values()
    for receipt in receipts:
        if not isinstance(receipt, Mapping) or not isinstance(receipt.get("destination"), Mapping):
            continue
        own = receipt.get("actor_user_id") == user_id
        if own or group_id and receipt["destination"].get("group_id") == group_id:
            yield receipt, own


def _blocked_reason(message, destination):
    approval = get_generated_file_approval_state(message)
    if approval == APPROVAL_STATE_PENDING:
        return REASON_DOWNLOAD_APPROVAL_PENDING
    if approval and approval != "approved":
        return REASON_DOWNLOAD_NOT_APPROVED
    if destination is None:
        return REASON_NO_WORKSPACE
    if not destination["open"]:
        return REASON_WORKSPACE_CLOSED
    if not allowed_file(_text(message.get("filename"))):
        return REASON_FILE_TYPE
    return ""


def file_save_state(user_id, message, destination):
    """What the Save to workspace control shows this person for one file."""
    best = None
    for receipt, own in _visible_receipts(user_id, message, destination):
        state = _receipt_state(receipt, _receipt_document(receipt))
        if state is None or not own and state not in {STATE_SAVED, STATE_WAITING}:
            continue
        if best is None or _STATE_ORDER.index(state) < _STATE_ORDER.index(best["state"]):
            best = {"state": state, "own": own, **{
                key: value for key, value in receipt["destination"].items() if value
            }}
            if state in {STATE_SAVED, STATE_WAITING}:
                best["document_id"] = receipt["document_id"]
    if best is not None:
        return best
    reason = _blocked_reason(message, destination)
    if reason:
        return {"state": STATE_BLOCKED, "reason_code": reason}
    return {"state": STATE_NOT_SAVED}


def _read_conversation(user_id, conversation_id):
    try:
        conversation = cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError as error:
        raise PublicLookupError("Conversation not found.") from error
    build_conversation_participation_context(user_id, conversation)
    return conversation


def _read_generated_file(conversation_id, message_id):
    try:
        message = cosmos_messages_container.read_item(item=message_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        return None
    if message.get("role") != "file" or not _metadata(message).get("is_generated_chat_artifact"):
        return None
    return message


def read_workspace_saves(user_id, conversation_id, message_ids):
    """The person's choice, where this conversation saves to, and the state of each file named."""
    if (
        not isinstance(message_ids, list) or len(message_ids) > MAX_FILES_PER_REQUEST
        or not all(isinstance(message_id, str) and message_id.strip() for message_id in message_ids)
    ):
        raise PublicValueError(f"Name up to {MAX_FILES_PER_REQUEST} files.")
    conversation = _read_conversation(user_id, _text(conversation_id))
    settings = get_settings() or {}
    destination = resolve_save_destination(user_id, conversation, settings)
    files = {}
    for message_id in dict.fromkeys(message_id.strip() for message_id in message_ids):
        message = _read_generated_file(conversation["id"], message_id)
        if message is not None:
            files[message_id] = file_save_state(user_id, message, destination)
    return {
        "mode": read_artifact_save_mode(_mapping(get_user_settings(user_id)).get("settings")),
        "destination": destination,
        # Where a file the group did not approve can still go.
        "personal_available": bool(settings.get("enable_user_workspace", True)),
        "files": files,
    }


# --- Saving ----------------------------------------------------------------------------------------


def save_generated_file(
    user_id, conversation_id, message_id, destination, *, requester_display_name="", file_name="", request_id="",
):
    """Save one file for a person. Saving it again returns the save that exists."""
    message = _read_generated_file(_text(conversation_id), _text(message_id))
    if message is None:
        raise PublicLookupError("Generated file not found.")
    normalized = {"workspace_scope": destination.get("workspace_scope"), **{
        key: _text(destination[key]) for key in ("group_id", "public_workspace_id") if destination.get(key)
    }}
    return publish_generated_chat_artifact_for_user(
        user_id, conversation_id=message["conversation_id"], message_id=message["id"], destination=normalized,
        request_id=request_id or workspace_save_request_id(user_id, message, normalized),
        requester_display_name=requester_display_name, file_name=file_name, workspace_save=True,
    )


def cancel_save_request(user_id, conversation_id, message_id):
    """Withdraw the person's own request that is still waiting for approval."""
    conversation = _read_conversation(user_id, _text(conversation_id))
    message = _read_generated_file(conversation["id"], _text(message_id))
    if message is None:
        raise PublicLookupError("Generated file not found.")
    for receipt, own in _visible_receipts(user_id, message, None):
        document = _receipt_document(receipt) if own else None
        if document is None or _receipt_state(receipt, document) != STATE_WAITING:
            continue
        if not document.get(PUBLICATION_BINDING):
            document = enroll_legacy_artifact_publication(document, operation_guard=lambda: None, cleanup_only=True)
        decide_artifact_publication(user_id, document, "cancelled")
        if document.get("group_id"):
            invalidate_group_search_cache(document["group_id"])
        return file_save_state(
            user_id, _read_generated_file(conversation["id"], message["id"]),
            resolve_save_destination(user_id, conversation),
        )
    raise PublicLookupError("No request is waiting for this file.")


def _automatic_save(user_id, conversation_id, message_id):
    """Save a new file for someone who always saves. Never repeats or revives a save."""
    user = _mapping(get_user_settings(user_id))
    if read_artifact_save_mode(user.get("settings")) != ARTIFACT_SAVE_ALWAYS:
        return
    conversation = _read_conversation(user_id, conversation_id)
    chat_type = _text(conversation.get("chat_type")).lower()
    if chat_type == "workflow":
        # A workflow's own publication step decides what it publishes.
        return
    if chat_type == "new" and not _text(conversation.get("collaboration_conversation_id")):
        raise NotSettledYet()
    message = _read_generated_file(conversation_id, message_id)
    destination = resolve_save_destination(user_id, conversation)
    if message is None or destination is None:
        return
    if any(own for _receipt, own in _visible_receipts(user_id, message, destination)):
        return
    if file_save_state(user_id, message, destination)["state"] != STATE_NOT_SAVED:
        return
    try:
        result = save_generated_file(
            user_id, conversation_id, message_id, destination,
            requester_display_name=_text(user.get("display_name")),
        )
    except (PermissionError, LookupError) as error:
        # The file's own run has not finished recording it.
        raise NotSettledYet() from error
    log_event(
        "[WORKSPACE_SAVES] A generated file was saved automatically.",
        extra={
            "conversation_id": conversation_id, "message_id": message_id,
            "workspace_scope": destination["workspace_scope"], "state": result["publication"]["state"],
        },
    )


def _run_automatic_save(app, attempt, identity, save=None):
    try:
        with app.app_context():
            (save or _automatic_save)(*identity)
    except NotSettledYet as error:
        if attempt < len(AUTOMATIC_SAVE_WAITS):
            timer = threading.Timer(AUTOMATIC_SAVE_WAITS[attempt], _submit, (app, attempt + 1, identity, save))
            timer.daemon = True
            timer.start()
            return
        _log_not_saved(identity, error.__cause__ or error)
    except Exception as error:
        _log_not_saved(identity, error)


def _log_not_saved(identity, error):
    log_event(
        "[WORKSPACE_SAVES] An item was not saved automatically. Its control still offers the save.",
        extra={"conversation_id": identity[1], "message_id": identity[2], "error_type": type(error).__name__},
        level=logging.WARNING,
    )


def _submit(app, attempt, identity, save=None):
    try:
        _executor.submit(_run_automatic_save, app, attempt, identity, save)
    except RuntimeError as error:
        # The interpreter is shutting down. The file itself is stored.
        _log_not_saved(identity, error)


def generated_file_ready(user_id, conversation_id, message_id):
    """A file someone asked for can now be opened. Saves it in the background if they always save.

    Called where a file becomes available, never where it is only staged. It returns at once and never
    raises, so storing a file can't fail or wait because of it.
    """
    identity = tuple(_text(value) for value in (user_id, conversation_id, message_id))
    _submit(current_app._get_current_object(), 0, identity)


def run_when_settled(save, user_id, conversation_id, message_id):
    """Run an automatic save in the background, looking again later while it raises ``NotSettledYet``."""
    if has_app_context():
        _submit(current_app._get_current_object(), 0, (user_id, conversation_id, message_id), save)
