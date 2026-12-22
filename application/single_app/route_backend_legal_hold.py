# route_backend_legal_hold.py
"""Read and place a group's legal hold.

- ``/api/groups/<group_id>/legal-hold`` is for the group's Owner and Admins.
- ``/api/v2/control-center/groups/<group_id>/legal-hold`` is for Control Center administrators.

One person can place a hold. Releasing one needs two people and is not offered here.
"""

import logging

from flask import jsonify, request, session

from functions_activity_logging import log_legal_hold_placed
from functions_appinsights import log_event
from functions_authentication import (
    control_center_required, get_current_user_id, login_required, user_required,
)
from functions_group import assert_group_role, find_group_by_id
from functions_legal_hold import (
    LegalHoldConflictError, active_hold, legal_hold_enabled, place_legal_hold,
)
from functions_settings import get_settings
from functions_workspace_conversation_usage_backfill import get_usage_backfill_status
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


LEGAL_HOLD_ROLES = ('Owner', 'Admin')


def _hold_payload(hold):
    # Until past conversations have been read once, the index does not know all of them.
    return {
        'hold': hold,
        'past_conversations_read': bool(get_usage_backfill_status().get('full_completed_at')),
    }


def _legal_hold_response(group_id, *, from_control_center):
    user = session.get('user', {})
    user_id = get_current_user_id()
    try:
        if not legal_hold_enabled(get_settings()):
            return jsonify({'error': 'Legal hold is not turned on.'}), 403
        if not from_control_center:
            assert_group_role(user_id, group_id, allowed_roles=LEGAL_HOLD_ROLES)
        if request.method == 'GET':
            group = find_group_by_id(group_id)
            if not group:
                return jsonify({'error': 'Group not found.'}), 404
            return jsonify(_hold_payload(active_hold(group)))
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'Enter a reason for the hold.'}), 400
        email = user.get('preferred_username', user.get('email', ''))
        hold = place_legal_hold(
            group_id, user_id=user_id, user_email=email, user_name=user.get('name', ''),
            reason=body.get('reason'), case_number=body.get('case_number'),
        )
        log_legal_hold_placed(
            group_id=group_id, user_id=user_id, user_email=email, reason=hold['reason'],
            case_number=hold['case_number'], from_control_center=from_control_center,
        )
        return jsonify(_hold_payload(hold)), 201
    except (PublicValueError, LegalHoldConflictError, PublicPermissionError, PublicLookupError) as error:
        status = {PublicValueError: 400, LegalHoldConflictError: 409, PublicPermissionError: 403}.get(type(error), 404)
        return jsonify({'error': error.public_message}), status
    except LookupError:
        return jsonify({'error': 'Group not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'Only the group\'s Owner and Admins can use legal hold.'}), 403
    except Exception as error:
        log_event(
            '[LEGAL_HOLD] A legal hold request failed.',
            extra={'group_id': group_id, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        return jsonify({'error': 'The legal hold could not be read or saved. Try again.'}), 500


def register_route_backend_legal_hold(bp):
    @bp.route('/api/groups/<group_id>/legal-hold', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_legal_hold(group_id):
        return _legal_hold_response(group_id, from_control_center=False)

    @bp.route('/api/v2/control-center/groups/<group_id>/legal-hold', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_legal_hold(group_id):
        return _legal_hold_response(group_id, from_control_center=True)
