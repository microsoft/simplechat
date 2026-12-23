# route_backend_legal_hold.py
"""Read and place a group's legal hold, and ask for its release.

- ``/api/groups/<group_id>/legal-hold`` is for the group's Owner and Admins.
- ``/api/v2/control-center/groups/<group_id>/legal-hold`` is for Control Center administrators.

One person can place a hold. ``.../legal-hold/release-request`` only asks: a different person
approves it through the approvals API, which releases the hold. A legal workspace's hold can't be
released, so asking is refused and ``release_possible`` is false.

``.../legal-hold/item-delete-request`` asks to delete one held item the same way. The hold stays.

``.../legal-hold/history`` lists the group's holds and every request about them, newest first.
"""

import logging

from flask import jsonify, request, session

from functions_activity_logging import log_legal_hold_placed
from functions_appinsights import log_event
from functions_approvals import (
    TYPE_DELETE_HELD_ITEM, TYPE_RELEASE_LEGAL_HOLD, create_approval_request, find_pending_group_request,
    list_group_requests,
)
from functions_authentication import (
    control_center_required, get_current_user_id, login_required, user_required,
)
from functions_group import assert_group_role, find_group_by_id
from functions_held_item_delete import describe_held_item
from functions_legal_hold import (
    LegalHoldConflictError, LegalHoldRefusal, active_hold, assert_hold_releasable, hold_can_be_released,
    legal_hold_enabled, place_legal_hold, validate_release_reason,
)
from functions_settings import get_settings
from functions_workspace_conversation_usage_backfill import get_usage_backfill_status
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


LEGAL_HOLD_ROLES = ('Owner', 'Admin')
HISTORY_LIMIT = 100
# What a stored request status means to someone reading the history. An approved request that was
# not carried out is still 'approved' or 'failed', and nothing was released or deleted.
HISTORY_STATUS = {'pending': 'waiting', 'executed': 'done', 'denied': 'denied', 'auto_denied': 'expired'}


def _pending_release(group_id, hold):
    """The pending request to release this hold, or None."""
    request_item = find_pending_group_request(group_id, TYPE_RELEASE_LEGAL_HOLD) if hold else None
    if not request_item or (request_item.get('metadata') or {}).get('hold_placed_at') != hold.get('placed_at'):
        return None
    return {
        'id': request_item['id'], 'reason': request_item.get('reason'),
        'requested_by': request_item.get('requester_name') or request_item.get('requester_email'),
        'created_at': request_item.get('created_at'), 'expires_at': request_item.get('expires_at'),
    }


def _hold_payload(group_id, group):
    hold = active_hold(group)
    # Until past conversations have been read once, the index does not know all of them.
    return {
        'hold': hold,
        'release_possible': hold_can_be_released(group),
        'release_request': _pending_release(group_id, hold),
        'past_conversations_read': bool(get_usage_backfill_status().get('full_completed_at')),
    }


def _person(person):
    person = person if isinstance(person, dict) else {}
    return person.get('display_name') or person.get('email') or ''


def _hold_history(group_id, group):
    """The group's holds and every request about them, newest first, and whether older ones are left out."""
    lifecycle = group.get('lifecycle') if isinstance(group.get('lifecycle'), dict) else {}
    past = lifecycle.get('hold_history')
    holds = [*(past if isinstance(past, list) else []), active_hold(group)]
    entries = [{
        'id': f"placed-{hold.get('placed_at')}", 'kind': 'placed', 'status': 'done', 'at': hold.get('placed_at'),
        'by': _person(hold.get('placed_by')), 'reason': hold.get('reason') or '',
        'case_number': hold.get('case_number') or '',
    } for hold in holds if isinstance(hold, dict)]
    requests = list_group_requests(
        group_id, [TYPE_RELEASE_LEGAL_HOLD, TYPE_DELETE_HELD_ITEM], HISTORY_LIMIT + 1,
    )
    for item in requests[:HISTORY_LIMIT]:
        metadata = item.get('metadata') or {}
        status = HISTORY_STATUS.get(item.get('status'), 'failed')
        entry = {
            'id': item['id'], 'status': status,
            'kind': 'release' if item.get('request_type') == TYPE_RELEASE_LEGAL_HOLD else 'delete',
            'at': item.get('executed_at') or item.get('approved_at') or item.get('created_at'),
            'by': item.get('requester_name') or item.get('requester_email') or '',
            'reason': item.get('reason') or '', 'case_number': metadata.get('case_number') or '',
            'expires_at': item.get('expires_at') if status == 'waiting' else None,
            'decided_by': '' if status in ('waiting', 'expired') else (
                item.get('approved_by_name') or item.get('approved_by_email') or ''),
        }
        if entry['kind'] == 'delete':
            entry.update(item_type=metadata.get('item_type'), item_title=metadata.get('item_title') or '')
        entries.append(entry)
    # Holds are stored with a UTC offset and requests without one, so compare to the second.
    entries.sort(key=lambda entry: str(entry['at'] or '')[:19], reverse=True)
    return {'history': entries, 'older_left_out': len(requests) > HISTORY_LIMIT}


