# route_backend_knowledge_graph_measure.py
"""Admin API for the knowledge graph measurement run (microsoft/simplechat#2239).

A diagnostic: it works with the knowledge graph feature off.
"""

import logging

from flask import jsonify, request

from functions_appinsights import log_event
from functions_authentication import admin_required, get_current_user_id, login_required
from functions_knowledge_graph_measure import MeasureRequestError, get_measure_service
from swagger_wrapper import get_auth_security, swagger_route


def register_route_backend_knowledge_graph_measure(bp, service_factory=get_measure_service):

    def answer(action, *, status=200, download_name=None):
        """Run one service call and answer with its JSON, as a file when a name is given."""
        try:
            response = jsonify(action(service_factory(), get_current_user_id()))
            response.status_code = status
            if download_name and request.args.get("download") == "1":
                response.headers["Content-Disposition"] = f'attachment; filename="{download_name}"'
        except MeasureRequestError as error:
            response = jsonify(error=error.public_message)
            response.status_code = error.status_code
        except Exception as error:
            log_event(
                "[KNOWLEDGE_GRAPH] Measurement request failed.",
                extra={"error_type": type(error).__name__}, level=logging.ERROR, exceptionTraceback=True,
            )
            response = jsonify(error="Unable to complete the measurement request. Try again.")
            response.status_code = 500
        response.headers["Cache-Control"] = "no-store"
        return response

    @bp.route("/api/admin/knowledge-graph/measure/options", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_knowledge_graph_measure_options():
        """The available models, the defaults and the limits of a run."""
        return answer(lambda service, _user_id: service.options())

    @bp.route("/api/admin/knowledge-graph/measure/runs", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def list_knowledge_graph_measure_runs():
        """Runs over workspaces this admin can read, newest first."""
        return answer(lambda service, user_id: {"runs": service.list_runs(user_id)})

    @bp.route("/api/admin/knowledge-graph/measure/runs", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def start_knowledge_graph_measure_run():
        """Start a run in the background and return its first report."""
        data = request.get_json(silent=True)
        return answer(lambda service, user_id: service.start_run(data, user_id), status=202)

    @bp.route("/api/admin/knowledge-graph/measure/runs/<run_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_knowledge_graph_measure_run(run_id):
        """A run's report, which is also its progress. ``?download=1`` returns it as a file."""
        return answer(
            lambda service, user_id: service.get_run(run_id, user_id),
            download_name="knowledge-graph-measure-report.json",
        )

    @bp.route("/api/admin/knowledge-graph/measure/runs/<run_id>", methods=["DELETE"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def delete_knowledge_graph_measure_run(run_id):
        """Delete a finished run's report and extractions."""

        def delete(service, user_id):
            service.delete_run(run_id, user_id)
            return {"deleted": True}

        return answer(delete)

    @bp.route("/api/admin/knowledge-graph/measure/runs/<run_id>/cancel", methods=["POST"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def cancel_knowledge_graph_measure_run(run_id):
        """Ask a run to stop after the model call it is making."""

        def cancel(service, user_id):
            service.cancel_run(run_id, user_id)
            return {"cancel_requested": True}

        return answer(cancel, status=202)

    @bp.route("/api/admin/knowledge-graph/measure/runs/<run_id>/extractions/<document_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @admin_required
    def get_knowledge_graph_measure_extraction(run_id, document_id):
        """One document's raw extraction, for hand review. ``?download=1`` returns it as a file."""
        return answer(
            lambda service, user_id: service.get_extraction(run_id, document_id, user_id),
            download_name="knowledge-graph-measure-extraction.json",
        )
