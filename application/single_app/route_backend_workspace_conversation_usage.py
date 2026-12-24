# route_backend_workspace_conversation_usage.py
"""List the conversations that used a workspace's documents.

- ``GET /api/workspaces/<scope_type>/<scope_id>/conversation-usage`` is for the workspace: the
  person themselves (personal), the group's Owner and Admins, or the public workspace's Owner and
  Admins. Each kind of workspace has its own visibility setting. A legal workspace whose Owner and
  Admins can read its case record has the list without that setting, and then without titles: a
  title is made from what was said, and not every conversation opens.
- ``GET /api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage`` is for
  Control Center administrators and needs only the index setting.

Both return metadata only: who, when, and which documents, never what was said. Each has an
``/export.csv`` beside it that takes the same filters. Every view and export is written to the
activity log first, and is refused when that record can't be saved.

- ``GET`` and ``POST /api/v2/admin/conversation-usage/backfill`` show the progress of adding past
  conversations and ask for all history to be read again. They need the Admin role.
"""

import csv
import logging
import re
from io import StringIO
from itertools import chain

from flask import Response, jsonify, request, session, stream_with_context

from functions_activity_logging import log_conversation_list_access, log_general_admin_action
from functions_appinsights import log_event
from functions_authentication import (
    admin_required, control_center_required, get_current_user_id, login_required, user_required,
)
from functions_case_reading_policy import case_reading_enabled, case_team_may_read
from functions_control_center_activity import activity_csv_cell
from functions_group import assert_group_role, find_group_by_id
from functions_public_workspaces import find_public_workspace_by_id, get_user_role_in_public_workspace
from functions_settings import get_settings
from functions_workspace_conversation_usage import (
    USAGE_EXPORT_MAX_ROWS,
    USAGE_INDEX_ENABLED_SETTING,
    USAGE_SCOPE_TYPES,
    USAGE_STATES,
    iter_workspace_conversation_usage,
    list_workspace_conversation_usage,
    workspace_conversation_list_enabled,
)
from functions_workspace_conversation_usage_backfill import get_usage_backfill_status, request_usage_backfill
from swagger_wrapper import swagger_route, get_auth_security


CONVERSATION_USAGE_ROLES = ('Owner', 'Admin')
_FILTERS = ('page', 'page_size', 'user_id', 'document_id', 'state', 'search', 'date_from', 'date_to')
_DATE = re.compile(r'\d{4}-\d{2}-\d{2}')
_EXPORT_HEADER = (
    'Conversation ID', 'Title', 'State', 'State changed', 'Type', 'User', 'Email', 'User ID',
    'First used', 'Last used', 'Turns', 'Added from history', 'Documents used', 'Document names',
    'Document IDs', 'Other workspaces used',
)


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


def _export_values(row):
    documents = row['documents']
    return (
        row['conversation_id'], row['conversation_title'], row['conversation_state'],
        row['state_changed_at'], row['conversation_kind'], row['user']['display_name'],
        row['user']['email'], row['user']['id'], row['first_used_at'], row['last_used_at'],
        # A past conversation's turns were not counted, so its cell is empty rather than zero.
        '' if row['backfilled'] and not row['turn_count'] else row['turn_count'],
        'Yes' if row['backfilled'] else 'No', row['document_count'],
        '; '.join(entry['title'] or entry['file_name'] or entry['document_id'] or '' for entry in documents),
        '; '.join(entry['document_id'] or '' for entry in documents),
        row['other_workspace_count'],
    )