def _read_history(group_id, **_viewer):
    group = find_group_by_id(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    return jsonify(_hold_history(group_id, group))


def _ask_to_release(group_id, *, user_id, email, name):
    body = request.get_json(silent=True)
    reason = validate_release_reason(body.get('reason') if isinstance(body, dict) else None)
    group = find_group_by_id(group_id)
    if not group:
        raise PublicLookupError('Group not found.')
    hold = assert_hold_releasable(group)
    if _pending_release(group_id, hold):
        raise LegalHoldConflictError('Someone already asked to release this hold.')
    create_approval_request(
        request_type=TYPE_RELEASE_LEGAL_HOLD, group_id=group_id, requester_id=user_id,
        requester_email=email, requester_name=name or email, reason=reason,
        metadata={'hold_placed_at': hold['placed_at'], 'case_number': hold.get('case_number', '')},
    )
    return jsonify(_hold_payload(group_id, group)), 201


def _ask_to_delete_item(group_id, *, user_id, email, name):
    body = request.get_json(silent=True)
    body = body if isinstance(body, dict) else {}
    reason = validate_release_reason(body.get('reason'))
    item = describe_held_item(group_id, body.get('item_type'), body.get('item_id'))
    if find_pending_group_request(
        group_id, TYPE_DELETE_HELD_ITEM, item_type=item['item_type'], item_id=item['item_id'],
        item_state=item['item_state'], hold_placed_at=item['hold_placed_at'],
    ):
        raise LegalHoldConflictError('Someone already asked to delete this item.')
    created = create_approval_request(
        request_type=TYPE_DELETE_HELD_ITEM, group_id=group_id, requester_id=user_id,
        requester_email=email, requester_name=name or email, reason=reason, metadata=item,
    )
    return jsonify({'delete_request': {
        'id': created['id'], 'item_type': item['item_type'], 'item_id': item['item_id'],
        'item_title': item['item_title'], 'expires_at': created['expires_at'],
    }}), 201


def _legal_hold_response(group_id, *, from_control_center, ask=None):
    user = session.get('user', {})
    user_id = get_current_user_id()
    try:
        if not legal_hold_enabled(get_settings()):
            return jsonify({'error': 'Legal hold is not turned on.'}), 403
        if not from_control_center:
            assert_group_role(user_id, group_id, allowed_roles=LEGAL_HOLD_ROLES)
        email = user.get('preferred_username', user.get('email', ''))
        if ask:
            return ask(group_id, user_id=user_id, email=email, name=user.get('name', ''))
        if request.method == 'GET':
            group = find_group_by_id(group_id)
            if not group:
                return jsonify({'error': 'Group not found.'}), 404
            return jsonify(_hold_payload(group_id, group))
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({'error': 'Enter a reason for the hold.'}), 400
        group = find_group_by_id(group_id) or {}
        hold = place_legal_hold(
            group_id, user_id=user_id, user_email=email, user_name=user.get('name', ''),
            reason=body.get('reason'), case_number=body.get('case_number'),
        )
        log_legal_hold_placed(
            group_id=group_id, user_id=user_id, user_email=email, reason=hold['reason'],
            case_number=hold['case_number'], from_control_center=from_control_center,
        )
        return jsonify(_hold_payload(group_id, {**group, 'lifecycle': {'hold': hold}})), 201
    except LegalHoldRefusal as error:
        return jsonify({'error': str(error), 'code': error.code}), error.status_code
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

    @bp.route('/api/groups/<group_id>/legal-hold/history', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_legal_hold_history(group_id):
        return _legal_hold_response(group_id, from_control_center=False, ask=_read_history)

    @bp.route('/api/groups/<group_id>/legal-hold/release-request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_legal_hold_release_request(group_id):
        return _legal_hold_response(group_id, from_control_center=False, ask=_ask_to_release)

    @bp.route('/api/groups/<group_id>/legal-hold/item-delete-request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_legal_hold_item_delete_request(group_id):
        return _legal_hold_response(group_id, from_control_center=False, ask=_ask_to_delete_item)

    @bp.route('/api/v2/control-center/groups/<group_id>/legal-hold', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_legal_hold(group_id):
        return _legal_hold_response(group_id, from_control_center=True)

    @bp.route('/api/v2/control-center/groups/<group_id>/legal-hold/history', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_legal_hold_history(group_id):
        return _legal_hold_response(group_id, from_control_center=True, ask=_read_history)

    @bp.route('/api/v2/control-center/groups/<group_id>/legal-hold/release-request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_legal_hold_release_request(group_id):
        return _legal_hold_response(group_id, from_control_center=True, ask=_ask_to_release)

    @bp.route('/api/v2/control-center/groups/<group_id>/legal-hold/item-delete-request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_legal_hold_item_delete_request(group_id):
        return _legal_hold_response(group_id, from_control_center=True, ask=_ask_to_delete_item)
