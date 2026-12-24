# route_backend_conversation_access_requests.py
"""Ask to read a group's conversations, see who has access, and end it.

- ``GET /api/workspaces/<scope_type>/<scope_id>/conversation-access`` lists the requests that wait and
  the access given, for the group's Owner and Admins.
- ``POST .../conversation-access/requests`` asks for access. It gives none: a different person
  approves the request through the approvals API. The group's agreement has to be accepted first.
- ``POST .../conversation-access/grants/<grant_id>/end`` ends access. It never needs the agreement.

Reading is in ``route_backend_conversation_access``.
"""

import logging

from flask import jsonify, request, session

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_conversation_access import (
    CONTENT_ACCESS_SCOPE_TYPE, ConversationAccessError, ConversationAccessNotFoundError,
    ConversationAccessUnavailableError,
)
from functions_conversation_access_requests import describe_group_access, end_access, request_access
from functions_workspace_agreement_policy import WorkspaceAgreementError
from public_errors import PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


def _person():
    user = session.get('user', {})
    return {
        'user_id': get_current_user_id(), 'email': user.get('preferred_username', user.get('email', '')),
        'name': user.get('name', ''),
    }


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise PublicValueError('The request could not be read.')
    return body


def _answer(scope_type, scope_id, work, success=200):
    try:
        if scope_type != CONTENT_ACCESS_SCOPE_TYPE:
            raise ConversationAccessNotFoundError()
        response, status = jsonify(work()), success
    except PublicValueError as error:
        response, status = jsonify({'error': error.public_message, 'code': 'invalid_request'}), 400
    except WorkspaceAgreementError as error:
        response, status = jsonify(error.payload()), error.status_code
    except ConversationAccessError as error:
        response, status = jsonify({'error': error.public_message, 'code': error.code}), error.status_code
    except Exception as error:
        log_event(
            '[CONVERSATION_ACCESS] A request about access to conversations failed.',
            extra={'group_id': scope_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        response, status = jsonify({
            'error': 'This could not be read or saved. Try again.', 'code': ConversationAccessUnavailableError.code,
        }), 503
    response.headers['Cache-Control'] = 'no-store'
    return response, status


def register_route_backend_conversation_access_requests(bp):
    """Register the routes that ask for, list and end approved access to conversations."""

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-access', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_access_overview(scope_type, scope_id):
        """List the requests that wait and the access given in this group."""
        return _answer(scope_type, scope_id, lambda: describe_group_access(
            scope_id, get_current_user_id(), session.get('user', {}).get('roles', []),
        ))

    @bp.route('/api/workspaces/<scope_type>/<scope_id>/conversation-access/requests', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_access_request(scope_type, scope_id):
        """Ask to read some of this group's conversations."""
        def ask():
            body = _body()
            return {'request': request_access(
                scope_id, **_person(), coverage=body.get('coverage'), justification=body.get('justification'),
                days=body.get('days'), case_number=body.get('case_number'),
            )}
        return _answer(scope_type, scope_id, ask, success=201)

    @bp.route(
        '/api/workspaces/<scope_type>/<scope_id>/conversation-access/grants/<grant_id>/end', methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_workspace_conversation_access_end(scope_type, scope_id, grant_id):
        """End access now. The reader, the approver, the group's Owner and Admins, and administrators can."""
        return _answer(scope_type, scope_id, lambda: {'grant': end_access(
            scope_id, grant_id, **_person(), user_roles=session.get('user', {}).get('roles', []),
            reason=_body().get('reason'),
        )})
