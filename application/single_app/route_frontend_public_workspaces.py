# route_frontend_public_workspaces.py

from config import *
from flask import redirect, render_template, request, url_for
from functions_authentication import *
from functions_public_workspaces import update_active_public_workspace_for_user
from functions_settings import *
from functions_file_sync import FILE_SYNC_MANAGER_ROLES, assert_public_workspace_role, is_file_sync_enabled_for_public_workspace
from swagger_wrapper import swagger_route, get_auth_security

# Names other modules take from this one, through `from route_frontend_public_workspaces import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_frontend_public_workspaces",
]


def register_route_frontend_public_workspaces(bp):
    @bp.route("/my_public_workspaces", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def my_public_workspaces():
        return redirect(url_for('frontend_profile.profile', tab='public-workspaces'))

    @bp.route("/public_workspaces/<workspace_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def manage_public_workspace(workspace_id):
        user_id = get_current_user_id()
        settings = get_settings()
        public_settings = sanitize_settings_for_user(settings)
        try:
            assert_public_workspace_role(user_id, workspace_id, allowed_roles=FILE_SYNC_MANAGER_ROLES)
            user_info = get_current_user_info() or {}
            file_sync_enabled = is_file_sync_enabled_for_public_workspace(settings, workspace_id, user_info=user_info)
        except (LookupError, PermissionError):
            file_sync_enabled = False
        return render_template(
            "manage_public_workspace.html",
            settings=public_settings,
            app_settings=public_settings,
            workspace_id=workspace_id,
            file_sync_enabled=file_sync_enabled
        )
    
    @bp.route("/public_workspaces", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def public_workspaces():
        """
        Renders the Public Workspaces directory page (templates/public_workspaces.html).
        """
        settings = get_settings()
        public_settings = sanitize_settings_for_user(settings)

        # Feature flags
        enable_document_classification = settings.get('enable_document_classification', False)
        enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
        enable_video_file_support = settings.get('enable_video_file_support', False)
        enable_audio_file_support = settings.get('enable_audio_file_support', False)

        enable_video_uploads = enable_video_file_support in [True, 'True', 'true']
        enable_audio_uploads = enable_audio_file_support in [True, 'True', 'true']
        allowed_extension_categories = get_allowed_extension_categories(
            enable_video=enable_video_uploads,
            enable_audio=enable_audio_uploads,
            enable_xsd=bool(
                settings.get('enable_enhanced_citations', False)
                and CLIENTS.get("storage_account_office_docs_client")
            ),
        )
        
        return render_template(
            'public_workspaces.html',
            settings=public_settings,
            app_settings=public_settings,
            enable_document_classification=enable_document_classification,
            enable_extract_meta_data=enable_extract_meta_data,
            enable_video_file_support=enable_video_file_support,
            enable_audio_file_support=enable_audio_file_support,
            allowed_extension_categories=allowed_extension_categories
        )

    @bp.route("/public_directory", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def public_directory():
        """
        Renders the Public Directory page (templates/public_directory.html).
        This page shows all public workspaces in a table format with search functionality.
        """
        settings = get_settings()
        public_settings = sanitize_settings_for_user(settings)
        
        return render_template(
            'public_directory.html',
            settings=public_settings,
            app_settings=public_settings
        )

    @bp.route('/set_active_public_workspace', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_public_workspaces")
    def set_active_public_workspace():
        user_id = get_current_user_id()
        workspace_id = request.form.get("workspace_id")
        if not user_id or not workspace_id:
            return "Missing user or workspace id", 400

        try:
            update_active_public_workspace_for_user(user_id, workspace_id)
        except LookupError:
            return "Workspace not found", 404

        return redirect(url_for('frontend_public_workspaces.public_workspaces'))
