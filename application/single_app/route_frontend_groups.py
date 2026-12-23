# route_frontend_groups.py

from config import *
from flask import redirect, render_template, url_for
from functions_authentication import *
from functions_settings import *
from swagger_wrapper import swagger_route, get_auth_security

# Names other modules take from this one, through `from route_frontend_groups import *` or by name.
# functional_tests/test_module_all_exports.py fails when a module uses a name from
# here that is missing, or when a name here has no user. Modules import what this
# module imports (logging, os, log_event, config names) themselves.
__all__ = [
    "register_route_frontend_groups",
]


def register_route_frontend_groups(bp):
    @bp.route("/my_groups", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    def my_groups():
        """
        Redirects the legacy My Groups page to the profile Groups tab.
        """
        return redirect(url_for('frontend_profile.profile', tab='groups'))

    @bp.route("/groups/<group_id>", methods=["GET"])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    def manage_group(group_id):
        """
        Renders a page or view for managing a single group (not shown in detail here).
        Could be a second template like 'manage_group.html'.
        """
        
        return render_template("manage_group.html", group_id=group_id)
