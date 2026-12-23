# route_backend_public_workspaces.py

from urllib.parse import quote

import logging
from io import BytesIO
from azure.cosmos import exceptions
from functions_settings import enabled_required
from config import *
import requests
from datetime import datetime
from flask import jsonify, request, send_file
from functions_appinsights import log_event
from functions_authentication import *
from functions_chat_bootstrap_cache import bump_chat_bootstrap_global_cache_version
from functions_prompts import count_public_prompts_for_workspace
from functions_public_workspaces import *
from functions_settings import (
    get_settings,
    is_public_workspace_file_download_admin_enabled,
    is_public_workspace_file_download_enabled,
)
from functions_notifications import create_notification
from swagger_wrapper import swagger_route, get_auth_security
from functions_debug import debug_print, is_debug_enabled
from functions_stats_windows import (
    build_stats_date_series,
    resolve_bounded_stats_time_window,
    stats_window_response_payload,
    timestamp_to_stats_date_key,
)
from functions_workspace_branding import (
    DEFAULT_WORKSPACE_HERO_COLOR,
    decode_workspace_logo_base64,
    get_workspace_logo_metadata,
    is_allowed_workspace_logo_file,
    normalize_workspace_hero_color,
    prepare_workspace_logo_image_for_storage,
)
from functions_route_errors import log_route_exception


# Names other modules take from this one, through `from route_backend_public_workspaces import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_public_workspaces",
]


def is_user_in_admins(user_id, admins_list):
    """
    Check if user is in admins list (supports both old format ["id1", "id2"] and new format [{userId, email, displayName}])
    """
    if not admins_list:
        return False
    for admin in admins_list:
        if isinstance(admin, str):
            if admin == user_id:
                return True
        elif isinstance(admin, dict):
            if admin.get("userId") == user_id:
                return True
    return False

def remove_user_from_admins(user_id, admins_list):
    """
    Remove user from admins list (supports both old and new format)
    Returns updated admins list
    """
    if not admins_list:
        return []
    return [admin for admin in admins_list if 
            (isinstance(admin, str) and admin != user_id) or
            (isinstance(admin, dict) and admin.get("userId") != user_id)]

def _member_user_id(entry):
    """
    Return the user id for an admin or document-manager entry stored either as a
    dict ({userId, email, displayName}) or as a legacy bare-string id. A bare
    string is its own id, so a legacy documentManagers entry no longer crashes a
    route that reads ``entry["userId"]``.
    """
    if isinstance(entry, dict):
        return entry.get("userId")
    return entry

def _is_bare_string_member(ws, target_id):
    """
    True only when ``target_id`` is stored as a legacy bare-string entry in the
    workspace's ``admins`` or ``documentManagers``. This is the one case where a
    Microsoft Graph lookup is the correct fallback for a member's name and email
    (R5.7): a dict entry already carries them, and a non-member must never trigger
    a Graph call from an unauthorized or invalid request.
    """
    if not isinstance(ws, dict):
        return False
    for key in ("admins", "documentManagers"):
        for entry in ws.get(key, []) or []:
            if not isinstance(entry, dict) and entry == target_id:
                return True
    return False

def get_user_details_from_graph(user_id):
    """
    Get user details (displayName, email) from Microsoft Graph API by user ID.
    Returns a dict with displayName and email, or empty strings if not found.
    """
    try:
        normalized_user_id = str(user_id or "").strip()
        if not normalized_user_id:
            raise ValueError("Microsoft Graph user identifier is required")
        user_endpoint = get_graph_endpoint(f"/users/{quote(normalized_user_id, safe='')}")

        token = get_valid_access_token()
        if not token:
            log_event("[USERS] Graph member info lookup has no access token", level=logging.WARNING)
            return {"displayName": "", "email": ""}

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        params = {
            "$select": "id,displayName,mail,userPrincipalName"
        }

        response = requests.get(user_endpoint, headers=headers, params=params, allow_redirects=False)
        if 300 <= response.status_code < 400:
            raise requests.exceptions.HTTPError("Microsoft Graph metadata redirects are not allowed", response=response)
        response.raise_for_status()

        user_data = response.json()
        email = user_data.get("mail") or user_data.get("userPrincipalName") or ""
        
        return {
            "displayName": user_data.get("displayName", ""),
            "email": email
        }

    except Exception as error:
        log_event(
            "[USERS] Graph member info lookup failed",
            extra={
                "error_type": type(error).__name__,
                "status_code": getattr(getattr(error, "response", None), "status_code", None),
            },
            level=logging.WARNING,
        )
        return {"displayName": "", "email": ""}


class _PublicClassicResponse(Exception):
    """A classic public-workspace route's own response, raised from inside a guarded change."""

    def __init__(self, payload, status):
        super().__init__(status)
        self.payload = payload
        self.status = status


def _guarded_public_write(ws_id, apply_changes, *, cache_reason,
                          not_found_error="Not found",
                          storage_error=None, storage_log_message=None):
    """Run a classic public route's change through ``update_public_workspace_document_with_etag_guard``.

    ``apply_changes`` re-checks the route's rules on each fresh copy and raises
    ``_PublicClassicResponse`` with the route's own refusal. Returns ``(committed, None)``
    after a commit, or ``(None, response)`` with that refusal, the classic 404 for a
    workspace missing or deleted mid-write, or a 409 for a workspace that keeps changing.

    When ``storage_error`` is given, a Cosmos write failure is logged with only its
    error type and status code -- never ``str(ex)`` -- under ``storage_log_message`` and
    answered with the reviewed ``storage_error`` text at 400, mirroring the group
    settings routes. Without it the Cosmos error propagates unchanged.
    """
    try:
        committed = update_public_workspace_document_with_etag_guard(ws_id, apply_changes, cache_reason=cache_reason)
    except _PublicClassicResponse as refusal:
        return None, (jsonify(refusal.payload), refusal.status)
    except PublicWorkspaceDocumentWriteConflict:
        return None, (jsonify({
            "error": PUBLIC_WORKSPACE_WRITE_CONFLICT_MESSAGE,
            "error_code": PUBLIC_WORKSPACE_WRITE_CONFLICT_CODE,
        }), 409)
    except exceptions.CosmosHttpResponseError as ex:
        if storage_error is None:
            raise
        log_event(
            storage_log_message,
            extra={"workspace_id": ws_id, "error_type": type(ex).__name__,
                   "status_code": getattr(ex, "status_code", None)},
            level=logging.ERROR,
        )
        return None, (jsonify({"error": storage_error}), 400)
    if committed is None:
        return None, (jsonify({"error": not_found_error}), 404)
    return committed, None


