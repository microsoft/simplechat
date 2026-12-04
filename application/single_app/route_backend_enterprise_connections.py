# route_backend_enterprise_connections.py
"""Admin API for Admin Settings > Enterprise Connections.

Each Microsoft 365 source is one switch with its options underneath. The routes read and
write the global action behind each switch; see functions_m365_enterprise.py.
"""

import logging

from flask import jsonify, request

from functions_appinsights import log_event
from functions_authentication import admin_required, get_current_user_id, login_required
from functions_m365_context import M365PolicyError
from functions_m365_enterprise import describe_m365_enterprise_connection, save_m365_enterprise_source
from swagger_wrapper import get_auth_security, swagger_route


def register_route_backend_enterprise_connections(bp):
    @bp.route("/api/admin/enterprise-connections/m365", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_m365_enterprise_connection():
        try:
            return jsonify({"success": True, **describe_m365_enterprise_connection()})
        except Exception as exc:
            log_event(
                "[M365] Enterprise connection read failed",
                extra={"error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return jsonify({"success": False, "error": "Microsoft 365 sources could not be read."}), 500

    @bp.route("/api/admin/enterprise-connections/m365/<source>", methods=["PUT"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def save_m365_enterprise_connection_source(source):
        change = request.get_json(silent=True)
        try:
            result = save_m365_enterprise_source(source, change, get_current_user_id())
        except LookupError as exc:
            return jsonify({"success": False, "error": str(exc)}), 404
        except (ValueError, M365PolicyError) as exc:
            return jsonify({"success": False, "error": str(exc)}), 400
        except Exception as exc:
            log_event(
                "[M365] Enterprise connection save failed",
                extra={"source": source, "error_type": type(exc).__name__},
                level=logging.ERROR,
            )
            return jsonify({"success": False, "error": "The Microsoft 365 source could not be saved."}), 500
        return jsonify({"success": True, **result})