def _export_lines(rows):
    """Stream the rows. A last row says so when the file is not the whole list."""
    output = StringIO()
    writer = csv.writer(output)

    def line(values):
        output.seek(0)
        output.truncate(0)
        writer.writerow([activity_csv_cell(value) for value in values])
        return output.getvalue()

    yield '\ufeff' + line(_EXPORT_HEADER)
    try:
        for count, row in enumerate(rows):
            if count == USAGE_EXPORT_MAX_ROWS:
                yield line((f'Export stopped at {USAGE_EXPORT_MAX_ROWS} conversations. Narrow the filters.',))
                return
            yield line(_export_values(row))
    except Exception as error:
        log_event(
            '[WORKSPACE_CONVERSATION_USAGE] A conversation list export stopped early.',
            extra={'error_type': type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        yield line(('Export incomplete: the rest of the list could not be read. Export it again.',))


def _without_what_was_said(row):
    return {**row, 'conversation_title': '', 'other_workspace_count': None}


def _usage_response(scope_type, scope_id, *, export=False, from_control_center=False, titles=True):
    filters = {name: str(request.args.get(name) or '').strip()[:200] for name in _FILTERS}
    if not titles:
        # A search would tell which titles hold a word.
        filters['search'] = ''
    if filters['state'] and filters['state'] not in USAGE_STATES:
        return jsonify({'error': 'Unknown conversation state.'}), 400
    if any(filters[name] and not _DATE.fullmatch(filters[name]) for name in ('date_from', 'date_to')):
        return jsonify({'error': 'Dates must be written as YYYY-MM-DD.'}), 400
    user = session.get('user', {})
    if not log_conversation_list_access(
        user_id=get_current_user_id(), user_email=user.get('preferred_username', user.get('email', '')),
        scope_type=scope_type, scope_id=scope_id, exported=export,
        from_control_center=from_control_center, filters=filters,
    ):
        return jsonify({'error': 'The list is not available because this access could not be recorded. Try again.'}), 503
    try:
        if export:
            rows = iter_workspace_conversation_usage(scope_type, scope_id, filters)
            rows = rows if titles else map(_without_what_was_said, rows)
            # The first read happens here, so a storage error is an error and not a broken file.
            first = next(rows, None)
            response = Response(
                stream_with_context(_export_lines(chain([first], rows) if first else iter(()))),
                mimetype='text/csv; charset=utf-8',
                headers={'Content-Disposition': 'attachment; filename="workspace-conversations.csv"'},
            )
        else:
            page = list_workspace_conversation_usage(scope_type, scope_id, filters)
            if not titles:
                page = {**page, 'conversations': [_without_what_was_said(row) for row in page['conversations']]}
            response = jsonify({**page, 'titles_shown': titles})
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


def _listed_for_its_case(scope_type, scope_id, settings):
    """Whether this is a legal workspace whose Owner and Admins can read its case record."""
    if scope_type != 'group' or not case_reading_enabled(settings) or settings.get(USAGE_INDEX_ENABLED_SETTING) is not True:
        return False
    return case_team_may_read(find_group_by_id(scope_id), settings)


def _workspace_response(scope_type, scope_id, *, export=False):
    """Answer the people who run a workspace, while an administrator lets them see the list."""
    settings = get_settings()
    listed = workspace_conversation_list_enabled(settings, scope_type)
    if not listed and not _listed_for_its_case(scope_type, scope_id, settings):
        return jsonify({'error': 'Not found.'}), 404
    try:
        _assert_workspace_reader(get_current_user_id(), scope_type, scope_id)
    except LookupError:
        return jsonify({'error': 'Workspace not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'You do not have access to this list.'}), 403
    return _usage_response(scope_type, scope_id, export=export, titles=listed)


def _control_center_response(scope_type, scope_id, *, export=False):
    """Answer a Control Center administrator, whose route decorator has already checked them."""
    if scope_type not in USAGE_SCOPE_TYPES or get_settings().get(USAGE_INDEX_ENABLED_SETTING) is not True:
        return jsonify({'error': 'Not found.'}), 404
    return _usage_response(scope_type, scope_id, export=export, from_control_center=True)


def register_route_backend_workspace_conversation_usage(bp):
    """Register the workspace and Control Center conversation usage routes."""

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-usage', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_usage(scope_type, scope_id):
        """List the conversations that used this workspace, for the people who run it."""
        return _workspace_response(scope_type, scope_id)

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-usage/export.csv', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_usage_export(scope_type, scope_id):
        """Export the conversations that used this workspace, for the people who run it."""
        return _workspace_response(scope_type, scope_id, export=True)

    @bp.route('/api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_workspace_conversation_usage(scope_type, scope_id):
        """List the conversations that used any workspace, for Control Center administrators."""
        return _control_center_response(scope_type, scope_id)

    @bp.route(
        '/api/v2/control-center/workspaces/<scope_type>/<scope_id>/conversation-usage/export.csv', methods=['GET'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_workspace_conversation_usage_export(scope_type, scope_id):
        """Export the conversations that used any workspace, for Control Center administrators."""
        return _control_center_response(scope_type, scope_id, export=True)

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
