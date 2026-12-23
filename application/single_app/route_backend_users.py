# route_backend_users.py

from urllib.parse import quote

from azure.cosmos import exceptions
import logging
from config import *
import requests
from flask import jsonify, request, session
from collaboration_models import (
    COLLABORATION_KIND,
    MEMBERSHIP_STATUS_ACCEPTED,
    MEMBERSHIP_STATUS_PENDING,
    get_collaboration_user_state_doc_id,
    normalize_collaboration_user,
)
from functions_appinsights import log_event
from functions_action_manifest import McpConfigurationError
from functions_ai_notice import (
    AI_NOTICE_USER_SETTINGS_KEY,
    build_ai_notice_dismissal_record,
)
from functions_authentication import *
from functions_group import (
    check_group_status_allows_operation,
    get_user_groups,
    get_user_role_in_group,
    update_active_group_for_user,
)
from functions_latest_features_nav import (
    LATEST_FEATURES_HIDDEN_VERSION_SETTING,
    normalize_latest_features_hidden_version,
)
from functions_legacy_action_management import (
    LegacyActionConflictError,
    legacy_action_management_view,
    legacy_action_snapshots,
)
from functions_color_schemes import (
    ColorSchemeError,
    normalize_color_mode,
    normalize_custom_color_mode,
)
from functions_message_visual_styles import (
    VisualStyleError,
    sanitize_visual_style,
)
from functions_orchestration_schema import APPROVAL_MODES
from functions_public_workspaces import update_active_public_workspace_for_user
from functions_settings import *
from swagger_wrapper import swagger_route, get_auth_security


# Names other modules take from this one, through `from route_backend_users import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_backend_users",
]


PROFILE_LOOKUP_MEMBERSHIP_STATUSES = {
    MEMBERSHIP_STATUS_ACCEPTED,
    MEMBERSHIP_STATUS_PENDING,
}

# Guided tours the new interface ships. Must match the ids in v2_ui/src/lib/tours.ts.
TUTORIAL_IDS = frozenset({"chat", "workspace"})

# /api/userSearch waits at most this long for Graph, the bound the SimpleChat
# operations' Graph calls use.
USER_SEARCH_GRAPH_TIMEOUT_SECONDS = 20
USER_SEARCH_FAILED_MESSAGE = "Graph API request failed"
USER_SEARCH_TIMEOUT_MESSAGE = "Graph API request timed out"


def _escape_graph_odata_literal(value):
    return str(value or "").replace("'", "''")


def _build_user_info_response(user_id, display_name="", email="", user_principal_name=""):
    resolved_email = email or user_principal_name or ""
    return {
        "id": user_id,
        "user_id": user_id,
        "displayName": display_name or resolved_email or "",
        "display_name": display_name or resolved_email or "",
        "email": resolved_email,
        "mail": email or "",
        "userPrincipalName": user_principal_name or resolved_email,
    }


def _get_graph_user_info_by_id(user_id):
    normalized_user_id = str(user_id or "").strip()
    if not normalized_user_id:
        return None

    try:
        user_endpoint = get_graph_endpoint(f"/users/{quote(normalized_user_id, safe='')}")
    except ValueError as error:
        log_event(
            "[USERS] Graph user info lookup rejected an invalid path",
            extra={"error_type": type(error).__name__},
            level=logging.WARNING,
        )
        return None

    token = get_valid_access_token()
    if not token:
        return None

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
    user = response.json() or {}
    graph_user_id = user.get("id") or normalized_user_id
    return _build_user_info_response(
        graph_user_id,
        display_name=user.get("displayName", ""),
        email=user.get("mail", ""),
        user_principal_name=user.get("userPrincipalName", ""),
    )


def _normalize_user_lookup_id(value):
    return str(value or '').strip()


def _is_current_actor_admin():
    current_user = session.get('user') or {}
    roles = current_user.get('roles') or []
    return 'Admin' in roles


def _log_profile_relationship_check_error(check_name, actor_user_id, target_user_id, error):
    log_event(
        f'[USER_PROFILE] {check_name} relationship check failed closed',
        extra={
            'actor_user_id': actor_user_id,
            'target_user_id': target_user_id,
            'error_type': type(error).__name__,
        },
        level=logging.WARNING,
        debug_only=True,
    )


def _has_shared_group_profile_relationship(actor_user_id, target_user_id):
    try:
        for group_doc in get_user_groups(actor_user_id):
            allowed, _ = check_group_status_allows_operation(group_doc, 'view')
            if not allowed:
                continue
            if get_user_role_in_group(group_doc, target_user_id):
                return True
    except Exception as ex:
        _log_profile_relationship_check_error('Group', actor_user_id, target_user_id, ex)

    return False


