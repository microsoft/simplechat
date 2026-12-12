# route_frontend_safety.py

from config import *
from flask import redirect, render_template, url_for
from functions_authentication import *
from functions_settings import *
from functions_chat_content_review import content_checks_report_enabled
from swagger_wrapper import swagger_route, get_auth_security

def register_route_frontend_safety(bp):

    @bp.route('/admin/safety_violations', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @safety_violation_admin_required
    @content_checks_report_enabled
    def admin_safety_violations():
        """
        Renders the admin safety violations page (admin_safety_violations.html).
        """
        return render_template('admin_safety_violations.html')

    @bp.route('/safety_violations', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @content_checks_report_enabled
    def my_safety_violations():
        """
        Redirects the user to the consolidated profile violations tab.
        """

        return redirect(url_for('frontend_profile.profile', tab='violations'))
