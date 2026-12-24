# route_backend_upload_sessions.py
"""Routes for uploading a large GeoTIFF in blocks. The rules are in functions_upload_sessions.

A block is a raw request body. Its length is checked against the session before a byte is read, and at
most one block is held in memory. Its digest is in the address and not in a header of its own, because an
interface hosted on another origin may send no header but Content-Type and Accept. Nothing here returns a
storage address.
"""

from functools import wraps

from flask import jsonify, request

from content_screening.contracts import ScreeningError
from functions_authentication import file_upload_required, get_current_user_id, login_required, user_required
from functions_document_readiness import documents_ready_required
from functions_group_document_access import GroupDocumentReadError
from functions_public_document_access import PublicDocumentReadError
from functions_route_errors import log_route_exception
from functions_upload_sessions import (
    UploadSessionError,
    cancel_session,
    complete_session,
    expected_block_length,
    list_sessions,
    session_status,
    start_session,
    store_block,
)
from swagger_wrapper import get_auth_security, swagger_route

# A file of the largest size in the smallest blocks is 51,200 digests.
MAX_COMPLETE_BYTES = 4 * 1024 * 1024
MAX_START_BYTES = 16 * 1024


def _refusal(message, code, status, **details):
    return jsonify({"error": message, "error_code": code, **details}), status


def _answers_refusals(view):
    """Turn a refusal into its JSON answer, and anything else into a plain one with the cause logged."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except UploadSessionError as error:
            return _refusal(error.message, error.code, error.status, **getattr(error, "details", {}))
        except (GroupDocumentReadError, PublicDocumentReadError) as error:
            return _refusal(error.description, "workspace_unavailable", error.code)
        except ScreeningError as error:
            return _refusal(error.public_message, error.code, error.status_code)
        except (LookupError, PermissionError):
            return _refusal("You can't upload to this workspace.", "workspace_unavailable", 403)
        except Exception as error:
            log_route_exception(view.__name__, error)
            return _refusal("The upload could not be continued. Try again.", "server_error", 500)
    return wrapper


def _json_body(limit):
    if request.content_length is None or request.content_length > limit:
        raise UploadSessionError("The request is not valid.", "invalid_request", 400)
    return request.get_json(silent=True)


@file_upload_required
def _personal_uploads_allowed():
    """Answers the refusal the ordinary personal upload gives, or None."""
    return None


def register_route_backend_upload_sessions(bp):
    @bp.route("/api/uploads/sessions", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @documents_ready_required
    @_answers_refusals
    def api_start_upload_session():
        payload = _json_body(MAX_START_BYTES)
        if isinstance(payload, dict) and payload.get("workspace_type") == "personal":
            refused = _personal_uploads_allowed()
            if refused is not None:
                return refused
        session, is_new = start_session(get_current_user_id(), payload)
        return jsonify({"session": session}), 201 if is_new else 200

    @bp.route("/api/uploads/sessions", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_answers_refusals
    def api_list_upload_sessions():
        return jsonify({"sessions": list_sessions(get_current_user_id())})

    @bp.route("/api/uploads/sessions/<session_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_answers_refusals
    def api_get_upload_session(session_id):
        return jsonify({"session": session_status(get_current_user_id(), session_id)})

    @bp.route("/api/uploads/sessions/<session_id>/blocks/<int:index>", methods=["PUT"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_answers_refusals
    def api_put_upload_block(session_id, index):
        session, length = expected_block_length(get_current_user_id(), session_id, index)
        if request.content_length != length:
            raise UploadSessionError("The block is not the expected length. Send it again.", "block_length", 400)
        content = request.get_data(cache=False)
        return jsonify({"block": store_block(session, index, content, request.args.get("sha256"))})

    @bp.route("/api/uploads/sessions/<session_id>/complete", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @documents_ready_required
    @_answers_refusals
    def api_complete_upload_session(session_id):
        payload = _json_body(MAX_COMPLETE_BYTES)
        digests = payload.get("blocks") if isinstance(payload, dict) else None
        return jsonify({"session": complete_session(get_current_user_id(), session_id, digests)})

    @bp.route("/api/uploads/sessions/<session_id>", methods=["DELETE"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_answers_refusals
    def api_cancel_upload_session(session_id):
        return jsonify({"session": cancel_session(get_current_user_id(), session_id)})