def _has_shared_document_profile_relationship(actor_user_id, target_user_id):
    actor_user_prefix = f'{actor_user_id},'
    target_user_prefix = f'{target_user_id},'
    query = """
        SELECT TOP 1 VALUE c.id
        FROM c
        WHERE IS_DEFINED(c.shared_user_ids)
        AND (
            (
                c.user_id = @actor_user_id
                AND (
                    ARRAY_CONTAINS(c.shared_user_ids, @target_user_id)
                    OR EXISTS(SELECT VALUE shared_user FROM shared_user IN c.shared_user_ids WHERE STARTSWITH(shared_user, @target_user_prefix))
                )
            )
            OR (
                c.user_id = @target_user_id
                AND (
                    ARRAY_CONTAINS(c.shared_user_ids, @actor_user_id)
                    OR EXISTS(SELECT VALUE shared_user FROM shared_user IN c.shared_user_ids WHERE STARTSWITH(shared_user, @actor_user_prefix))
                )
            )
        )
    """
    parameters = [
        {'name': '@actor_user_id', 'value': actor_user_id},
        {'name': '@target_user_id', 'value': target_user_id},
        {'name': '@actor_user_prefix', 'value': actor_user_prefix},
        {'name': '@target_user_prefix', 'value': target_user_prefix},
    ]

    try:
        matching_document_ids = list(cosmos_user_documents_container.query_items(
            query=query,
            parameters=parameters,
            enable_cross_partition_query=True,
        ))
        return bool(matching_document_ids)
    except Exception as ex:
        _log_profile_relationship_check_error('Document', actor_user_id, target_user_id, ex)

    return False


def _has_collaboration_profile_relationship(actor_user_id, target_user_id):
    query = """
        SELECT TOP 50 c.conversation_id
        FROM c
        WHERE c.user_id = @actor_user_id
        AND c.conversation_kind = @conversation_kind
        AND (
            c.membership_status = @accepted_status
            OR c.membership_status = @pending_status
        )
    """
    parameters = [
        {'name': '@actor_user_id', 'value': actor_user_id},
        {'name': '@conversation_kind', 'value': COLLABORATION_KIND},
        {'name': '@accepted_status', 'value': MEMBERSHIP_STATUS_ACCEPTED},
        {'name': '@pending_status', 'value': MEMBERSHIP_STATUS_PENDING},
    ]

    try:
        actor_states = list(cosmos_collaboration_user_state_container.query_items(
            query=query,
            parameters=parameters,
            partition_key=actor_user_id,
        ))
        for actor_state in actor_states:
            conversation_id = _normalize_user_lookup_id(actor_state.get('conversation_id'))
            if not conversation_id:
                continue

            try:
                target_state = cosmos_collaboration_user_state_container.read_item(
                    item=get_collaboration_user_state_doc_id(target_user_id, conversation_id),
                    partition_key=target_user_id,
                )
            except exceptions.CosmosResourceNotFoundError:
                continue

            target_status = _normalize_user_lookup_id(target_state.get('membership_status'))
            if target_status in PROFILE_LOOKUP_MEMBERSHIP_STATUSES:
                return True
    except Exception as ex:
        _log_profile_relationship_check_error('Collaboration', actor_user_id, target_user_id, ex)

    return False


def _authorize_user_profile_access(target_user_id):
    actor_user_id = _normalize_user_lookup_id(get_current_user_id())
    normalized_target_user_id = _normalize_user_lookup_id(target_user_id)

    if not actor_user_id:
        raise PermissionError('Authenticated user is required')
    if not normalized_target_user_id:
        raise LookupError('Target user is required')

    if actor_user_id == normalized_target_user_id:
        return actor_user_id, normalized_target_user_id
    if _is_current_actor_admin():
        return actor_user_id, normalized_target_user_id
    if _has_shared_group_profile_relationship(actor_user_id, normalized_target_user_id):
        return actor_user_id, normalized_target_user_id
    if _has_shared_document_profile_relationship(actor_user_id, normalized_target_user_id):
        return actor_user_id, normalized_target_user_id
    if _has_collaboration_profile_relationship(actor_user_id, normalized_target_user_id):
        return actor_user_id, normalized_target_user_id

    log_event(
        '[USER_PROFILE] Denied cross-user profile lookup',
        extra={
            'actor_user_id': actor_user_id,
            'target_user_id': normalized_target_user_id,
        },
        level=logging.WARNING,
    )
    raise PermissionError('User profile access denied')


def _read_authorized_user_profile_document(target_user_id):
    actor_user_id, normalized_target_user_id = _authorize_user_profile_access(target_user_id)
    user_doc = cosmos_user_settings_container.read_item(
        item=normalized_target_user_id,
        partition_key=normalized_target_user_id,
    )
    return actor_user_id, normalized_target_user_id, user_doc


def _user_profile_not_found_response():
    return jsonify({'error': 'User not found or access denied'}), 404


