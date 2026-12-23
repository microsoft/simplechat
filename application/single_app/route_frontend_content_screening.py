# route_frontend_content_screening.py
"""Authenticated classic content review entry; unavailable while Content Screening is withheld."""

from flask import make_response, render_template

from content_screening.contracts import screening_active
from functions_authentication import login_required, user_required, user_required_blueprint
from functions_settings import get_settings, sanitize_settings_for_user
from swagger_wrapper import swagger_route, get_auth_security


def register_route_frontend_content_screening(bp):
    bp.before_request(user_required_blueprint())

    @bp.route("/content-review", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def content_review():
        if not screening_active():
            response = make_response("Content review is not available in this release.", 404)
            response.headers["Content-Type"] = "text/plain; charset=utf-8"
            response.headers["Cache-Control"] = "private, no-store"
            return response
        settings = sanitize_settings_for_user(get_settings() or {})
        response = make_response(render_template(
            "content_review.html", app_settings=settings, settings=settings,
        ))
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response
