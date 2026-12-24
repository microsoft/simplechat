# route_backend_conversation_access.py
"""Read a conversation through an approved grant, or a legal workspace's copy of one.

- ``GET /api/workspaces/<scope_type>/<scope_id>/conversation-access/grants`` lists the caller's own
  grants in the workspace that still work.
- ``GET /api/workspaces/<scope_type>/<scope_id>/conversation-access/conversations/<conversation_id>``
  returns one conversation.

Only group workspaces have this. In a legal workspace with case reading on, its Owner and Admins need
no grant for what ``functions_case_reading`` opens. Every read goes through ``resolve_conversation_content_access`` and
is written to the activity log before it is returned; a read that can't be recorded is refused. A
reader who has not accepted the group's current agreement is refused as everywhere else.
There is no route here, and must be none, that changes a conversation.
"""

import logging

from flask import jsonify, session

from functions_activity_logging import log_conversation_access_event
from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_case_reading import read_case_conversation
from functions_conversation_access import (
    BASIS_CASE,
    ConversationAccessError,
    ConversationAccessUnavailableError,
    list_reader_grants,
    resolve_conversation_content_access,
)
from functions_conversation_access_view import read_granted_conversation
from functions_workspace_agreement_policy import WorkspaceAgreementError
from swagger_wrapper import swagger_route, get_auth_security


def _answer(read, scope_id):
    try:
        response, status = jsonify(read()), 200
    except WorkspaceAgreementError as error:
        response, status = jsonify(error.payload()), error.status_code
    except ConversationAccessError as error:
        response, status = jsonify({'error': error.public_message, 'code': error.code}), error.status_code
    except Exception as error:
        log_event(
            '[CONVERSATION_ACCESS] A conversation could not be read through a grant.',
            extra={'group_id': scope_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        unavailable = ConversationAccessUnavailableError()
        response, status = jsonify({'error': unavailable.public_message, 'code': unavailable.code}), 503
    response.headers['Cache-Control'] = 'no-store'
    return response, status


def _read_conversation(scope_type, scope_id, conversation_id):
    user_id = get_current_user_id()
    access = resolve_conversation_content_access(user_id, scope_type, scope_id, conversation_id)
    by_case = access['basis'] == BASIS_CASE
    payload = read_case_conversation(access) if by_case else read_granted_conversation(access)
    user = session.get('user', {})
    grant = access['grant'] or {}
    if not log_conversation_access_event(
        'conversation_content_viewed', user_id=user_id,
        user_email=user.get('preferred_username', user.get('email', '')), group_id=scope_id,
        details={
            'grant_id': grant.get('id'), 'approval_id': grant.get('approval_id'),
            'case_number': grant.get('case_number'),
            'conversation_id': conversation_id, 'conversation_kind': payload['conversation']['kind'],
            'conversation_owner_id': payload['conversation']['owner']['id'],
            'message_count': payload['message_count'] if by_case else len(payload['messages']),
            'content_scope': payload['content_scope'],
            **({'basis': BASIS_CASE, 'closed_turn_count': payload['closed_turn_count']} if by_case else {}),
        },
    ):
        raise ConversationAccessUnavailableError()
    return payload


def register_route_backend_conversation_access(bp):
    """Register the read-only routes for approved access to conversations."""

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-access/grants', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_access_grants(scope_type, scope_id):
        """List the caller's own grants in this workspace that still work."""
        return _answer(
            lambda: {'grants': list_reader_grants(get_current_user_id(), scope_type, scope_id)}, scope_id,
        )

    @bp.route(
        '/api/workspaces/<scope_type>/<scope_id>/conversation-access/conversations/<conversation_id>',
        methods=['GET'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_access_read(scope_type, scope_id, conversation_id):
        """Return one conversation the caller has a grant to read, or a case's copy of it to its Owner or Admin."""
        return _answer(lambda: _read_conversation(scope_type, scope_id, conversation_id), scope_id)
