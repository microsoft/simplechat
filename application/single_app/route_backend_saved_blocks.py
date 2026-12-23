# route_backend_saved_blocks.py
"""Saving charts, diagrams and generated images to a workspace, and opening, changing and listing the saved ones.

Changes made from a conversation go through the block revision routes in ``route_backend_chats`` and
``route_backend_collaboration``. The routes here change an item opened from Documents, or one a
conversation shows without a reply of its own to hold it.
"""

import io
import logging

from flask import jsonify, request, send_file

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, get_current_user_info, login_required, user_required
from functions_block_revision_assist import (
    BlockAssistError,
    assist_reader_message,
    normalize_instruction,
    request_block_edit,
)
from functions_collaboration_participation import (
    assert_user_can_participate_in_collaboration_conversation,
    build_conversation_participation_context,
    get_collaboration_conversation,
)
from functions_ai_connections import AIConnectionError
from functions_image_api_route import ImageGenerationError
from functions_image_generation import image_generation_error_response
from functions_model_connection_requests import read_model_selection
from functions_message_block_revisions import (
    BlockRevisionError,
    ORIGIN_AI,
    ORIGIN_CONTROL,
    ORIGIN_MANUAL,
    append_block_chat_turn,
    apply_block_revision,
    current_block_source,
    read_block_chat,
    read_block_revisions,
    set_current_revision,
)
from functions_saved_blocks import (
    IMAGE_KIND,
    SavedBlockError,
    _read_conversation,
    block_shows_item,
    cancel_block_request,
    find_block,
    list_attached_blocks,
    open_item,
    read_block_saves,
    require_editable,
    save_as_new_version,
    save_block,
)
from functions_saved_image_files import load_version_file, served_image_type
from functions_saved_images import (
    download_name,
    image_answer,
    readable_image,
    restore_saved_image,
    revise_saved_image,
)
from functions_settings import get_settings
from swagger_wrapper import get_auth_security, swagger_route


def _person():
    info = get_current_user_info() or {}
    name = str(info.get("displayName") or info.get("email") or "").strip()
    return get_current_user_id(), name


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise SavedBlockError("A JSON object is required.")
    return body


def _run(handler, *args):
    """Run one handler. What is wrong with a version is worded for the person who sent it."""
    try:
        return handler(*args)
    except BlockRevisionError as error:
        raise SavedBlockError(str(error)) from error


