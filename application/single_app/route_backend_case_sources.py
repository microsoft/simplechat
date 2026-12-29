# route_backend_case_sources.py
"""What a member answered before combining a legal workspace with something else in a conversation.

- ``GET /api/conversations/<conversation_id>/case-sources`` lists the caller's own answers, and says whether
  a message searched everything.
- ``POST /api/conversations/<conversation_id>/case-sources`` stores one, before the message is sent.

Only for the caller's own conversation. An answer lets nobody read anything by itself, see
``functions_case_sources``.
"""

import logging

from flask import jsonify, request

from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_case_sources import CaseSourcesError, list_answers, record_answer
from swagger_wrapper import swagger_route, get_auth_security


def _answer(action, conversation_id, failed):
    try:
        response, status = jsonify(action()), 200
    except CaseSourcesError as error:
        response, status = jsonify({"error": error.public_message}), 400
    except LookupError:
        response, status = jsonify({"error": "That conversation is no longer available."}), 404
    except Exception as error:
        log_event(
            "[CASE_SOURCES] An answer about combining a case could not be read or stored.",
            extra={"conversation_id": conversation_id, "error_type": type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        response, status = jsonify({"error": failed}), 503
    response.headers["Cache-Control"] = "no-store"
    return response, status


def register_route_backend_case_sources(bp):
    """Register the routes for a member's answers about combining a case with something else."""

    @bp.route("/api/conversations/<conversation_id>/case-sources", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_conversation_case_sources(conversation_id):
        """List what the caller answered in their own conversation."""
        return _answer(
            lambda: list_answers(conversation_id, get_current_user_id()), conversation_id,
            "Your earlier answers couldn't be loaded. Try again.",
        )

    @bp.route("/api/conversations/<conversation_id>/case-sources", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_conversation_case_sources_answer(conversation_id):
        """Store whether the case team may read what the caller's conversation takes from other sources."""
        payload = request.get_json(silent=True)
        return _answer(
            lambda: record_answer(conversation_id, get_current_user_id(), payload), conversation_id,
            "Your answer couldn't be saved. Try again.",
        )