def register_route_backend_users(bp):
    """
    This route will expose GET /api/userSearch?query=<searchTerm> which calls
    Microsoft Graph to find users by displayName, mail, userPrincipalName, etc.
    """

    @bp.route("/api/userSearch", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_user_search():
        query = request.args.get("query", "").strip()
        if not query:
            return jsonify([]), 200

        safe_query = _escape_graph_odata_literal(query)

        token = get_valid_access_token()
        if not token:
            return jsonify({"error": "Could not acquire access token"}), 401

        user_endpoint = get_graph_endpoint("/users")
            
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json"
        }

        filter_str = (
            f"startswith(displayName, '{safe_query}') "
            f"or startswith(mail, '{safe_query}') "
            f"or startswith(userPrincipalName, '{safe_query}')"
        )
        params = {
            "$filter": filter_str,
            "$top": 10,
            "$select": "id,displayName,mail,userPrincipalName"
        }

        # A failure answers only a fixed message: Graph's error body can name the
        # tenant, the app and its permissions, so it is neither returned nor logged.
        try:
            response = requests.get(
                user_endpoint,
                headers=headers,
                params=params,
                timeout=USER_SEARCH_GRAPH_TIMEOUT_SECONDS,
            )
            response.raise_for_status() # Raise an exception for bad status codes (4xx or 5xx)
            user_results = response.json().get("value", [])
        except requests.exceptions.Timeout:
            log_event(
                "[USERS] Graph user search timed out",
                extra={"status_code": None},
                level=logging.WARNING,
            )
            return jsonify({"error": USER_SEARCH_TIMEOUT_MESSAGE}), 504
        except (requests.exceptions.RequestException, ValueError) as e:
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            log_event(
                "[USERS] Graph user search failed",
                extra={"status_code": status_code},
                level=logging.WARNING,
            )
            # Graph's own error status when it answered with one, otherwise a bad gateway.
            if not (isinstance(status_code, int) and status_code >= 400):
                status_code = 502
            return jsonify({"error": USER_SEARCH_FAILED_MESSAGE}), status_code

        results = []
        for user in user_results:
            email = user.get("mail") or user.get("userPrincipalName") or ""
            results.append({
                "id": user.get("id"),
                "displayName": user.get("displayName", "(no name)"),
                "email": email
            })
        return jsonify(results), 200

    @bp.route("/api/user/info/<user_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_get_user_info(user_id):
        """
        Get user info (email, display_name) by user_id (oid).
        """
        try:
            _, normalized_user_id = _authorize_user_profile_access(user_id)
        except (LookupError, PermissionError):
            return _user_profile_not_found_response()

        try:
            user_doc = cosmos_user_settings_container.read_item(
                item=normalized_user_id,
                partition_key=normalized_user_id,
            )
            return jsonify(_build_user_info_response(
                normalized_user_id,
                display_name=user_doc.get("display_name", ""),
                email=user_doc.get("email", ""),
            )), 200
        except exceptions.CosmosResourceNotFoundError:
            pass
        except Exception as ex:
            log_event(
                '[USER_PROFILE] Failed to load user info',
                extra={
                    'target_user_id': _normalize_user_lookup_id(user_id),
                    'error_type': type(ex).__name__,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )

        try:
            graph_user_info = _get_graph_user_info_by_id(normalized_user_id)
            if graph_user_info:
                return jsonify(graph_user_info), 200
        except requests.exceptions.RequestException as ex:
            log_event(
                "[USERS] Graph user info lookup failed",
                level=logging.WARNING,
                extra={
                    "target_user_id": normalized_user_id,
                    "status_code": getattr(ex.response, "status_code", None),
                },
                debug_only=True,
            )

        return _user_profile_not_found_response()

    @bp.route('/api/user/collaboration-suggestions', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_collaboration_suggestions():
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({"error": "Unable to identify user"}), 401

        query = str(request.args.get('query') or '').strip().lower()
        recent_only = str(request.args.get('recent_only', 'false')).strip().lower() == 'true'

        try:
            requested_limit = int(request.args.get('limit', 8))
        except (TypeError, ValueError):
            requested_limit = 8
        limit = max(1, min(requested_limit, 20))

        user_settings_doc = get_user_settings(user_id) or {}
        recent_collaborators = ((user_settings_doc.get('settings') or {}).get('recentCollaborators') or [])

        suggestions = []
        seen_user_ids = set()

        def add_suggestion(raw_value, source_label):
            fallback_user_id = None
            if isinstance(raw_value, dict):
                fallback_user_id = raw_value.get('id')

            normalized_user = normalize_collaboration_user(raw_value, fallback_user_id=fallback_user_id)
            if not normalized_user:
                return

            normalized_user_id = normalized_user.get('user_id')
            if not normalized_user_id or normalized_user_id == user_id or normalized_user_id in seen_user_ids:
                return

            haystack = f"{normalized_user.get('display_name', '')} {normalized_user.get('email', '')}".strip().lower()
            if query and query not in haystack:
                return

            seen_user_ids.add(normalized_user_id)
            suggestions.append({
                'user_id': normalized_user_id,
                'display_name': normalized_user.get('display_name'),
                'email': normalized_user.get('email'),
                'source': source_label,
            })

        for recent_collaborator in recent_collaborators:
            add_suggestion(recent_collaborator, 'recent')
            if len(suggestions) >= limit:
                return jsonify({'results': suggestions[:limit]}), 200

        if not recent_only and query:
            user_query = (
                f'SELECT TOP {max(limit * 3, 12)} c.id, c.display_name, c.email FROM c '
                'WHERE c.id != @current_user_id AND '
                '((IS_DEFINED(c.display_name) AND CONTAINS(LOWER(c.display_name), @query)) '
                'OR (IS_DEFINED(c.email) AND CONTAINS(LOWER(c.email), @query)))'
            )
            local_results = list(cosmos_user_settings_container.query_items(
                query=user_query,
                parameters=[
                    {'name': '@current_user_id', 'value': user_id},
                    {'name': '@query', 'value': query},
                ],
                enable_cross_partition_query=True,
            ))
            for local_result in local_results:
                add_suggestion({
                    'id': local_result.get('id'),
                    'display_name': local_result.get('display_name'),
                    'email': local_result.get('email'),
                }, 'local')
                if len(suggestions) >= limit:
                    break

        return jsonify({'results': suggestions[:limit]}), 200
    
    @bp.route('/api/user/settings', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required # Assuming this decorator confirms a valid user exists
    def user_settings():
        try:
            user_id = get_current_user_id()
            if not user_id:
                return jsonify({"error": "Unable to identify user"}), 401
        except ValueError:
            log_event("Unable to identify settings user", level=logging.WARNING)
            return jsonify({"error": "Unable to identify user"}), 401
        except Exception as e:
            log_event(
                "Unable to identify settings user",
                extra={"error_type": type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({"error": "Internal server error identifying user"}), 500


        # --- Handle POST Request (Update Settings) ---
        if request.method == 'POST':
            try:
                # Expect JSON data, as sent by the fetch API in chat-layout.js
                data = request.get_json(silent=True)

                if data is None:
                    return jsonify({"error": "Missing JSON body"}), 400
                if not isinstance(data, dict):
                    return jsonify({"error": "Request body must be an object"}), 400

                # The JS sends { settings: { key: value, ... } }
                # Extract the inner 'settings' dictionary
                settings_to_update = data.get('settings')

                if settings_to_update is None:
                     # Maybe the client sent the data flat? Handle for flexibility or error out.
                     # If you want to be strict:
                     return jsonify({"error": "Request body must contain a 'settings' object"}), 400
                     # If you want to be flexible (accept flat structure like {"activeGroupOid": "..."}):
                     # settings_to_update = data

                if not isinstance(settings_to_update, dict):
                    return jsonify({"error": "'settings' must be an object"}), 400

                # Basic validation could go here (e.g., check allowed keys, value types)
                # Example: Allowed keys
                allowed_keys = {
                    'preferredUiMode',
                    'activeGroupOid', 'layoutPreference', 'splitSizesPreference', 'dockedSidebarHidden', 
                    'darkModeEnabled', 'preferredModelDeployment', 'agents', 'plugins', "selected_agent", 
                    'navLayout', 'profileImage', 'enable_agents', 'streamingEnabled', 'reasoningEffortSettings',
                    'preferredModelId', 'dismissedMultiEndpointNotice',
                    # Public directory and workspace settings
                    'publicDirectorySavedLists', 'publicDirectorySettings', 'activePublicWorkspaceOid',
                    # Chat UI settings
                    'navbar_layout', 'chatLayout', 'showChatTitle', 'chatSplitSizes',
                    'deepResearchDefaultEnabled',
                    'orchestrationApprovalMode',
                    # The Orchestrate model choice, used by the V2 interface only.
                    'orchestrationModelRouting', 'orchestrationPreferredModelId',
                    # Which mode a new V2 conversation starts in, and the last setting
                    # of the Orchestrate toggle, which one of those start modes follows.
                    'orchestrationStartMode', 'orchestrationLastMode',
                    'aiNoticeDismissal',
                    'sidebarToggleStyle', 'sidebarMenuState', 'fontSizePreference',
                    'conversationContentsDrawerEnabled',
                    # Suggested follow-up questions and memory suggestions under answers
                    # (functions_turn_follow_through).
                    'suggestedFollowUpsEnabled', 'memorySuggestionsEnabled',
                    # Conversation list display, used by the V2 interface
                    'showConversationWorkspaceTags',
                    # V2 shell preferences. Deliberately namespaced rather than reusing
                    # dockedSidebarHidden / chatLayout, which describe the classic
                    # interface's own surfaces and would change its layout too.
                    'v2RailCollapsed', 'v2ChatWidth',
                    # Whether the personal workspace's own section rail is collapsed to
                    # icons. Separate from v2RailCollapsed, which is the shell's rail.
                    'v2WorkspaceRailCollapsed',
                    # Whether the V2 Admin Settings categories rail is collapsed to icons.
                    # Separate from the shell and workspace rails so each keeps its own state.
                    'v2AdminRailCollapsed',
                    # Whether the V2 Approvals categories rail is collapsed to icons.
                    'v2ApprovalsRailCollapsed',
                    # Whether the V2 admin Review center sections rail is collapsed to icons.
                    'v2ReviewRailCollapsed',
                    # Whether the V2 User Settings sections rail is collapsed to icons.
                    'v2UserSettingsRailCollapsed',
                    # Whether the V2 Control Center section rail is collapsed to icons.
                    'v2ControlCenterRailCollapsed',
                    # V2 Control Center Activity Logs: named filter combinations (saved views)
                    # and display preferences (time zone, density, trend strip visibility).
                    'v2ActivityLogSavedViews', 'v2ActivityLogPrefs',
                    # V2 document explorer: how the workspace documents list is presented
                    # (view mode, visible columns, page size, details pane) and the saved
                    # filter combinations pinned in its navigation rail.
                    'v2DocumentsPrefs', 'v2DocumentSavedViews',
                    # Default colours for diagrams and charts rendered in the V2 chat. A block
                    # someone recolours individually stores its own style on the message.
                    'v2MermaidStyle', 'v2ChartStyle',
                    # V2 color mode: light, dark, system or custom, and the user's own
                    # custom colors. Validated below against the administrator's rules.
                    'v2ColorMode', 'v2CustomColorMode',
                    LATEST_FEATURES_HIDDEN_VERSION_SETTING,
                    # Microphone permission settings
                    'microphonePermissionPreference', 'microphonePermissionState',
                    # Text-to-speech settings
                    'ttsEnabled', 'ttsVoice', 'ttsSpeed', 'ttsAutoplay', 'ttsQuality',
                    # AI response completion audio settings
                    'chatCompletionAudioEnabled', 'chatCompletionAudioMuted',
                    'chatCompletionAudioSound', 'chatCompletionAudioVolume',
                    # Tutorial visibility settings
                    'showTutorialButtons', 'tutorialVisibility',
                    # Desktop conversation notification settings
                    'desktopNotificationsEnabled',
                    # Whether the user's own workspace has a knowledge graph
                    'knowledge_graph_enabled',
                    # What that graph includes beside documents
                    'knowledge_graph_include_conversations', 'knowledge_graph_include_memories',
                    'knowledge_graph_include_generated_files', 'knowledge_graph_include_prompts',
                    'knowledge_graph_include_agents',
                    'recentCollaborators',
                    # Personal workspace settings managed by other backend/frontend flows
                    'personal_model_endpoints', 'tag_definitions',
                    # Retention settings kept for current and legacy profile payloads
                    'retention_policy', 'retention_policy_enabled', 'retention_policy_days',
                    # Metrics and other settings
                    'metrics', 'lastUpdated'
                } # Add others as needed
                invalid_keys = set(settings_to_update.keys()) - allowed_keys
                if invalid_keys:
                    log_event(
                        "Ignored unsupported user settings fields",
                        extra={"field_count": len(invalid_keys)},
                        level=logging.WARNING,
                    )
                    settings_to_update = {
                        key: value
                        for key, value in settings_to_update.items()
                        if key in allowed_keys
                    }
                    if not settings_to_update:
                        return jsonify({"error": "No valid settings keys provided"}), 400


                settings_to_update = dict(settings_to_update)
                if "preferredUiMode" in settings_to_update:
                    # Loaded at request time to keep the route's bootstrap dependencies unchanged.
                    from functions_ui_mode import validate_ui_setting

                    try:
                        validate_ui_setting("preferredUiMode", settings_to_update["preferredUiMode"])
                    except ValueError:
                        return jsonify({"error": "Choose a valid interface option."}), 400

                if "orchestrationApprovalMode" in settings_to_update:
                    approval_mode = settings_to_update["orchestrationApprovalMode"]
                    if not isinstance(approval_mode, str) or approval_mode not in APPROVAL_MODES:
                        return jsonify({"error": "Invalid orchestration approval mode"}), 400

                # The Orchestrate model choice: Auto, or one pinned catalog selection key. The
                # key only picks an option in the user's own picker; every request still
                # authorizes the model it names, so this validates shape, not access.
                if "orchestrationModelRouting" in settings_to_update:
                    model_routing = settings_to_update["orchestrationModelRouting"]
                    if not isinstance(model_routing, str) or model_routing not in ("auto", "manual"):
                        return jsonify({"error": "Invalid orchestration model routing"}), 400

                if "orchestrationPreferredModelId" in settings_to_update:
                    pinned_model = settings_to_update["orchestrationPreferredModelId"]
                    pinned_model = pinned_model.strip() if isinstance(pinned_model, str) else ""
                    if not pinned_model or len(pinned_model) > 512 or not pinned_model.isprintable():
                        return jsonify({"error": "Invalid orchestration model"}), 400
                    settings_to_update["orchestrationPreferredModelId"] = pinned_model

                if "orchestrationStartMode" in settings_to_update:
                    start_mode = settings_to_update["orchestrationStartMode"]
                    if not isinstance(start_mode, str) or start_mode not in ("orchestrate", "chat", "last"):
                        return jsonify({"error": "Invalid orchestration start mode"}), 400

                if "orchestrationLastMode" in settings_to_update:
                    last_mode = settings_to_update["orchestrationLastMode"]
                    if not isinstance(last_mode, str) or last_mode not in ("orchestrate", "chat"):
                        return jsonify({"error": "Invalid orchestration last mode"}), 400

                if "sidebarToggleStyle" in settings_to_update:
                    sidebar_toggle_style = str(settings_to_update.get("sidebarToggleStyle") or "large").strip().lower()
                    if sidebar_toggle_style not in {"large", "compact"}:
                        return jsonify({"error": "Invalid sidebar toggle style"}), 400
                    settings_to_update["sidebarToggleStyle"] = sidebar_toggle_style

                if "fontSizePreference" in settings_to_update:
                    font_size_preference = str(
                        settings_to_update.get("fontSizePreference") or ""
                    ).strip().lower()
                    if font_size_preference not in FONT_SIZE_PREFERENCES:
                        return jsonify({"error": "Invalid font size preference"}), 400
                    settings_to_update["fontSizePreference"] = font_size_preference

                if "conversationContentsDrawerEnabled" in settings_to_update:
                    if not isinstance(settings_to_update["conversationContentsDrawerEnabled"], bool):
                        return jsonify({"error": "Invalid conversation contents drawer preference"}), 400

                for follow_through_key in ("suggestedFollowUpsEnabled", "memorySuggestionsEnabled"):
                    if follow_through_key in settings_to_update and not isinstance(
                        settings_to_update[follow_through_key], bool
                    ):
                        return jsonify({"error": f"Invalid {follow_through_key} preference"}), 400

                # Default diagram and chart colours end up in inline styles and in mermaid's
                # theme configuration in the browser, so they are normalized to a single
                # accepted colour form here rather than being stored as sent.
                for style_key in ("v2MermaidStyle", "v2ChartStyle"):
                    if style_key not in settings_to_update:
                        continue
                    try:
                        settings_to_update[style_key] = sanitize_visual_style(
                            settings_to_update[style_key]
                        )
                    except VisualStyleError as style_error:
                        return jsonify({"error": f"Invalid {style_key}: {style_error}"}), 400

                # Custom colors end up in a stylesheet in the browser, so they are reduced to
                # the fixed set of #RRGGBB tokens, and refused outright when an administrator
                # has turned custom color modes off.
                if "v2ColorMode" in settings_to_update or "v2CustomColorMode" in settings_to_update:
                    app_settings = get_settings() or {}
                    custom_allowed = app_settings.get("allow_user_custom_color_modes", True) is not False
                    try:
                        if "v2ColorMode" in settings_to_update:
                            color_mode = normalize_color_mode(settings_to_update["v2ColorMode"])
                            if color_mode == "custom" and not custom_allowed:
                                raise ColorSchemeError("Custom color modes are turned off.")
                            settings_to_update["v2ColorMode"] = color_mode
                        if "v2CustomColorMode" in settings_to_update:
                            if settings_to_update["v2CustomColorMode"] is not None and not custom_allowed:
                                raise ColorSchemeError("Custom color modes are turned off.")
                            settings_to_update["v2CustomColorMode"] = normalize_custom_color_mode(
                                settings_to_update["v2CustomColorMode"],
                                require_readable=app_settings.get(
                                    "require_readable_custom_colors", True
                                ) is not False,
                            )
                    except ColorSchemeError as color_error:
                        return jsonify({"error": f"Invalid color mode: {color_error}"}), 400

                for boolean_key in (
                    "chatCompletionAudioEnabled",
                    "chatCompletionAudioMuted",
                ):
                    if (
                        boolean_key in settings_to_update
                        and not isinstance(settings_to_update[boolean_key], bool)
                    ):
                        return jsonify({"error": f"Invalid {boolean_key} preference"}), 400

                if "chatCompletionAudioSound" in settings_to_update:
                    selected_sound = str(
                        settings_to_update.get("chatCompletionAudioSound") or ""
                    ).strip().lower()
                    if selected_sound not in CHAT_COMPLETION_AUDIO_SOUND_IDS:
                        return jsonify({"error": "Invalid completion audio sound"}), 400
                    settings_to_update["chatCompletionAudioSound"] = selected_sound

                if "ttsQuality" in settings_to_update:
                    tts_quality = str(settings_to_update.get("ttsQuality") or "").strip().lower()
                    if tts_quality not in ("hd", "sd"):
                        return jsonify({"error": "Invalid ttsQuality preference"}), 400
                    settings_to_update["ttsQuality"] = tts_quality

                if "chatCompletionAudioVolume" in settings_to_update:
                    volume = settings_to_update.get("chatCompletionAudioVolume")
                    if isinstance(volume, bool):
                        return jsonify({"error": "Invalid completion audio volume"}), 400
                    try:
                        volume = int(volume)
                    except (TypeError, ValueError):
                        return jsonify({"error": "Invalid completion audio volume"}), 400
                    if volume < 1 or volume > 10:
                        return jsonify({"error": "Completion audio volume must be between 1 and 10"}), 400
                    settings_to_update["chatCompletionAudioVolume"] = volume

                if "showTutorialButtons" in settings_to_update:
                    if not isinstance(settings_to_update["showTutorialButtons"], bool):
                        return jsonify({"error": "Invalid tutorial button preference"}), 400

                # Per-tutorial visibility from the new interface, { tutorialId: bool }. Only
                # the tutorials the application ships are accepted, so the map cannot grow
                # without bound or carry arbitrary keys into the settings document.
                if "tutorialVisibility" in settings_to_update:
                    tutorial_visibility = settings_to_update["tutorialVisibility"]
                    if not isinstance(tutorial_visibility, dict):
                        return jsonify({"error": "Invalid tutorial visibility"}), 400
                    for tutorial_id, visible in tutorial_visibility.items():
                        if tutorial_id not in TUTORIAL_IDS or not isinstance(visible, bool):
                            return jsonify({"error": "Invalid tutorial visibility"}), 400
                    settings_to_update["tutorialVisibility"] = dict(tutorial_visibility)

                if "desktopNotificationsEnabled" in settings_to_update:
                    if not isinstance(settings_to_update["desktopNotificationsEnabled"], bool):
                        return jsonify({"error": "Invalid desktop notification preference"}), 400

                if AI_NOTICE_USER_SETTINGS_KEY in settings_to_update:
                    try:
                        settings_to_update[AI_NOTICE_USER_SETTINGS_KEY] = (
                            build_ai_notice_dismissal_record(
                                settings_to_update[AI_NOTICE_USER_SETTINGS_KEY]
                            )
                        )
                    except ValueError:
                        return jsonify({"error": "Invalid AI notice dismissal"}), 400

                if "sidebarMenuState" in settings_to_update:
                    sidebar_menu_state = settings_to_update.get("sidebarMenuState")
                    allowed_sidebar_menu_keys = {
                        "workspaces", "support", "externalLinks", "adminSettings",
                        "controlCenter", "conversations"
                    }
                    if not isinstance(sidebar_menu_state, dict):
                        return jsonify({"error": "Invalid sidebar menu state"}), 400

                    normalized_sidebar_menu_state = {}
                    for key, value in sidebar_menu_state.items():
                        if key not in allowed_sidebar_menu_keys:
                            continue
                        if isinstance(value, bool):
                            normalized_sidebar_menu_state[key] = value
                        elif isinstance(value, str) and value.strip().lower() in {"true", "false"}:
                            normalized_sidebar_menu_state[key] = value.strip().lower() == "true"

                    settings_to_update["sidebarMenuState"] = normalized_sidebar_menu_state

                if LATEST_FEATURES_HIDDEN_VERSION_SETTING in settings_to_update:
                    hidden_version = normalize_latest_features_hidden_version(
                        settings_to_update.get(LATEST_FEATURES_HIDDEN_VERSION_SETTING)
                    )
                    if hidden_version is not None and hidden_version != VERSION:
                        return jsonify({"error": "Invalid Latest Features hidden version"}), 400
                    settings_to_update[LATEST_FEATURES_HIDDEN_VERSION_SETTING] = hidden_version

                if "plugins" in settings_to_update:
                    # Action storage is only needed for imports, not settings/profile bootstrap.
                    from functions_personal_actions import prepare_legacy_personal_actions_update

                    prepared_actions = prepare_legacy_personal_actions_update(
                        user_id, settings_to_update["plugins"]
                    )
                    if prepared_actions["has_imports"] and not get_settings().get("allow_user_plugins", False):
                        return jsonify({"error": "Personal action imports are disabled."}), 403
                    if prepared_actions["changed"]:
                        settings_to_update["plugins"] = prepared_actions["plugins"]
                    else:
                        settings_to_update.pop("plugins")

                knowledge_graph_change = None
                requested_knowledge_graph = {
                    name: value for name, value in settings_to_update.items()
                    if name == "knowledge_graph_enabled" or name.startswith("knowledge_graph_include_")
                }
                if requested_knowledge_graph:
                    # Loaded at request time to keep the route's bootstrap dependencies unchanged.
                    from functions_knowledge_graph_settings import (
                        get_personal_knowledge_graph_settings,
                        is_knowledge_graph_allowed_for_scope,
                    )

                    if not all(isinstance(value, bool) for value in requested_knowledge_graph.values()):
                        return jsonify({"error": "Invalid knowledge graph preference"}), 400
                    # Turning it off is always allowed, so a user is never stuck with it on.
                    if requested_knowledge_graph.get("knowledge_graph_enabled") and not is_knowledge_graph_allowed_for_scope("personal", user_id):
                        return jsonify({
                            "error": "An administrator hasn't turned on the knowledge graph for your personal workspace."
                        }), 403
                    stored_settings = get_user_settings(user_id).get("settings") or {}
                    knowledge_graph_change = (
                        get_personal_knowledge_graph_settings(stored_settings),
                        get_personal_knowledge_graph_settings({**stored_settings, **requested_knowledge_graph}),
                    )

                active_group_updated = False
                active_public_workspace_updated = False

                if "activeGroupOid" in settings_to_update:
                    requested_active_group = str(settings_to_update.pop("activeGroupOid") or "").strip()
                    if requested_active_group:
                        try:
                            update_active_group_for_user(requested_active_group, user_id=user_id)
                            active_group_updated = True
                        except LookupError:
                            return jsonify({"error": "Group not found"}), 404
                        except PermissionError:
                            return jsonify({"error": "You are not a member of this group"}), 403
                    else:
                        settings_to_update["activeGroupOid"] = requested_active_group

                if "activePublicWorkspaceOid" in settings_to_update:
                    requested_active_public_workspace = str(
                        settings_to_update.pop("activePublicWorkspaceOid") or ""
                    ).strip()
                    if requested_active_public_workspace:
                        try:
                            update_active_public_workspace_for_user(
                                user_id,
                                requested_active_public_workspace,
                            )
                            active_public_workspace_updated = True
                        except LookupError:
                            return jsonify({"error": "Workspace not found"}), 404
                    else:
                        settings_to_update["activePublicWorkspaceOid"] = requested_active_public_workspace

                # Call the updated function - it handles merging and timestamp
                success = True
                if settings_to_update:
                    success = update_user_settings(user_id, settings_to_update)
                elif active_group_updated or active_public_workspace_updated:
                    success = True

                if success:
                    if knowledge_graph_change and knowledge_graph_change[0] != knowledge_graph_change[1]:
                        from functions_activity_logging import log_knowledge_graph_settings_change
                        from functions_knowledge_graph_queue import (
                            notify_scope_disabled,
                            notify_scope_enabled,
                            notify_sources_changed,
                        )

                        log_knowledge_graph_settings_change(user_id, "personal", user_id, *knowledge_graph_change)
                        if knowledge_graph_change[1]["enabled"] and not knowledge_graph_change[0]["enabled"]:
                            notify_scope_enabled("personal", user_id, user_id)
                        elif knowledge_graph_change[0]["enabled"] and not knowledge_graph_change[1]["enabled"]:
                            notify_scope_disabled("personal", user_id, user_id)
                        else:
                            notify_sources_changed("personal", user_id, user_id)
                    return jsonify({"message": "User settings updated successfully"}), 200
                else:
                    # update_user_settings should ideally log the specific error
                    return jsonify({"error": "Failed to update settings"}), 500

            except (McpConfigurationError, LegacyActionConflictError) as exc:
                log_event(
                    "Rejected legacy action settings update",
                    extra={"user_id": user_id, "error_type": exc.code},
                    level=logging.WARNING,
                )
                status = 409 if isinstance(exc, LegacyActionConflictError) else 400
                return jsonify({"error": exc.public_message, "error_type": exc.code}), status
            except PermissionError:
                log_event("User settings update denied", extra={"user_id": user_id}, level=logging.WARNING)
                return jsonify({"error": "You are not authorized to import or change these actions."}), 403
            except ValueError:
                log_event("Invalid user settings update", extra={"user_id": user_id}, level=logging.WARNING)
                return jsonify({"error": "Invalid action configuration."}), 400
            except Exception as e:
                log_event(
                    "Failed to update user settings",
                    extra={"user_id": user_id, "error_type": type(e).__name__},
                    level=logging.ERROR,
                )
                return jsonify({"error": "Internal server error processing request"}), 500


        try:
            user_settings_data = get_user_settings(user_id)
            public_user_settings = sanitize_settings_for_user(user_settings_data)
            stored_settings = user_settings_data.get("settings", {})
            if "plugins" in stored_settings:
                stored_plugins = stored_settings["plugins"]
                if stored_plugins is None:
                    stored_plugins = []
                public_user_settings["settings"]["plugins"] = [
                    legacy_action_management_view(snapshot)
                    for snapshot in legacy_action_snapshots(user_id, stored_plugins)
                ]
            return jsonify(public_user_settings), 200
        except Exception as e:
            log_event(
                "Failed to retrieve user settings",
                extra={"user_id": user_id, "error_type": type(e).__name__},
                level=logging.ERROR,
            )
            return jsonify({"error": "Failed to retrieve user settings"}), 500

    @bp.route('/api/user/profile-image/<user_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def get_user_profile_image_api(user_id):
        """
        Get profile image for a specific user by user_id (oid).
        Returns only the profile image data to protect user privacy.
        """
        try:
            _, normalized_user_id, user_doc = _read_authorized_user_profile_document(user_id)
            
            # Extract profile image from settings
            profile_image = user_doc.get("settings", {}).get("profileImage", None)
            
            return jsonify({
                "user_id": normalized_user_id,
                "profile_image": profile_image
            }), 200
        except (LookupError, PermissionError, exceptions.CosmosResourceNotFoundError):
            return jsonify({
                'error': 'User not found or access denied',
                'profile_image': None,
            }), 404
        except Exception as ex:
            log_event(
                '[USER_PROFILE] Failed to load profile image',
                extra={
                    'target_user_id': _normalize_user_lookup_id(user_id),
                    'error_type': type(ex).__name__,
                },
                level=logging.ERROR,
                exceptionTraceback=True,
            )
            return jsonify({'error': 'Failed to retrieve profile image', 'profile_image': None}), 500