def _attempt(handler, *args):
    """``(result, None)``, or ``(None, answer)`` with a refusal as it is worded and anything else without detail."""
    try:
        return _run(handler, *args), None
    except SavedBlockError as refusal:
        return None, (jsonify(refusal.payload), refusal.status_code)
    except BlockAssistError as error:
        message = assist_reader_message(error.code, "simplechart")
        return None, (jsonify({"error": message, "code": error.code}), error.http_status)
    except (AIConnectionError, ImageGenerationError) as error:
        payload, status = image_generation_error_response(error)
        return None, (jsonify(payload), status)
    except Exception as error:
        log_event(
            "[SAVED_BLOCKS] A request on a saved chart, diagram or image failed.",
            extra={"error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        return None, (jsonify({"error": "That could not be completed. Try again."}), 500)


def _answer(handler, *args):
    """Run one handler and answer with its result as JSON."""
    result, refusal = _attempt(handler, *args)
    return refusal or (jsonify(result), 200)


def _conversation(user_id, conversation_id, shared):
    """A conversation the person takes part in, for an item reached through it."""
    if not conversation_id:
        return None
    try:
        if shared:
            conversation = get_collaboration_conversation(conversation_id)
            assert_user_can_participate_in_collaboration_conversation(user_id, conversation)
        else:
            conversation = _read_conversation(conversation_id)
            build_conversation_participation_context(user_id, conversation)
    except PermissionError as error:
        raise SavedBlockError("You can't open this conversation.", 403) from error
    except LookupError as error:
        raise SavedBlockError("Conversation not found.", 404) from error
    return conversation


def _block_index(values):
    """The block's position, which arrives as text when it is part of an address."""
    index = values.get("block_index")
    return int(index) if isinstance(index, str) and index.isdecimal() else index


def _open(document_id, values):
    user_id, name = _person()
    shared = values.get("shared") in (True, "true", "1")
    conversation = _conversation(user_id, str(values.get("conversation_id") or "").strip(), shared)
    if conversation is not None and values.get("message_id"):
        if not block_shows_item(_find({**values, "block_index": _block_index(values)}), document_id):
            conversation = None
    elif conversation is not None and not any(
        item["document_id"] == document_id for item in list_attached_blocks(user_id, conversation, remember=False)
    ):
        # A conversation opens only what it shows.
        conversation = None
    edit, message = open_item(
        user_id, document_id, str(values.get("workspace") or "").strip(), conversation=conversation, shared=shared,
    )
    return user_id, name, edit, message


def _image_url(edit):
    """Where the item's image is read. The caller adds its own workspace or conversation, and the version."""
    return f"/api/saved-blocks/{edit.record['id']}/image"


def _image_view(edit, answer):
    return {
        **answer, "document_id": edit.record["id"], "title": edit.record["title"], "block_kind": IMAGE_KIND,
        "block_index": 0, "source_hash": edit.source_hash,
    }


def _item_view(edit, message):
    if edit.kind == IMAGE_KIND:
        return _image_view(edit, image_answer(edit, message, _image_url(edit)))
    entry = edit.entry(message)
    return {
        "document_id": edit.record["id"], "title": edit.record["title"], "block_kind": edit.kind, "block_index": 0,
        "source_hash": edit.source_hash, "original_source": entry["revisions"][0]["source"],
        "block_revisions": read_block_revisions(edit.presented(message)),
    }


def _find(body):
    user_id, name = _person()
    return find_block(
        user_id, body.get("conversation_id"), body.get("message_id"), body,
        shared=body.get("shared") in (True, "true", "1"), display_name=name,
    )


def _save(body):
    place = _find(body)
    original_source = body.get("original_source") or ""
    if body.get("as_version_of"):
        return save_as_new_version(place, str(body["as_version_of"]), original_source=original_source)
    return save_block(place, original_source=original_source, to_personal=body.get("workspace_scope") == "personal")


def _revise_image(edit, message, body, name):
    settings = get_settings() or {}
    if not settings.get("enable_image_generation"):
        raise SavedBlockError("Image generation is not enabled", 403)
    return _image_view(edit, revise_saved_image(
        edit, message, body, settings, author_name=name, image_url=_image_url(edit),
    ))


def _add_version(document_id, body):
    user_id, name, edit, message = _open(document_id, body)
    require_editable(edit)
    if edit.kind == IMAGE_KIND:
        return _revise_image(edit, message, body, name)
    edit.check(message, body.get("expected_version"))
    origin = body.get("origin") or ORIGIN_MANUAL
    if origin not in (ORIGIN_MANUAL, ORIGIN_CONTROL):
        raise SavedBlockError("Unsupported revision origin.")
    apply_block_revision(
        message, edit.kind, 0, body.get("source"), edit.source_hash, author_id=user_id, author_name=name,
        origin=origin, note=body.get("note") or "",
    )
    return _item_view(edit, edit.save(message))


def _restore_version(document_id, body):
    _user_id, _name, edit, message = _open(document_id, body)
    require_editable(edit)
    if edit.kind == IMAGE_KIND:
        return _image_view(edit, restore_saved_image(edit, message, body, image_url=_image_url(edit)))
    edit.check(message, body.get("expected_version"))
    set_current_revision(message, edit.kind, 0, str(body.get("revision_id") or ""), edit.source_hash)
    return _item_view(edit, edit.save(message))


def _ask_for_version(document_id, body):
    user_id, name, edit, message = _open(document_id, body)
    require_editable(edit)
    if edit.kind == IMAGE_KIND:
        return _revise_image(edit, message, body, name)
    instruction = normalize_instruction(body.get("instruction"))
    edit.check(message, body.get("expected_version"))
    entry = edit.entry(message)
    result = request_block_edit(
        get_settings(), current_block_source(entry), instruction, chat_turns=read_block_chat(entry),
        originating_request="", block_kind=edit.kind, user_id=user_id, model_selection=read_model_selection(body),
    )
    apply_block_revision(
        message, edit.kind, 0, result["source"], edit.source_hash, author_id=user_id, author_name=name,
        origin=ORIGIN_AI, note=instruction,
    )
    append_block_chat_turn(message, edit.kind, 0, "user", instruction, edit.source_hash)
    append_block_chat_turn(message, edit.kind, 0, "assistant", result["source"], edit.source_hash)
    return _item_view(edit, edit.save(message))


def _read_image(document_id, values):
    """A version's title, type, bytes and caching: the current one, unless the address names another they may see."""
    user_id = get_current_user_id()
    conversation = _conversation(
        user_id, str(values.get("conversation_id") or "").strip(), values.get("shared") in ("true", "1"),
    )
    asked = str(values.get("rev") or "").strip()
    record, revision = readable_image(
        user_id, document_id, str(values.get("workspace") or "").strip(), conversation=conversation, revision_id=asked,
    )
    # A version never changes, so its own address can be kept. Whether the person may see it can change.
    kept = "private, max-age=3600" if asked == revision["id"] else "private, no-store"
    mime_type, image_bytes = load_version_file(revision)
    return record["title"], mime_type, image_bytes, kept


def _send_image(title, mime_type, image_bytes, kept, download):
    response = send_file(
        io.BytesIO(image_bytes), mimetype=served_image_type(mime_type), as_attachment=download,
        download_name=download_name(title, mime_type) if download else None,
    )
    response.headers["Cache-Control"] = kept
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def register_route_backend_saved_blocks(bp):
    @bp.route("/api/saved-blocks/state", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def read_saved_block_states_api():
        """How far each named chart, diagram or image of a conversation got into a workspace."""
        def handler():
            body = _body()
            return read_block_saves(
                _person()[0], body.get("conversation_id"), body.get("blocks"), shared=body.get("shared") is True,
            )
        return _answer(handler)

    @bp.route("/api/saved-blocks", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def save_block_api():
        """Save a chart, diagram or image, or add it to a saved one as its newest version."""
        return _answer(lambda: _save(_body()))

    @bp.route("/api/saved-blocks/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def cancel_saved_block_request_api():
        """Withdraw the caller's own request that waits for approval."""
        return _answer(lambda: cancel_block_request(_find(_body())))

    @bp.route("/api/saved-blocks/<document_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def read_saved_block_api(document_id):
        """A saved chart, diagram or image with its whole history."""
        def handler():
            _user_id, _name, edit, message = _open(document_id, request.args)
            return _item_view(edit, message)
        return _answer(handler)

    @bp.route("/api/saved-blocks/<document_id>/image", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def read_saved_image_api(document_id):
        """The file of a saved image. rev names a version, and download=1 sends it as a file to keep."""
        found, refusal = _attempt(_read_image, document_id, request.args)
        return refusal or _send_image(*found, download=request.args.get("download") == "1")

    @bp.route("/api/saved-blocks/<document_id>/revision", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def add_saved_block_version_api(document_id):
        """Add a version to a saved chart, diagram or image and make it the current one."""
        return _answer(lambda: _add_version(document_id, _body()))

    @bp.route("/api/saved-blocks/<document_id>/current", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def restore_saved_block_version_api(document_id):
        """Make an earlier version of a saved chart, diagram or image the current one."""
        return _answer(lambda: _restore_version(document_id, _body()))

    @bp.route("/api/saved-blocks/<document_id>/assist", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def assist_saved_block_api(document_id):
        """Ask the model for a new version of a saved chart, diagram or image."""
        return _answer(lambda: _ask_for_version(document_id, _body()))

    @bp.route("/api/conversations/<conversation_id>/saved-blocks", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def list_conversation_saved_blocks_api(conversation_id):
        """The charts, diagrams and images from Documents that a conversation shows."""
        def handler():
            user_id = _person()[0]
            conversation = _conversation(user_id, conversation_id, request.args.get("shared") in ("true", "1"))
            return {"items": list_attached_blocks(user_id, conversation)}
        return _answer(handler)
