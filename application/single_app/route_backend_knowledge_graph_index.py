# route_backend_knowledge_graph_index.py
"""Admin API for the graphs in the knowledge graph search index.

The index itself is checked, created and updated by the ``check_index_fields``,
``create_index`` and ``fix_index_fields`` routes, like every other search index.
"""

import logging

from flask import jsonify, request

from functions_appinsights import log_event
from functions_authentication import admin_required, get_current_user_id, login_required
from functions_knowledge_graph_jobs import get_entity_index_progress, queue_entity_index_jobs
from functions_settings import get_settings
from swagger_wrapper import get_auth_security, swagger_route


def register_route_backend_knowledge_graph_index(bp):

    def answer(action, *, status=200):
        try:
            response = jsonify(action(get_settings()))
            response.status_code = status
        except Exception as error:  # noqa: BLE001 - logged and mapped to one stable response
            log_event(
                "[KNOWLEDGE_GRAPH] A search index request failed.",
                extra={"error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
            )
            response = jsonify(error="The knowledge graphs could not be read. Try again.")
            response.status_code = 500
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/admin/knowledge-graph/search-index", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_knowledge_graph_search_index_progress():
        """How many published graphs there are, how many cannot be searched yet, and how many jobs are left."""
        return answer(get_entity_index_progress)

    @bp.route("/api/admin/knowledge-graph/search-index/reindex", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def reindex_knowledge_graphs():
        """Queue the graphs that cannot be searched yet, or with ``{"all": true}`` every published graph."""
        data = request.get_json(silent=True)
        everything = isinstance(data, dict) and data.get("all") is True
        user_id = get_current_user_id()
        return answer(
            lambda settings: {"queued": queue_entity_index_jobs(settings, requested_by=user_id, everything=everything)},
            status=202,
        )
