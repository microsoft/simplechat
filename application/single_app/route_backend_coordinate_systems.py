# route_backend_coordinate_systems.py
"""Finding a coordinate system and setting it on an uploaded map file that declares none."""

import re

from flask import current_app, jsonify, request
from werkzeug.exceptions import HTTPException

from functions_authentication import get_current_user_id, login_required, user_required
from functions_coordinate_systems import MAX_QUERY_CHARACTERS, place_extent, search_coordinate_systems
from functions_document_coordinate_system import (
    SCOPE_GROUP, SCOPE_PERSONAL, SCOPE_PUBLIC, set_document_coordinate_system,
)
from functions_route_errors import log_route_exception
from functions_settings import enabled_required
from public_errors import PublicLookupError, PublicValueError
from swagger_wrapper import get_auth_security, swagger_route


ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
CHANGED = "The document changed. Refresh and try again."


def _body(allowed):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or set(payload) != set(allowed):
        raise PublicValueError(f"The request must hold only: {', '.join(allowed)}.")
    return payload


def _set(scope, scope_id, document_id):
    if not ID_PATTERN.fullmatch(document_id) or (scope_id and not ID_PATTERN.fullmatch(scope_id)):
        return jsonify({"error": "A valid document and workspace are required."}), 400
    try:
        receipt = set_document_coordinate_system(
            get_current_user_id(), scope, scope_id, document_id, _body(("code",))["code"],
            current_app.extensions["executor"],
        )
    except PublicValueError as error:
        return jsonify({"error": error.public_message}), 400
    except PublicLookupError as error:
        return jsonify({"error": error.public_message}), 404
    except HTTPException as error:
        # The group and public access rules write these descriptions for the person.
        return jsonify({"error": error.description}), error.code
    except Exception as error:
        if getattr(error, "status_code", None) in {409, 412}:
            return jsonify({"error": CHANGED}), 409
        log_route_exception("set_document_coordinate_system", error, extra={"document_id": document_id})
        return jsonify({"error": "The coordinate system could not be set. Try again."}), 500
    return jsonify(receipt), 202


def register_route_backend_coordinate_systems(bp):
    @bp.route("/api/coordinate-systems", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def search_coordinate_systems_api():
        """Search the EPSG catalogue by code, name or area. Without q, common systems."""
        query = request.args.get("q", "")
        if len(query) > MAX_QUERY_CHARACTERS:
            return jsonify({"error": f"Search with at most {MAX_QUERY_CHARACTERS} characters."}), 400
        return jsonify({"coordinate_systems": search_coordinate_systems(query)}), 200

    @bp.route("/api/coordinate-systems/placement", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def place_coordinate_system_api():
        """Where a file's raw coordinate range lands in a system."""
        try:
            payload = _body(("code", "extent"))
            return jsonify(place_extent(payload["code"], payload["extent"])), 200
        except PublicValueError as error:
            return jsonify({"error": error.public_message}), 400

    @bp.route("/api/documents/<document_id>/coordinate-system", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def set_personal_document_coordinate_system_api(document_id):
        """Set the coordinate system of the person's own map file and process it again."""
        return _set(SCOPE_PERSONAL, "", document_id)

    @bp.route("/api/groups/<group_id>/documents/<document_id>/coordinate-system", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    def set_group_document_coordinate_system_api(group_id, document_id):
        """Set the coordinate system of a group's map file and process it again."""
        return _set(SCOPE_GROUP, group_id, document_id)

    @bp.route("/api/public-workspaces/<workspace_id>/documents/<document_id>/coordinate-system", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def set_public_document_coordinate_system_api(workspace_id, document_id):
        """Set the coordinate system of a public workspace's map file and process it again."""
        return _set(SCOPE_PUBLIC, workspace_id, document_id)
