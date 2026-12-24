# route_backend_inline_maps.py
"""Routes for a map inside an answer: its versions, Ask AI, and going back to a version.

The person's own conversation is theirs to edit. In a shared conversation every participant can edit a map, as they can
a diagram or a chart, and the others see it change. Nothing here adds a message, and the answer's own record of the map
is never rewritten (``functions_inline_map_history``).
"""

import logging
import re
from datetime import datetime, timezone
from types import SimpleNamespace

from azure.cosmos.exceptions import CosmosResourceNotFoundError
from flask import jsonify, request

from collaboration_models import is_shared_conversation_backing
from config import cosmos_collaboration_messages_container, cosmos_conversations_container, cosmos_messages_container
from functions_appinsights import log_event
from functions_assist_submissions import SubmissionIdError, normalize_submission_id
from functions_authentication import get_current_user_id, get_current_user_info, login_required, user_required
from functions_azure_maps_services import LocationLookupError
from functions_block_revision_assist import BlockAssistError
from functions_collaboration import (
    assert_user_can_participate_in_collaboration_conversation,
    get_collaboration_conversation,
    publish_collaboration_event,
)
from functions_inline_map_history import InlineMapClient, InlineMapHistory
from functions_map_assist import ask_ai_enabled, run_map_request
from functions_model_connection_requests import MODEL_UNAVAILABLE_MESSAGE, read_model_selection
from functions_settings import get_settings
from functions_shared_maps import MapServerClient, SharedMapError, get_shared_map_server_config
from swagger_wrapper import get_auth_security, swagger_route


CONVERSATION_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:@-]{1,128}$")
MAP_REVISED_EVENT = "collaboration.message.map_revised"
GUIDANCE = (
    "This map is part of one answer in a chat. It has no phases, an imagery layer on it can't be read or changed here, and its basemap is a road map or "
    "satellite imagery. A change is kept as a new version of this answer's map. History in this editor goes back to an earlier one."
)
ASSIST_FAILURES = {
    "invalid_request": "Say what you want to know or change.",
    "model_unavailable": MODEL_UNAVAILABLE_MESSAGE,
    "reply_truncated": "The answer was too long to finish. Try asking for less at once.",
}


def _not_found():
    return SharedMapError(404, "not_found", "Map not found.")


def _read_conversation(conversation_id):
    try:
        return cosmos_conversations_container.read_item(item=conversation_id, partition_key=conversation_id)
    except CosmosResourceNotFoundError:
        return None


def _places(user_id, conversation_id):
    """Where this conversation's tool results may be stored, once the person may edit it, and whether it is shared.

    The same answer for a missing conversation and somebody else's, so neither is confirmed.
    """
    if not user_id:
        raise SharedMapError(401, "not_signed_in", "Sign in to edit maps.")
    if not CONVERSATION_ID_PATTERN.fullmatch(conversation_id or ""):
        raise _not_found()
    conversation = _read_conversation(conversation_id)
    if conversation is not None and not is_shared_conversation_backing(conversation):
        if conversation.get("user_id") != user_id:
            raise _not_found()
        return [(cosmos_messages_container, conversation_id)], False
    try:
        shared = get_collaboration_conversation(conversation_id)
        assert_user_can_participate_in_collaboration_conversation(user_id, shared)
    except (CosmosResourceNotFoundError, PermissionError) as exc:
        raise _not_found() from exc
    source_id = str(shared.get("source_conversation_id") or "").strip()
    places = [(cosmos_messages_container, source_id)] if source_id else []
    places.append((cosmos_collaboration_messages_container, conversation_id))
    if conversation is not None:
        places.append((cosmos_messages_container, conversation_id))
    return places, True


def _open_map(conversation_id, artifact_id):
    """The map's versions, and whether other people share its conversation."""
    places, shared = _places(get_current_user_id(), conversation_id)
    for container, partition in places:
        history = InlineMapHistory(container, partition, artifact_id)
        if history.load():
            return history, shared
    raise _not_found()


def _tell_others(shared, conversation_id, artifact_id):
    if shared:
        publish_collaboration_event(conversation_id, {
            "conversation_id": conversation_id,
            "event_type": MAP_REVISED_EVENT,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
            "payload": {"artifact_id": artifact_id, "updated_by_user_id": get_current_user_id()},
        })


def _error(exc):
    return jsonify({"error": exc.message, "error_code": exc.code}), exc.status


def register_route_backend_inline_maps(bp):
    @bp.route("/api/conversation/<conversation_id>/map/<artifact_id>/history", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def inline_map_history_api(conversation_id, artifact_id):
        """The versions of a map in an answer, oldest first, and what this person may do with it."""
        try:
            history, _shared = _open_map(conversation_id, artifact_id)
            return jsonify({**history.public(), "can_ask": ask_ai_enabled(get_settings())}), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/conversation/<conversation_id>/map/<artifact_id>/restore", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def inline_map_restore_api(conversation_id, artifact_id):
        """Keep one of the map's versions. ``revision_id`` is empty for the map the answer was made with."""
        try:
            body = request.get_json(silent=True)
            version_id = body.get("revision_id") if isinstance(body, dict) else None
            if not isinstance(version_id, str):
                raise SharedMapError(400, "invalid_request", "revision_id is required.")
            history, shared = _open_map(conversation_id, artifact_id)
            history.restore(version_id)
            _tell_others(shared, conversation_id, artifact_id)
            return jsonify(history.public()), 200
        except SharedMapError as exc:
            return _error(exc)

    @bp.route("/api/conversation/<conversation_id>/map/<artifact_id>/assist", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def inline_map_assist_api(conversation_id, artifact_id):
        """Answer a question about the map or keep a new version with the change the person described."""
        try:
            settings = get_settings()
            if not ask_ai_enabled(settings):
                raise SharedMapError(404, "ask_ai_turned_off", "Ask AI on maps is turned off.")
            history, shared = _open_map(conversation_id, artifact_id)
            body = request.get_json(silent=True)
            submission_id = normalize_submission_id(body.get("submission_id") if isinstance(body, dict) else None) or ""
            person = SimpleNamespace(user_id=get_current_user_id(), conversation_id=conversation_id)
            name = str((get_current_user_info() or {}).get("displayName") or "")
            config = get_shared_map_server_config(settings)
            answer = run_map_request(
                InlineMapClient(history, name), SimpleNamespace(actor=person, can_write=True), artifact_id, body, settings,
                map_kind="inline", request_id=submission_id, model_selection=read_model_selection(body), guidance=GUIDANCE,
                # An answer's map keeps no sign-in to look places up with, so the shared map server does it.
                lookup_client=MapServerClient(config) if config else None,
                on_changed=lambda _version: _tell_others(shared, conversation_id, artifact_id),
            )
            return jsonify(answer), 200
        except SubmissionIdError:
            return jsonify({"error": "submission_id is not valid.", "error_code": "invalid_request"}), 400
        except BlockAssistError as exc:
            log_event("[MAP_ASK_AI] The model request failed.", extra=exc.log_fields(), level=logging.WARNING)
            message = ASSIST_FAILURES.get(exc.code, "The map assistant couldn't answer. Try again.")
            return jsonify({"error": message, "error_code": exc.code}), exc.http_status
        except LocationLookupError as exc:
            return jsonify({"error": exc.message, "error_code": exc.code}), 502
        except SharedMapError as exc:
            return _error(exc)
