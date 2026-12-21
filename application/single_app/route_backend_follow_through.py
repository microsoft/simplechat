# route_backend_follow_through.py
"""A person's decisions on the memory changes shown under an answer.

Each assistant message can carry ``metadata.follow_through`` (functions_turn_follow_through):
follow-up questions, and memory changes that were saved or are only suggested. This route
saves a suggestion (as offered or edited), dismisses it, or undoes a saved change.
"""

from flask import jsonify, request

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_turn_follow_through import MemoryDecisionError, decide_memory_change
from swagger_wrapper import get_auth_security, swagger_route

MEMORY_DECISIONS = ('save', 'dismiss', 'undo')
MEMORY_DECISION_MESSAGES = {
    'memory_disabled': 'Saved memory is turned off.',
    'memory_suggestions_off': 'Memory suggestions are turned off.',
    'memory_value_invalid': 'The memory text is not valid.',
    'memory_value_empty': 'The memory text is empty.',
    'memory_value_too_long': 'The memory text is too long.',
    'memory_decision_invalid': 'That choice is not valid.',
    'memory_decision_not_allowed': 'This memory change was already decided.',
    'memory_target_missing': 'The saved memory it changes no longer exists.',
    'memory_change_not_found': 'This memory change was not found.',
    'message_not_found': 'Message not found.',
    'message_changed': 'The message changed. Reload the conversation and try again.',
    'memory_scope_unavailable': 'This memory is no longer available to you.',
    'memory_context_unavailable': 'This memory is no longer available to you.',
    'memory_audience_changed': 'This conversation is no longer private.',
}


def register_route_backend_follow_through(bp):

    @bp.route(
        '/api/conversations/<conversation_id>/messages/<message_id>/memory-changes/<change_id>',
        methods=['POST'],
    )
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_decide_memory_change(conversation_id, message_id, change_id):
        """Save, dismiss or undo one memory change on the person's own assistant message."""
        user_id = get_current_user_id()
        if not user_id:
            return jsonify({'error': 'User not authenticated', 'code': 'not_authenticated'}), 401
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        decision = body.get('decision')
        if decision not in MEMORY_DECISIONS:
            return jsonify({
                'error': MEMORY_DECISION_MESSAGES['memory_decision_invalid'], 'code': 'memory_decision_invalid',
            }), 400
        value = body.get('value') if decision == 'save' else None
        try:
            entry, follow_through = decide_memory_change(
                user_id, conversation_id, message_id, change_id, decision, value=value,
            )
        except MemoryDecisionError as error:
            return jsonify({
                'error': MEMORY_DECISION_MESSAGES.get(error.code, 'The memory change could not be made.'),
                'code': error.code,
            }), error.status
        except Exception as error:
            log_event(
                '[FOLLOW_THROUGH] A memory decision failed.',
                extra={'conversation_id': conversation_id, 'error_type': type(error).__name__},
                level='WARNING',
            )
            return jsonify({'error': 'The memory change could not be made.', 'code': 'memory_decision_failed'}), 500
        return jsonify({'entry': entry, 'follow_through': follow_through}), 200
