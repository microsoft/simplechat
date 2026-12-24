# route_backend_follow_ups.py
"""A group's follow-ups: what it is still waiting on or looking for.

- ``GET`` and ``POST /api/groups/<group_id>/follow-ups`` list them and add one;
- ``GET /api/groups/<group_id>/follow-ups/options`` returns the tags and people a form can offer;
- ``GET`` and ``PATCH .../follow-ups/<follow_up_id>`` read one with its history and edit it;
- ``POST .../<follow_up_id>/notes``, ``/close`` and ``/reopen`` add a note, close it and open it again.

There is no route that deletes one. Every rule is in ``functions_follow_ups``.
"""

import logging
from functools import wraps

from flask import jsonify, request, session

from functions_activity_logging import log_follow_up_event
from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_follow_ups import (
    FollowUpConflictError, add_follow_up_note, close_follow_up, create_follow_up, follow_up_form_options,
    list_follow_ups, read_follow_up, reopen_follow_up, update_follow_up,
)
from functions_follow_ups_policy import follow_ups_enabled
from functions_legal_hold import LegalHoldRefusal
from functions_settings import get_settings
from functions_workspace_agreement_policy import WorkspaceAgreementError
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


_FILTERS = ('status', 'assigned_to', 'tag', 'search', 'page', 'page_size')
_ERROR_STATUS = (
    (PublicValueError, 400), (PublicPermissionError, 403), (PublicLookupError, 404), (FollowUpConflictError, 409),
)


def _follow_ups_boundary(function):
    """Answer 404 while follow-ups are off, and turn each error into one a person can read."""
    @wraps(function)
    def guarded(group_id, *args, **kwargs):
        try:
            if not follow_ups_enabled(get_settings()):
                return jsonify({'error': 'Not found.'}), 404
            payload, status = function(group_id, *args, **kwargs)
            response = jsonify(payload)
            response.headers['Cache-Control'] = 'no-store'
            return response, status
        except WorkspaceAgreementError as error:
            return jsonify(error.payload()), error.status_code
        except LegalHoldRefusal as error:
            return jsonify({'error': str(error), 'error_code': error.code}), error.status_code
        except PublicError as error:
            status = next((code for kind, code in _ERROR_STATUS if isinstance(error, kind)), 400)
            return jsonify({'error': error.public_message}), status
        except Exception as error:
            log_event(
                '[FOLLOW_UPS] A follow-ups request failed.',
                extra={'group_id': group_id, 'method': request.method, 'error_type': type(error).__name__},
                level=logging.ERROR, exceptionTraceback=True,
            )
            return jsonify({'error': 'Follow-ups could not be read or saved. Try again.'}), 500
    return guarded


def _signed_in_person():
    return {'user_id': get_current_user_id(), 'display_name': (session.get('user') or {}).get('name')}


def _record(event, group_id, result, **details):
    user = session.get('user') or {}
    log_follow_up_event(
        event, group_id=group_id, follow_up_id=result['follow_up']['id'], title=result['follow_up']['title'],
        user_id=get_current_user_id(), user_email=user.get('preferred_username', user.get('email', '')),
        details=details,
    )


def register_route_backend_follow_ups(bp):
    """Register the follow-ups routes."""

    @bp.route('/api/groups/<group_id>/follow-ups', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_group_follow_ups(group_id):
        """List the group's follow-ups. ``assigned_to=me`` lists the reader's own."""
        filters = {name: str(request.args.get(name) or '').strip() for name in _FILTERS}
        return list_follow_ups(get_current_user_id(), group_id, filters), 200

    @bp.route('/api/groups/<group_id>/follow-ups', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_create_group_follow_up(group_id):
        """Add ``{title, detail?, assigned_to?, due_on?, tags?}``."""
        result = create_follow_up(_signed_in_person(), group_id, request.get_json(silent=True))
        _record('created', group_id, result)
        return result, 201

    @bp.route('/api/groups/<group_id>/follow-ups/options', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_group_follow_up_options(group_id):
        """Return the tags and people the form can offer this member."""
        return follow_up_form_options(get_current_user_id(), group_id), 200

    @bp.route('/api/groups/<group_id>/follow-ups/<follow_up_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_group_follow_up(group_id, follow_up_id):
        """Read one follow-up and its history, newest first."""
        return read_follow_up(get_current_user_id(), group_id, follow_up_id, request.args.get('history_limit')), 200

    @bp.route('/api/groups/<group_id>/follow-ups/<follow_up_id>', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_update_group_follow_up(group_id, follow_up_id):
        """Change ``{revision, title?, detail?, assigned_to?, due_on?, tags?}``."""
        result, changed = update_follow_up(
            _signed_in_person(), group_id, follow_up_id, request.get_json(silent=True),
        )
        if changed:
            _record('edited', group_id, result, changed=changed)
        return result, 200

    @bp.route('/api/groups/<group_id>/follow-ups/<follow_up_id>/notes', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_add_group_follow_up_note(group_id, follow_up_id):
        """Add ``{text}`` to the history."""
        return add_follow_up_note(
            _signed_in_person(), group_id, follow_up_id, request.get_json(silent=True),
        ), 201

    @bp.route('/api/groups/<group_id>/follow-ups/<follow_up_id>/close', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_close_group_follow_up(group_id, follow_up_id):
        """Close it with ``{revision, reason, note?}``."""
        result = close_follow_up(_signed_in_person(), group_id, follow_up_id, request.get_json(silent=True))
        _record('closed', group_id, result, reason=result['follow_up']['closed_reason'])
        return result, 200

    @bp.route('/api/groups/<group_id>/follow-ups/<follow_up_id>/reopen', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_follow_ups_boundary
    def api_reopen_group_follow_up(group_id, follow_up_id):
        """Open it again with ``{revision}``."""
        result = reopen_follow_up(_signed_in_person(), group_id, follow_up_id, request.get_json(silent=True))
        _record('reopened', group_id, result)
        return result, 200
