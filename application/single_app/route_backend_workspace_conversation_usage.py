# route_backend_workspace_conversation_usage.py
"""List the conversations that used a workspace's documents.

- ``GET /api/workspaces/<scope_type>/<scope_id>/conversation-usage`` is for the workspace: the
  person themselves (personal), the group's Owner and Admins, or the public workspace's Owner and
  Admins. Each kind of workspace has its own visibility setting.
- ``GET /api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage`` is for
  Control Center administrators and needs only the index setting.

Both return metadata only: who, when, and which documents, never what was said.

- ``GET`` and ``POST /api/v2/admin/conversation-usage/backfill`` show the progress of adding past
  conversations and ask for all history to be read again. They need the Admin role.
"""

import logging
import re

from flask import jsonify, request, session

from functions_activity_logging import log_general_admin_action
from functions_appinsights import log_event
from functions_authentication import (
    admin_required, control_center_required, get_current_user_id, login_required, user_required,
)
from functions_group import assert_group_role
from functions_public_workspaces import find_public_workspace_by_id, get_user_role_in_public_workspace
from functions_settings import get_settings
from functions_workspace_conversation_usage import (
    USAGE_INDEX_ENABLED_SETTING,
    USAGE_SCOPE_TYPES,
    USAGE_STATES,
    USAGE_VISIBILITY_SETTINGS,
    list_workspace_conversation_usage,
)
from functions_workspace_conversation_usage_backfill import get_usage_backfill_status, request_usage_backfill
from swagger_wrapper import swagger_route, get_auth_security


CONVERSATION_USAGE_ROLES = ('Owner', 'Admin')
_FILTERS = ('page', 'page_size', 'user_id', 'document_id', 'state', 'search', 'date_from', 'date_to')
_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')


def _assert_workspace_reader(user_id, scope_type, scope_id):
    if scope_type == 'personal':
        if scope_id != user_id:
            raise PermissionError('A personal workspace is only visible to its owner.')
        return
    if scope_type == 'group':
        assert_group_role(user_id, scope_id, allowed_roles=CONVERSATION_USAGE_ROLES)
        return
    workspace = find_public_workspace_by_id(scope_id)
    if not workspace:
        raise LookupError('Public workspace not found.')
    if get_user_role_in_public_workspace(workspace, user_id) not in CONVERSATION_USAGE_ROLES:
        raise PermissionError('Only the Owner and Admins can list conversations.')


def _usage_response(scope_type, scope_id):
    filters = {name: str(request.args.get(name) or '').strip()[:200] for name in _FILTERS}
    if filters['state'] and filters['state'] not in USAGE_STATES:
        return jsonify({'error': 'Unknown conversation state.'}), 400
    if any(filters[name] and not _DATE.fullmatch(filters[name]) for name in ('date_from', 'date_to')):
        return jsonify({'error': 'Dates must be written as YYYY-MM-DD.'}), 400
    try:
        response = jsonify(list_workspace_conversation_usage(scope_type, scope_id, filters))
    except Exception as error:
        log_event(
            '[WORKSPACE_CONVERSATION_USAGE] The conversation list could not be read.',
            extra={'scope_type': scope_type, 'scope_id': scope_id, 'error_type': type(error).__name__},
            level=logging.ERROR,
            exceptionTraceback=True,
        )
        return jsonify({'error': 'The conversation list could not be read.'}), 500
    response.headers['Cache-Control'] = 'no-store'
    return response, 200


def register_route_backend_workspace_conversation_usage(bp):
    """Register the workspace and Control Center conversation usage routes."""

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-usage', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_usage(scope_type, scope_id):
        """List the conversations that used this workspace, for the people who run it."""
        settings = get_settings()
        if (
            scope_type not in USAGE_SCOPE_TYPES
            or settings.get(USAGE_INDEX_ENABLED_SETTING) is not True
            or settings.get(USAGE_VISIBILITY_SETTINGS[scope_type]) is not True
        ):
            return jsonify({'error': 'Not found.'}), 404
        try:
            _assert_workspace_reader(get_current_user_id(), scope_type, scope_id)
        except LookupError:
            return jsonify({'error': 'Workspace not found.'}), 404
        except PermissionError:
            return jsonify({'error': 'You do not have access to this list.'}), 403
        return _usage_response(scope_type, scope_id)

    @bp.route('/api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_workspace_conversation_usage(scope_type, scope_id):
        """List the conversations that used any workspace, for Control Center administrators."""
        if scope_type not in USAGE_SCOPE_TYPES or get_settings().get(USAGE_INDEX_ENABLED_SETTING) is not True:
            return jsonify({'error': 'Not found.'}), 404
        return _usage_response(scope_type, scope_id)

    def _backfill_response(action):
        """Run one backfill call for administrators, without showing a storage error."""
        if get_settings().get(USAGE_INDEX_ENABLED_SETTING) is not True:
            return jsonify({'error': 'Not found.'}), 404
        try:
            action()
            response = jsonify(get_usage_backfill_status())
        except Exception as error:
            log_event(
                '[WORKSPACE_CONVERSATION_USAGE] The backfill could not be read or requested.',
                extra={'error_type': type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
            )
            return jsonify({'error': 'The backfill status could not be read.'}), 500
        response.headers['Cache-Control'] = 'no-store'
        return response, 200

    @bp.route('/api/v2/admin/conversation-usage/backfill', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def api_v2_admin_conversation_usage_backfill():
        """Show how far adding past conversations has got."""
        return _backfill_response(lambda: None)

    @bp.route('/api/v2/admin/conversation-usage/backfill', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def api_v2_admin_request_conversation_usage_backfill():
        """Ask for all history to be read again. The background task picks it up."""
        def request_backfill():
            request_usage_backfill()
            user = session.get('user', {})
            log_general_admin_action(
                admin_user_id=get_current_user_id() or 'unknown',
                admin_email=user.get('preferred_username', user.get('email', 'unknown')),
                action='conversation_usage_backfill_requested',
                description='Asked for past conversations to be added to the workspace conversation list.',
            )
        return _backfill_response(request_backfill)