def register_route_backend_public_workspaces(bp):
    """
    Register all public-workspace–related API endpoints under '/api/public_workspaces/...'
    """

    @bp.route("/api/public_workspaces/discover", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def discover_public_workspaces():
        """
        GET /api/public_workspaces/discover?search=<term>
        Returns a list of all public workspaces, filtered by search term.
        """
        search_query = request.args.get("search", "").lower().strip()
        all_items = list(cosmos_public_workspaces_container.query_items(
            query="SELECT * FROM c",
            enable_cross_partition_query=True
        ))

        results = []
        for ws in all_items:
            name = ws.get("name", "").lower()
            desc = ws.get("description", "").lower()
            if search_query and search_query not in name and search_query not in desc:
                continue
            results.append({
                "id": ws["id"],
                "name": ws.get("name", ""),
                "description": ws.get("description", "")
            })

        return jsonify(results), 200

    @bp.route("/api/public_workspaces", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_list_public_workspaces():
        """
        GET /api/public_workspaces
        Paginated list of public workspaces visible to authenticated users.
        Query params:
          - page (int), page_size (int), search (str)
        """
        info = get_current_user_info()
        user_id = info["userId"]

        # pagination
        # safe parsing of page / page_size
        try:
            page = int(request.args.get("page", 1))
            if page < 1:
                page = 1
        except (ValueError, TypeError):
            page = 1

        try:
            page_size = int(request.args.get("page_size", 10))
            if page_size < 1:
                page_size = 10
        except (ValueError, TypeError):
            page_size = 10
            
        offset = (page - 1) * page_size

        search_term = request.args.get("search", "").strip()

        # Fetch public workspaces. Public workspace discovery is open to all authenticated users.
        if search_term:
            all_ws = search_all_public_workspaces(search_term)
        else:
            all_ws = get_all_public_workspaces()

        total_count = len(all_ws)
        slice_ws = all_ws[offset: offset + page_size]

        try:
            active_id, _, _ = require_active_public_workspace(
                user_id,
                allowed_roles=("Owner", "Admin", "DocumentManager", "User"),
            )
        except (ValueError, LookupError, PermissionError):
            active_id = ""

        mapped = []
        app_settings = get_settings()
        for ws in slice_ws:
            role = get_user_role_in_public_workspace(ws, user_id)
            owner = ws.get("owner", {}) or {}
            logo_metadata = get_workspace_logo_metadata(ws)

            mapped.append({
                "id": ws["id"],
                "name": ws.get("name", ""),
                "description": ws.get("description", ""),
                "owner": {
                    "displayName": owner.get("displayName", ""),
                    "email": owner.get("email", ""),
                },
                "heroColor": normalize_workspace_hero_color(
                    ws.get("heroColor"),
                    DEFAULT_WORKSPACE_HERO_COLOR,
                ),
                **logo_metadata,
                "userRole": role,
                "status": ws.get("status", "active"),
                "disable_file_downloads": bool(ws.get("disable_file_downloads", False)),
                "file_downloads_admin_enabled": is_public_workspace_file_download_admin_enabled(app_settings, ws),
                "file_downloads_enabled": is_public_workspace_file_download_enabled(app_settings, ws),
                "isActive": (ws["id"] == active_id)
            })

        return jsonify({
            "workspaces": mapped,
            "page": page,
            "page_size": page_size,
            "total_count": total_count
        }), 200

    @bp.route("/api/public_workspaces", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @create_public_workspace_role_required
    @enabled_required("enable_public_workspaces")
    def api_create_public_workspace():
        """
        POST /api/public_workspaces
        Body JSON: { "name": "", "description": "" }
        """
        data = request.get_json() or {}
        name = data.get("name", "Untitled Workspace")
        description = data.get("description", "")

        try:
            ws = create_public_workspace(name, description)
            return jsonify({"id": ws["id"], "name": ws["name"]}), 201
        except Exception as ex:
            log_route_exception('api_create_public_workspace', ex)
            return jsonify({"error": 'An unexpected error occurred. Try again, or contact an administrator if it continues.'}), 400

    @bp.route("/api/public_workspaces/<ws_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_get_public_workspace(ws_id):
        """
        GET /api/public_workspaces/<ws_id>
        Returns a role-aware workspace payload.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404

        role = get_user_role_in_public_workspace(ws, user_id)
        if role:
            app_settings = get_settings()
            payload = build_public_workspace_member_payload(ws, user_id)
            payload["file_downloads_admin_enabled"] = is_public_workspace_file_download_admin_enabled(
                app_settings,
                ws,
            )
            payload["file_downloads_enabled"] = is_public_workspace_file_download_enabled(app_settings, ws)
            return jsonify(payload), 200

        return jsonify(build_public_workspace_public_summary(ws)), 200

    @bp.route("/api/public_workspaces/<ws_id>/download-settings", methods=["PATCH"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_update_public_workspace_download_settings(ws_id):
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404

        role = get_user_role_in_public_workspace(ws, user_id)
        if role not in ["Owner", "Admin"]:
            return jsonify({"error": "Only workspace owners and admins can update download settings"}), 403

        if not is_public_workspace_file_download_admin_enabled(get_settings(), ws):
            return jsonify({
                "error": "File downloads have not been enabled for this public workspace by an administrator"
            }), 403

        # R5.1: the classic page always sends the checkbox's boolean. Anything else,
        # or a body that isn't a JSON object, changes nothing rather than turning
        # downloads on through ``bool(...)`` coercion.
        data = request.get_json(silent=True)
        disable_file_downloads = data.get("disable_file_downloads") if isinstance(data, dict) else None
        if not isinstance(disable_file_downloads, bool):
            return jsonify({"error": "Set disable_file_downloads to true or false."}), 400

        def apply(fresh):
            # The caller's role is checked again on the copy being written.
            if get_user_role_in_public_workspace(fresh, user_id) not in ["Owner", "Admin"]:
                raise _PublicClassicResponse(
                    {"error": "Only workspace owners and admins can update download settings"}, 403)
            fresh["disable_file_downloads"] = disable_file_downloads
            fresh["modifiedDate"] = datetime.utcnow().isoformat()
            return fresh

        committed, refusal = _guarded_public_write(
            ws_id, apply, cache_reason="public_workspace_updated",
            not_found_error="Workspace not found",
            storage_error="The download settings could not be saved. Try again.",
            storage_log_message="[PUBLIC_SETTINGS] Classic download settings save failed.",
        )
        if refusal:
            return refusal

        return jsonify({
            "success": True,
            "message": "Download settings updated",
            "disable_file_downloads": committed["disable_file_downloads"],
        }), 200

    @bp.route("/api/public_workspaces/<ws_id>", methods=["PATCH", "PUT"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_update_public_workspace(ws_id):
        """
        PATCH /api/public_workspaces/<ws_id>
        Body JSON: { "name": "", "description": "", "heroColor": "" }
        """
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404
        if ws["owner"]["userId"] != user_id:
            return jsonify({"error": "Only owner can update"}), 403

        data = request.get_json() or {}

        def apply(fresh):
            # The owner is checked again on the copy being written, and the fields the
            # request leaves out are kept from that copy.
            if fresh["owner"]["userId"] != user_id:
                raise _PublicClassicResponse({"error": "Only owner can update"}, 403)
            fresh["name"] = data.get("name", fresh.get("name"))
            fresh["description"] = data.get("description", fresh.get("description"))
            fresh["heroColor"] = normalize_workspace_hero_color(
                data.get("heroColor"),
                fresh.get("heroColor", DEFAULT_WORKSPACE_HERO_COLOR),
            )
            fresh["modifiedDate"] = datetime.utcnow().isoformat()
            return fresh

        _committed, refusal = _guarded_public_write(
            ws_id, apply, cache_reason="public_workspace_updated",
            not_found_error="Workspace not found",
            storage_error="The workspace could not be saved. Try again.",
            storage_log_message="[PUBLIC_SETTINGS] Classic public workspace update failed.",
        )
        if refusal:
            return refusal
        return jsonify({"message": "Updated"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/logo", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_get_public_workspace_logo(ws_id):
        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404

        logo_base64 = str(ws.get("logoBase64") or "").strip()
        if not logo_base64:
            return jsonify({"error": "Workspace logo not found"}), 404

        try:
            logo_bytes = decode_workspace_logo_base64(logo_base64)
        except (ValueError, TypeError):
            return jsonify({"error": "Stored workspace logo is invalid"}), 500

        return send_file(
            BytesIO(logo_bytes),
            mimetype="image/png",
            max_age=3600,
            download_name="workspace-logo.png",
        )

    @bp.route("/api/public_workspaces/<ws_id>/logo", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_upload_public_workspace_logo(ws_id):
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404
        if ws["owner"]["userId"] != user_id:
            return jsonify({"error": "Only owner can update the workspace logo"}), 403

        logo_file = request.files.get("logo_file")
        if not logo_file or not logo_file.filename:
            return jsonify({"error": "No logo file provided"}), 400

        if not is_allowed_workspace_logo_file(logo_file.filename):
            return jsonify({"error": "Unsupported image type. Allowed: png, jpg, jpeg"}), 400

        try:
            processed_logo = prepare_workspace_logo_image_for_storage(
                logo_file.read(),
                logo_file.filename,
            )
        except Exception:  # noqa: BLE001 - any decoding failure of an untrusted image is the same 400
            return jsonify({"error": "The logo image could not be read. Upload a PNG or JPEG image."}), 400

        stored_logo = processed_logo["base64_str"]

        def apply(fresh):
            # The owner is checked again on the copy being written, and the version
            # follows that copy's, so a cached image is never reused.
            if fresh["owner"]["userId"] != user_id:
                raise _PublicClassicResponse({"error": "Only owner can update the workspace logo"}, 403)
            fresh["logoBase64"] = stored_logo
            fresh["logoVersion"] = get_workspace_logo_metadata(fresh)["logoVersion"] + 1
            fresh["modifiedDate"] = datetime.utcnow().isoformat()
            return fresh

        committed, refusal = _guarded_public_write(
            ws_id, apply, cache_reason=None,
            not_found_error="Workspace not found",
            storage_error="The logo could not be saved. Try again.",
            storage_log_message="[PUBLIC_SETTINGS] Classic public workspace logo save failed.",
        )
        if refusal:
            return refusal

        return jsonify({
            "message": "Workspace logo updated",
            "logoVersion": committed["logoVersion"],
        }), 200

    @bp.route("/api/public_workspaces/<ws_id>", methods=["DELETE"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_delete_public_workspace(ws_id):
        """
        DELETE /api/public_workspaces/<ws_id>
        Only owner may delete.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Workspace not found"}), 404
        if ws["owner"]["userId"] != user_id:
            return jsonify({"error": "Only owner can delete"}), 403

        delete_public_workspace(ws_id)
        return jsonify({"message": "Deleted"}), 200

    @bp.route("/api/public_workspaces/setActive", methods=["PATCH"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_set_active_public_workspace():
        """
        PATCH /api/public_workspaces/setActive
        Body JSON: { "workspaceId": "<id>" }
        """
        data = request.get_json() or {}
        ws_id = data.get("workspaceId")
        if not ws_id:
            return jsonify({"error": "Missing workspaceId"}), 400

        info = get_current_user_info()
        user_id = info["userId"]

        try:
            update_active_public_workspace_for_user(user_id, ws_id)
        except LookupError:
            return jsonify({"error": "Workspace not found"}), 404

        return jsonify({"message": f"Active set to {ws_id}"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/requests", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_view_public_requests(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/requests
        Owner/Admin see pending document-manager requests.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404

        # R5.5: recognise a promoted Admin stored as a dict via the one role helper.
        if get_user_role_in_public_workspace(ws, user_id) not in ["Owner", "Admin"]:
            return jsonify({"error": "Forbidden"}), 403

        return jsonify(ws.get("pendingDocumentManagers", [])), 200

    @bp.route("/api/public_workspaces/<ws_id>/requests", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_request_public_workspace(ws_id):
        """
        POST /api/public_workspaces/<ws_id>/requests
        User requests document-manager role.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        def apply(ws):
            # already manager?
            if any(_member_user_id(dm) == user_id for dm in ws.get("documentManagers", [])):
                raise _PublicClassicResponse({"error": "Already a document manager"}, 400)
            # already requested?
            if any(_member_user_id(p) == user_id for p in ws.get("pendingDocumentManagers", [])):
                raise _PublicClassicResponse({"error": "Already requested"}, 400)
            ws.setdefault("pendingDocumentManagers", []).append({
                "userId": user_id,
                "email": info["email"],
                "displayName": info["displayName"]
            })
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            return ws

        _committed, refusal = _guarded_public_write(ws_id, apply, cache_reason=None)
        if refusal:
            return refusal
        return jsonify({"message": "Requested"}), 201

    @bp.route("/api/public_workspaces/<ws_id>/requests/<req_id>", methods=["PATCH"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_handle_public_request(ws_id, req_id):
        """
        PATCH /api/public_workspaces/<ws_id>/requests/<req_id>
        Body JSON: { "action": "approve" | "reject" }
        """
        info = get_current_user_info()
        user_id = info["userId"]
        data = request.get_json() or {}
        action = data.get("action")
        outcome = {}

        def apply(ws):
            # R5.5: decide the caller's role on the fresh copy through the one role
            # helper, so a promoted Admin stored as a dict is recognised.
            if get_user_role_in_public_workspace(ws, user_id) not in ["Owner", "Admin"]:
                raise _PublicClassicResponse({"error": "Forbidden"}, 403)

            pend = ws.get("pendingDocumentManagers", [])
            idx = next((i for i, p in enumerate(pend) if _member_user_id(p) == req_id), None)
            if idx is None:
                raise _PublicClassicResponse({"error": "Request not found"}, 404)

            if action == "approve":
                dm = pend.pop(idx)
                existing_manager_ids = {
                    m.get("userId") if isinstance(m, dict) else m
                    for m in ws.get("documentManagers", [])
                }
                if _member_user_id(dm) not in existing_manager_ids:
                    ws.setdefault("documentManagers", []).append(dm)
                outcome["message"] = "Approved"
            elif action == "reject":
                pend.pop(idx)
                outcome["message"] = "Rejected"
            else:
                raise _PublicClassicResponse({"error": "Invalid action"}, 400)

            ws["pendingDocumentManagers"] = pend
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            outcome["action"] = action
            return ws

        # Only an approval bumps the cache, and the action is read inside the change
        # after the role check, so the bump follows the commit.
        _committed, refusal = _guarded_public_write(ws_id, apply, cache_reason=None)
        if refusal:
            return refusal
        if outcome["action"] == "approve":
            bump_chat_bootstrap_global_cache_version(reason="public_workspace_member_request_approved")
        return jsonify({"message": outcome["message"]}), 200

    @bp.route("/api/public_workspaces/<ws_id>/members", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_list_public_members(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/members?search=&role=
        List members and their roles.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404

        # must be member
        is_member = (
            ws["owner"]["userId"] == user_id or
            is_user_in_admins(user_id, ws.get("admins", [])) or
            any(_member_user_id(dm) == user_id for dm in ws.get("documentManagers", []))
        )
        if not is_member:
            return jsonify({"error": "Forbidden"}), 403

        search = request.args.get("search", "").strip().lower()
        role_filter = request.args.get("role", "").strip()

        results = []
        # owner
        results.append({
            "userId": ws["owner"]["userId"],
            "displayName": ws["owner"].get("displayName", ""),
            "email": ws["owner"].get("email", ""),
            "role": "Owner"
        })
        # admins (support both old format ["id"] and new format [{userId, email, displayName}])
        for admin in ws.get("admins", []):
            if isinstance(admin, str):
                # Old format - fetch from Graph
                admin_details = get_user_details_from_graph(admin)
                results.append({
                    "userId": admin, 
                    "displayName": admin_details["displayName"], 
                    "email": admin_details["email"], 
                    "role": "Admin"
                })
            elif isinstance(admin, dict):
                # New format - use stored data
                results.append({
                    "userId": admin.get("userId", ""),
                    "displayName": admin.get("displayName", ""),
                    "email": admin.get("email", ""),
                    "role": "Admin"
                })
        # doc managers (support both old bare-string format and new {userId, ...} format)
        for dm in ws.get("documentManagers", []):
            if isinstance(dm, dict):
                results.append({
                    "userId": dm.get("userId", ""),
                    "displayName": dm.get("displayName", ""),
                    "email": dm.get("email", ""),
                    "role": "DocumentManager"
                })
            else:
                # Legacy bare-string entry has no stored name or email.
                results.append({
                    "userId": dm,
                    "displayName": "",
                    "email": "",
                    "role": "DocumentManager"
                })

        # filter
        def keep(m):
            if role_filter and m["role"] != role_filter:
                return False
            if search:
                dn = m["displayName"].lower()
                em = m["email"].lower()
                return search in dn or search in em
            return True

        return jsonify([m for m in results if keep(m)]), 200

    @bp.route("/api/public_workspaces/<ws_id>/members", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_add_public_member(ws_id):
        """
        POST /api/public_workspaces/<ws_id>/members
        Body JSON: { "userId": "", "displayName": "", "email": "" }
        Owner/Admin only: bypass request flow.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        data = request.get_json() or {}
        new_id = data.get("userId")
        if not new_id:
            return jsonify({"error": "Missing userId"}), 400

        def apply(ws):
            # R5.5: decide the caller's role on the fresh copy through the one role helper.
            if get_user_role_in_public_workspace(ws, user_id) not in ["Owner", "Admin"]:
                raise _PublicClassicResponse({"error": "Forbidden"}, 403)
            # prevent dup
            if any(_member_user_id(dm) == new_id for dm in ws.get("documentManagers", [])):
                raise _PublicClassicResponse({"error": "Already a manager"}, 400)
            ws.setdefault("documentManagers", []).append({
                "userId": new_id,
                "displayName": data.get("displayName", ""),
                "email": data.get("email", "")
            })
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            return ws

        committed, refusal = _guarded_public_write(ws_id, apply, cache_reason="public_workspace_member_added")
        if refusal:
            return refusal

        # Send notification to the added member
        try:
            create_notification(
                user_id=new_id,
                notification_type='public_workspace_membership_change',
                title='Added to Public Workspace',
                message=f"You have been added to the public workspace '{committed.get('name', 'Unknown')}' as Document Manager.",
                link_url=f"/public_workspaces/{quote(str(ws_id), safe='')}",
                metadata={
                    'workspace_id': ws_id,
                    'workspace_name': committed.get('name', 'Unknown'),
                    'role': 'DocumentManager',
                    'added_by': info.get('email', 'Unknown')
                }
            )
        except Exception as notif_error:
            debug_print(f"Failed to create notification for new member: {notif_error}")
        
        return jsonify({"message": "Member added"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/members/<member_id>", methods=["DELETE"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_remove_public_member(ws_id, member_id):
        """
        DELETE /api/public_workspaces/<ws_id>/members/<member_id>
        - Owner cannot remove self.
        - Owner/Admin remove documentManagers.
        """
        info = get_current_user_info()
        user_id = info["userId"]

        # if self-removal
        if member_id == user_id:
            return jsonify({"error": "Cannot leave public workspace"}), 403

        def apply(ws):
            # R5.5: only Owner/Admin can remove others, decided on the fresh copy.
            if get_user_role_in_public_workspace(ws, user_id) not in ["Owner", "Admin"]:
                raise _PublicClassicResponse({"error": "Forbidden"}, 403)
            # remove from admins if present
            ws["admins"] = remove_user_from_admins(member_id, ws.get("admins", []))
            # remove from doc managers
            ws["documentManagers"] = [
                dm for dm in ws.get("documentManagers", [])
                if _member_user_id(dm) != member_id
            ]
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            return ws

        _committed, refusal = _guarded_public_write(ws_id, apply, cache_reason="public_workspace_member_removed")
        if refusal:
            return refusal
        return jsonify({"success": True, "message": "Removed"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/members/<member_id>", methods=["PATCH"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_update_public_member_role(ws_id, member_id):
        """
        PATCH /api/public_workspaces/<ws_id>/members/<member_id>
        Body JSON: { "role": "Admin" | "DocumentManager" }
        Owner/Admin only.
        """
        info = get_current_user_info()
        user_id = info["userId"]
        data = request.get_json() or {}
        new_role = data.get("role")

        def _stored_member_identity(ws):
            """Name/email for member_id from the workspace's own admin/DM entries."""
            for dm in ws.get("documentManagers", []):
                if isinstance(dm, dict) and dm.get("userId") == member_id:
                    return dm.get("displayName", ""), dm.get("email", "")
            for admin in ws.get("admins", []):
                if isinstance(admin, dict) and admin.get("userId") == member_id:
                    return admin.get("displayName", ""), admin.get("email", "")
            return None

        # R5.7: carry the member's stored name and email when they move between
        # admins and documentManagers. The caller's role and the requested role
        # are checked on the pre-read *before* any Graph call, so an unauthorized
        # or invalid request can never trigger a Graph lookup; Graph is the
        # fallback only for a legacy bare-string entry, and runs once, before the
        # guarded write, never inside the retryable change. The authoritative
        # decision is still re-made on the fresh copy inside ``apply``.
        current = find_public_workspace_by_id(ws_id)
        if not current:
            return jsonify({"error": "Not found"}), 404
        if get_user_role_in_public_workspace(current, user_id) not in ["Owner", "Admin"]:
            return jsonify({"error": "Forbidden"}), 403
        if new_role not in ["Admin", "DocumentManager"]:
            return jsonify({"error": "Invalid role"}), 400
        fallback = _stored_member_identity(current)
        if fallback is None:
            if _is_bare_string_member(current, member_id):
                try:
                    details = get_user_details_from_graph(member_id)
                    fallback = (details.get("displayName", ""), details.get("email", ""))
                except Exception:
                    fallback = ("", "")
            else:
                fallback = ("", "")

        outcome = {}

        def apply(ws):
            # R5.5: decide the caller's role on the fresh copy through the one role helper.
            if get_user_role_in_public_workspace(ws, user_id) not in ["Owner", "Admin"]:
                raise _PublicClassicResponse({"error": "Forbidden"}, 403)
            if new_role not in ["Admin", "DocumentManager"]:
                raise _PublicClassicResponse({"error": "Invalid role"}, 400)

            member_name, member_email = _stored_member_identity(ws) or fallback
            outcome["old_role"] = get_user_role_in_public_workspace(ws, member_id)

            # clear any existing membership rows for this user
            ws["admins"] = remove_user_from_admins(member_id, ws.get("admins", []))
            ws["documentManagers"] = [
                dm for dm in ws.get("documentManagers", [])
                if _member_user_id(dm) != member_id
            ]
            entry = {
                "userId": member_id,
                "displayName": member_name,
                "email": member_email
            }
            if new_role == "Admin":
                ws.setdefault("admins", []).append(entry)
            else:
                ws.setdefault("documentManagers", []).append(entry)
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            return ws

        committed, refusal = _guarded_public_write(ws_id, apply, cache_reason="public_workspace_member_role_updated")
        if refusal:
            return refusal

        # Send notification to the member whose role changed
        try:
            create_notification(
                user_id=member_id,
                notification_type='public_workspace_membership_change',
                title='Workspace Role Changed',
                message=f"Your role in the public workspace '{committed.get('name', 'Unknown')}' has been changed to {new_role}.",
                link_url=f"/public_workspaces/{quote(str(ws_id), safe='')}",
                metadata={
                    'workspace_id': ws_id,
                    'workspace_name': committed.get('name', 'Unknown'),
                    'old_role': outcome.get('old_role', 'DocumentManager'),
                    'new_role': new_role,
                    'changed_by': info.get('email', 'Unknown')
                }
            )
        except Exception as notif_error:
            debug_print(f"Failed to create notification for role change: {notif_error}")
        
        return jsonify({"success": True, "message": "Role updated"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/transferOwnership", methods=["PATCH"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_transfer_public_ownership(ws_id):
        """
        PATCH /api/public_workspaces/<ws_id>/transferOwnership
        Body JSON: { "newOwnerId": "<userId>" }
        Only current owner may transfer.
        """
        info = get_current_user_info()
        user_id = info["userId"]
        data = request.get_json() or {}
        new_owner = data.get("newOwnerId")

        def _new_owner_identity(ws):
            """New owner's stored name/email from the workspace's own entries."""
            for dm in ws.get("documentManagers", []):
                if isinstance(dm, dict) and dm.get("userId") == new_owner:
                    return {"userId": new_owner, "displayName": dm.get("displayName", ""), "email": dm.get("email", "")}
            for admin in ws.get("admins", []):
                if isinstance(admin, dict) and admin.get("userId") == new_owner:
                    return {"userId": new_owner, "displayName": admin.get("displayName", ""), "email": admin.get("email", "")}
            return None

        # R5.7: carry the new owner's stored name and email. The caller must be
        # the current owner, which is checked on the pre-read *before* any Graph
        # call, so an unauthorized transfer can never trigger a Graph lookup;
        # Graph is the fallback only for a legacy bare-string entry in either
        # admins or documentManagers, and runs once, before the guarded write,
        # never inside the retryable change. The owner check is re-made on the
        # fresh copy inside ``apply``.
        current = find_public_workspace_by_id(ws_id)
        if not current:
            return jsonify({"error": "Not found"}), 404
        if (current.get("owner") or {}).get("userId") != user_id:
            return jsonify({"error": "Forbidden"}), 403
        graph_fallback = None
        if _new_owner_identity(current) is None and _is_bare_string_member(current, new_owner):
            try:
                d = get_user_details_from_graph(new_owner)
                graph_fallback = {"userId": new_owner, "displayName": d.get("displayName", ""), "email": d.get("email", "")}
            except Exception:
                graph_fallback = {"userId": new_owner, "displayName": "", "email": ""}

        def apply(ws):
            if ws["owner"]["userId"] != user_id:
                raise _PublicClassicResponse({"error": "Forbidden"}, 403)

            # R5.5: eligibility on the fresh copy, recognising both admin formats.
            is_member = (
                any(_member_user_id(dm) == new_owner for dm in ws.get("documentManagers", [])) or
                is_user_in_admins(new_owner, ws.get("admins", []))
            )
            if not is_member:
                raise _PublicClassicResponse({"error": "New owner must be a manager or admin"}, 400)

            # decision 21: the old owner stays a DocumentManager with their name and email
            old_owner_id = ws["owner"]["userId"]
            old_owner_name = ws["owner"].get("displayName", "")
            old_owner_email = ws["owner"].get("email", "")

            ws["owner"] = _new_owner_identity(ws) or graph_fallback or {
                "userId": new_owner, "displayName": "", "email": ""
            }
            # remove the new owner from docManagers/admins (R5.5: both formats)
            ws["documentManagers"] = [dm for dm in ws.get("documentManagers", []) if _member_user_id(dm) != new_owner]
            ws["admins"] = remove_user_from_admins(new_owner, ws.get("admins", []))

            ws.setdefault("documentManagers", []).append({
                "userId": old_owner_id,
                "displayName": old_owner_name,
                "email": old_owner_email
            })
            ws["modifiedDate"] = datetime.utcnow().isoformat()
            return ws

        _committed, refusal = _guarded_public_write(ws_id, apply, cache_reason="public_workspace_ownership_transferred")
        if refusal:
            return refusal
        return jsonify({"message": "Ownership transferred"}), 200

    @bp.route("/api/public_workspaces/<ws_id>/fileCount", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_public_file_count(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/fileCount
        Returns count of documents in this workspace.
        """
        get_current_user_info()

        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404
        # Allow any logged-in user to view file count for public workspaces

        query = "SELECT VALUE COUNT(1) FROM d WHERE d.public_workspace_id = @wsId"
        params = [{"name": "@wsId", "value": ws_id}]
        count_iter = cosmos_public_documents_container.query_items(
            query=query,
            parameters=params,
            enable_cross_partition_query=True
        )
        file_count = next(count_iter, 0)
        return jsonify({"fileCount": file_count}), 200

    @bp.route("/api/public_workspaces/<ws_id>/promptCount", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_public_prompt_count(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/promptCount
        Returns count of prompts in this workspace.
        """
        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404

        prompt_count = count_public_prompts_for_workspace(ws_id)
        return jsonify({"promptCount": prompt_count}), 200

    @bp.route("/api/public_workspaces/<ws_id>/stats", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_public_workspace_stats(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/stats
        Returns statistics for the workspace including documents, storage, tokens, and members.
        """
        info = get_current_user_info()
        user_id = info["userId"]
        
        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404

        # Check user has access - must be member
        is_member = (
            ws["owner"]["userId"] == user_id or
            is_user_in_admins(user_id, ws.get("admins", [])) or
            any(_member_user_id(dm) == user_id for dm in ws.get("documentManagers", []))
        )
        if not is_member:
            return jsonify({"error": "Forbidden"}), 403

        try:
            stats_window = resolve_bounded_stats_time_window(request.args)
        except ValueError as ex:
            return jsonify({"error": str(ex)}), 400

        # Get metrics from workspace record (pre-calculated)
        metrics = ws.get("metrics", {})
        document_metrics = metrics.get("document_metrics", {})
        
        total_documents = document_metrics.get("total_documents", 0)
        storage_used = document_metrics.get("storage_account_size", 0)

        # Get member count
        admins = ws.get("admins", [])
        doc_managers = ws.get("documentManagers", [])
        total_members = 1 + len(admins) + len(doc_managers)

        start_date = stats_window['start_date_iso']
        end_date = stats_window['end_date_iso']
        
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Workspace ID: {ws_id}")
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Start date: {start_date}")
        debug_print(f"[PUBLIC_WORKSPACE_STATS] End date: {end_date}")
        
        token_query = """
            SELECT a.usage
            FROM a 
            WHERE a.workspace_context.public_workspace_id = @wsId 
            AND (
                (IS_DEFINED(a.timestamp) AND a.timestamp >= @startDate AND a.timestamp <= @endDate)
                OR (IS_DEFINED(a.created_at) AND a.created_at >= @startDate AND a.created_at <= @endDate)
            )
            AND a.activity_type = 'token_usage'
        """
        token_params = [
            {"name": "@wsId", "value": ws_id},
            {"name": "@startDate", "value": start_date},
            {"name": "@endDate", "value": end_date}
        ]
        
        total_tokens = 0
        try:
            token_iter = cosmos_activity_logs_container.query_items(
                query=token_query,
                parameters=token_params,
                enable_cross_partition_query=True
            )
            for item in token_iter:
                usage = item.get("usage", {})
                total_tokens += usage.get("total_tokens", 0)
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Total tokens accumulated: {total_tokens}")
        except Exception as e:
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Error querying total tokens: {e}")
            import traceback
            traceback.print_exc()

        # Get activity data for charts (last 30 days)
        doc_activity_labels = []
        doc_upload_data = []
        doc_delete_data = []
        token_usage_labels = []
        token_usage_data = []
        date_series = build_stats_date_series(stats_window['start_date'], stats_window['end_date'])
        date_index_by_key = {}
        
        for index, day in enumerate(date_series):
            date_index_by_key[day['date']] = index
            doc_activity_labels.append(day['label'])
            token_usage_labels.append(day['label'])
            doc_upload_data.append(0)
            doc_delete_data.append(0)
            token_usage_data.append(0)

        # Get document upload activity by day
        doc_upload_query = """
            SELECT a.timestamp, a.created_at
            FROM a
            WHERE a.workspace_context.public_workspace_id = @wsId
            AND (
                (IS_DEFINED(a.timestamp) AND a.timestamp >= @startDate AND a.timestamp <= @endDate)
                OR (IS_DEFINED(a.created_at) AND a.created_at >= @startDate AND a.created_at <= @endDate)
            )
            AND a.activity_type = 'document_creation'
        """
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Document upload query: {doc_upload_query}")
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Query params: {token_params}")
        try:
            activity_iter = cosmos_activity_logs_container.query_items(
                query=doc_upload_query,
                parameters=token_params,
                enable_cross_partition_query=True
            )
            upload_results = list(activity_iter)
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Document upload results count: {len(upload_results)}")
            
            for item in upload_results:
                timestamp = item.get("timestamp") or item.get("created_at")
                if timestamp:
                    date_key = timestamp_to_stats_date_key(timestamp)
                    idx = date_index_by_key.get(date_key)
                    if idx is not None:
                        doc_upload_data[idx] += 1
                        debug_print(f"[PUBLIC_WORKSPACE_STATS] Added upload for {date_key}")
        except Exception as e:
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Error querying document uploads: {e}")
            import traceback
            traceback.print_exc()

        # Get document delete activity by day
        doc_delete_query = """
            SELECT a.timestamp, a.created_at
            FROM a
            WHERE a.workspace_context.public_workspace_id = @wsId
            AND (
                (IS_DEFINED(a.timestamp) AND a.timestamp >= @startDate AND a.timestamp <= @endDate)
                OR (IS_DEFINED(a.created_at) AND a.created_at >= @startDate AND a.created_at <= @endDate)
            )
            AND a.activity_type = 'document_deletion'
        """
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Document delete query: {doc_delete_query}")
        try:
            delete_iter = cosmos_activity_logs_container.query_items(
                query=doc_delete_query,
                parameters=token_params,
                enable_cross_partition_query=True
            )
            delete_results = list(delete_iter)
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Document delete results count: {len(delete_results)}")
            
            for item in delete_results:
                timestamp = item.get("timestamp") or item.get("created_at")
                if timestamp:
                    date_key = timestamp_to_stats_date_key(timestamp)
                    idx = date_index_by_key.get(date_key)
                    if idx is not None:
                        doc_delete_data[idx] += 1
                        debug_print(f"[PUBLIC_WORKSPACE_STATS] Added delete for {date_key}")
        except Exception as e:
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Error querying document deletes: {e}")
            import traceback
            traceback.print_exc()

        # Get token usage by day
        token_activity_query = """
            SELECT a.timestamp, a.created_at, a.usage
            FROM a
            WHERE a.workspace_context.public_workspace_id = @wsId
            AND (
                (IS_DEFINED(a.timestamp) AND a.timestamp >= @startDate AND a.timestamp <= @endDate)
                OR (IS_DEFINED(a.created_at) AND a.created_at >= @startDate AND a.created_at <= @endDate)
            )
            AND a.activity_type = 'token_usage'
        """
        debug_print(f"[PUBLIC_WORKSPACE_STATS] Token usage query: {token_activity_query}")
        try:
            token_activity_iter = cosmos_activity_logs_container.query_items(
                query=token_activity_query,
                parameters=token_params,
                enable_cross_partition_query=True
            )
            token_results = list(token_activity_iter)
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Token usage results count: {len(token_results)}")
            
            for item in token_results:
                timestamp = item.get("timestamp") or item.get("created_at")
                if timestamp:
                    date_key = timestamp_to_stats_date_key(timestamp)
                    idx = date_index_by_key.get(date_key)
                    if idx is not None:
                        usage = item.get("usage", {})
                        tokens = usage.get("total_tokens", 0)
                        token_usage_data[idx] += tokens
                        debug_print(f"[PUBLIC_WORKSPACE_STATS] Added {tokens} tokens for {date_key}")
        except Exception as e:
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Error querying token usage: {e}")
            import traceback
            traceback.print_exc()

        # Get separate storage metrics
        ai_search_size = document_metrics.get("ai_search_size", 0)
        storage_account_size = document_metrics.get("storage_account_size", 0)

        stats = {
            "totalDocuments": total_documents,
            "storageUsed": storage_used,
            "storageLimit": 10737418240,  # 10GB default
            "totalTokens": total_tokens,
            "totalMembers": total_members,
            "storage": {
                "ai_search_size": ai_search_size,
                "storage_account_size": storage_account_size,
                "knowledge_graph_size": document_metrics.get("knowledge_graph_size", 0)
            },
            "documentActivity": {
                "labels": doc_activity_labels,
                "uploads": doc_upload_data,
                "deletes": doc_delete_data
            },
            "tokenUsage": {
                "labels": token_usage_labels,
                "data": token_usage_data
            },
            "dateRange": [day['date'] for day in date_series],
            "window": stats_window_response_payload(stats_window)
        }
        
        if is_debug_enabled():
            debug_print(f"[PUBLIC_WORKSPACE_STATS] Final stats: {stats}")

        return jsonify(stats), 200

    @bp.route("/api/public_workspaces/<ws_id>/activity", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def api_public_workspace_activity(ws_id):
        """
        GET /api/public_workspaces/<ws_id>/activity
        Returns recent activity timeline for the workspace.
        Only accessible by owner and admins.
        """
        info = get_current_user_info()
        user_id = info["userId"]
        
        ws = find_public_workspace_by_id(ws_id)
        if not ws:
            return jsonify({"error": "Not found"}), 404

        # Check user is owner or admin (NOT document managers or regular members)
        is_owner = ws["owner"]["userId"] == user_id
        is_admin = is_user_in_admins(user_id, ws.get("admins", []))
        
        if not (is_owner or is_admin):
            return jsonify({"error": "Forbidden - Only workspace owners and admins can view activity timeline"}), 403

        # Get pagination parameters
        limit = request.args.get('limit', 50, type=int)
        if limit not in [10, 20, 50]:
            limit = 50

        # Get recent activity
        query = f"""
            SELECT TOP {limit} *
            FROM a
            WHERE a.workspace_context.public_workspace_id = @wsId
            ORDER BY a.timestamp DESC
        """
        params = [{"name": "@wsId", "value": ws_id}]
        
        debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Workspace ID: {ws_id}")
        debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Query: {query}")
        debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Params: {params}")
        
        activities = []
        try:
            activity_iter = cosmos_activity_logs_container.query_items(
                query=query,
                parameters=params,
                enable_cross_partition_query=True
            )
            activities = list(activity_iter)
            debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Found {len(activities)} activity records")
            if activities:
                debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Sample activity: {activities[0] if activities else 'None'}")
        except Exception as e:
            debug_print(f"[PUBLIC_WORKSPACE_ACTIVITY] Error querying activities: {e}")
            import traceback
            traceback.print_exc()

        return jsonify(activities), 200
