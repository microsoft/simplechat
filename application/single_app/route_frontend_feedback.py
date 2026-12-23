# route_frontend_feedback.py

from config import *
from flask import redirect, render_template, url_for
from functions_authentication import *
from functions_settings import *
from swagger_wrapper import swagger_route, get_auth_security

# Names other modules take from this one, through `from route_frontend_feedback import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_frontend_feedback",
]


def register_route_frontend_feedback(bp):

    @bp.route("/admin/feedback_review")
    @swagger_route(security=get_auth_security())
    @login_required
    @feedback_admin_required
    @enabled_required("enable_user_feedback")
    def admin_feedback_review():
        """
        Renders the feedback review page (feedback_review.html).
        """
        
        return render_template("admin_feedback_review.html")
    
    @bp.route("/my_feedback")
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_user_feedback")
    def my_feedback():
        """
        Redirects the user to the consolidated profile feedback tab.
        """

        return redirect(url_for('frontend_profile.profile', tab='feedback'))
