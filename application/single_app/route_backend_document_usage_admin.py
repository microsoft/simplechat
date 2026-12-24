# route_backend_document_usage_admin.py
"""Admin routes that add older conversations to "Used in"."""

import logging

from flask import jsonify, request, session

from functions_activity_logging import log_general_admin_action
from functions_appinsights import log_event
from functions_authentication import admin_required, get_current_user_id, login_required
from functions_document_usage_backfill import (
    BackfillError,
    get_usage_backfill_status,
    measure_usage_backfill,
    start_usage_backfill,
    stop_usage_backfill,
)
from swagger_wrapper import get_auth_security, swagger_route


_ACTIONS = {
    "measure": measure_usage_backfill,
    "start": start_usage_backfill,
    "stop": stop_usage_backfill,
}


def _answer(operation):
    try:
        return jsonify({"success": True, "backfill": operation()})
    except BackfillError as error:
        return jsonify({"success": False, "error": error.public_message}), 409
    except Exception as error:
        log_event(
            "[DocumentUsage] An administrator's backfill request failed.",
            extra={"error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
        )
        return jsonify({"success": False, "error": "The request could not be completed. Try again."}), 500


def register_route_backend_document_usage_admin(bp):
    @bp.route("/api/admin/document-usage/backfill", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def api_get_document_usage_backfill():
        """How far adding older conversations to "Used in" has come."""
        return _answer(get_usage_backfill_status)

    @bp.route("/api/admin/document-usage/backfill", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def api_change_document_usage_backfill():
        """Measure, start or stop adding older conversations to "Used in"."""
        payload = request.get_json(silent=True)
        action = payload.get("action") if isinstance(payload, dict) else None
        if not isinstance(action, str) or action not in _ACTIONS:
            return jsonify({"success": False, "error": "Choose measure, start or stop."}), 400
        answer = _answer(_ACTIONS[action])
        if action != "measure" and not isinstance(answer, tuple):
            user = session.get("user", {})
            log_general_admin_action(
                admin_user_id=get_current_user_id(),
                admin_email=user.get("preferred_username", user.get("email", "unknown")),
                action=f"document_usage_backfill_{action}",
                description=f"Adding older conversations to Used in: {action}.",
            )
        return answer
