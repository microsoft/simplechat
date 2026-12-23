# route_backend_map_artifacts.py
"""Duplicating a map, chart, diagram or image listed in Documents.

Everything else a map's record does, such as renaming, tagging, sharing and deleting, goes through the
document routes. ``duplicate_map`` and ``duplicate_block`` check that the signed-in person can view
the item and add to the workspace the copy goes to.
"""

import re

from flask import current_app, jsonify, request

from functions_authentication import get_current_user_id, get_current_user_info, login_required, user_required
from functions_map_artifact_jobs import duplicate_map, run_map_copy_now
from functions_map_artifacts import WORKSPACE_GROUP_PREFIX, WORKSPACE_PERSONAL
from functions_saved_block_jobs import duplicate_block
from functions_saved_blocks import read_block_record
from functions_settings import enabled_required
from functions_workspace_artifacts import ArtifactOperationError
from swagger_wrapper import get_auth_security, swagger_route


ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,128}$")


def _duplicate(document_id: str, workspace: str):
    group_id = workspace[len(WORKSPACE_GROUP_PREFIX):] if workspace != WORKSPACE_PERSONAL else ""
    if not ID_PATTERN.fullmatch(document_id or "") or (workspace != WORKSPACE_PERSONAL and not ID_PATTERN.fullmatch(group_id)):
        return jsonify({"error": "A valid document and workspace are required.", "error_code": "invalid_request"}), 400
    user_id = get_current_user_id()
    display_name = str((get_current_user_info() or {}).get("displayName") or "")
    is_block = read_block_record(document_id, workspace) is not None
    try:
        record = (duplicate_block if is_block else duplicate_map)(
            user_id, document_id, workspace, display_name=display_name,
        )
    except ArtifactOperationError as refusal:
        return jsonify({"error": refusal.public_message, "error_code": refusal.code}), refusal.status_code
    copy_workspace = f"{WORKSPACE_GROUP_PREFIX}{record['group_id']}" if record.get("group_id") else WORKSPACE_PERSONAL
    if not is_block:
        current_app.extensions["executor"].submit(run_map_copy_now, record["id"], copy_workspace)
    return jsonify({
        "document_id": record["id"], "title": record["title"], "workspace": copy_workspace, "status": record["status"],
    }), 202


def register_route_backend_map_artifacts(bp):
    @bp.route("/api/documents/<document_id>/duplicate", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def duplicate_personal_document_api(document_id):
        """Copy a map, chart, diagram or image from the person's own documents, or one shared with them, into their own documents."""
        return _duplicate(document_id, WORKSPACE_PERSONAL)

    @bp.route("/api/group_documents/<document_id>/duplicate", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    def duplicate_group_document_api(document_id):
        """Copy a map, chart, diagram or image from a group's documents into the same group. group_id names the group."""
        return _duplicate(document_id, f"{WORKSPACE_GROUP_PREFIX}{str(request.args.get('group_id') or '').strip()}")
