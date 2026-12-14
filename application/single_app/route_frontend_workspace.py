# route_frontend_workspace.py

import logging

from functions_appinsights import log_event
from config import *
from flask import redirect, render_template, session, url_for
from functions_authentication import *
from functions_group import get_user_groups
from functions_governance import filter_governed_model_endpoints
from functions_public_workspaces import get_user_visible_public_workspace_docs
from functions_settings import *
from functions_source_review import is_url_access_enabled_for_user
from functions_workspace_sections import build_workspace_section_availability
from swagger_wrapper import swagger_route, get_auth_security

# Names other modules take from this one, through `from route_frontend_workspace import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_frontend_workspace",
]


def register_route_frontend_workspace(bp):
    @bp.route('/workspace', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_workspace")
    def workspace():
        user_id = get_current_user_id()
        settings = get_settings()
        user_settings = get_user_settings(user_id)
        public_settings = sanitize_settings_for_user(settings)
        enable_document_classification = settings.get('enable_document_classification', False)
        enable_file_sharing = settings.get('enable_file_sharing', False)
        enable_extract_meta_data = settings.get('enable_extract_meta_data', False)
        enable_video_file_support = settings.get('enable_video_file_support', False)
        enable_audio_file_support = settings.get('enable_audio_file_support', False)
        user_info = get_current_user_info() or {}
        current_user_roles = (session.get('user') or {}).get('roles', [])
        public_settings['allow_user_workflows'] = is_user_workflows_enabled_for_user(
            settings,
            user_roles=current_user_roles,
        )
        public_settings['enable_url_access'] = is_url_access_enabled_for_user(
            settings,
            user_roles=current_user_roles,
        )
        public_settings['enable_workflow_ai_assistant'] = is_workflow_assistant_enabled_for_user(
            settings,
            user_roles=current_user_roles,
        )
        if not user_id:
            print("User not authenticated.")
            return redirect(url_for('frontend_authentication.login'))

        # Shared with the V2 interface so the two cannot disagree about which sections of
        # the personal workspace a user may see.
        workspace_availability = build_workspace_section_availability(
            settings,
            user_id,
            user_info=user_info,
            user_roles=current_user_roles,
        )
        file_sync_enabled = workspace_availability['file_sync_enabled']

        
        query = """
            SELECT VALUE COUNT(1)
            FROM c 
            WHERE c.user_id = @user_id
                AND NOT IS_DEFINED(c.percentage_complete)
        """
        parameters = [
            {"name": "@user_id", "value": user_id}
        ]

        legacy_docs_from_cosmos = list(
            cosmos_user_documents_container.query_items(
                query=query,
                parameters=parameters,
                enable_cross_partition_query=True
            )
        )
        legacy_count = legacy_docs_from_cosmos[0] if legacy_docs_from_cosmos else 0
        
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
        
        workspace_governance = workspace_availability['governance']

        personal_endpoints = user_settings.get("settings", {}).get("personal_model_endpoints", [])
        personal_model_endpoints = sanitize_model_endpoints_for_frontend(
            filter_governed_model_endpoints(user_id, personal_endpoints, "governance_user_endpoints"),
            include_hidden_persona_text=True,
        )
        global_model_endpoints = sanitize_model_endpoints_for_frontend(
            filter_governed_model_endpoints(user_id, settings.get("model_endpoints", []), "governance_global_endpoints")
        )
        user_groups_simple = []
        try:
            user_groups_simple = [
                {
                    'id': str(group.get('id') or ''),
                    'name': str(group.get('name') or group.get('id') or ''),
                }
                for group in get_user_groups(user_id)
                if group.get('id')
            ]
        except Exception as exc:
            log_event(
                f'[WORKSPACE_ROUTE] Failed to load workflow group picker options: {exc}',
                extra={'user_id': user_id},
                level=logging.WARNING,
                exceptionTraceback=True,
            )

        user_visible_public_workspaces = []
        try:
            user_visible_public_workspaces = [
                {
                    'id': str(workspace.get('id') or ''),
                    'name': str(workspace.get('name') or workspace.get('id') or ''),
                }
                for workspace in get_user_visible_public_workspace_docs(user_id)
                if workspace.get('id')
            ]
        except Exception as exc:
            log_event(
                f'[WORKSPACE_ROUTE] Failed to load workflow public picker options: {exc}',
                extra={'user_id': user_id},
                level=logging.WARNING,
                exceptionTraceback=True,
            )

        return render_template(
            'workspace.html', 
            settings=public_settings, 
            enable_document_classification=enable_document_classification, 
            enable_extract_meta_data=enable_extract_meta_data,
            enable_video_file_support=enable_video_file_support,
            enable_audio_file_support=enable_audio_file_support,
            enable_file_sharing=enable_file_sharing,
            legacy_docs_count=legacy_count,
            allowed_extension_categories=allowed_extension_categories,
            personal_model_endpoints=personal_model_endpoints,
            global_model_endpoints=global_model_endpoints,
            file_sync_enabled=file_sync_enabled,
            user_groups=user_groups_simple,
                user_visible_public_workspaces=user_visible_public_workspaces,
            workspace_governance=workspace_governance
        )

