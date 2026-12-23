# route_backend_group_settings.py
"""The native group settings and insights routes.

- ``GET /api/groups/<group_id>/settings`` reads the group's settings and the
  ``settings_management`` decision;
- ``PATCH /api/groups/<group_id>/settings/profile`` changes the name, description or
  hero color;
- ``PUT`` and ``DELETE /api/groups/<group_id>/settings/logo`` replace and remove the
  logo;
- ``PATCH /api/groups/<group_id>/settings/downloads`` sets the group's file download
  switch;
- ``PATCH /api/groups/<group_id>/settings/retention`` changes its retention policy;
- ``GET`` and ``PATCH /api/groups/<group_id>/case-details`` read and change the case details of a
  legal workspace;
- ``GET`` and ``PATCH /api/groups/<group_id>/agreement`` and ``POST .../agreement/accept`` read, change
  and accept its workspace agreement;
- ``GET /api/groups/<group_id>/insights/activity``, ``/insights/stats`` and
  ``/insights/file-count`` read the activity feed, the statistics and the count of
  the group's current documents.

They sit beside the classic ``/api/groups/<group_id>`` routes, which are unchanged.
None of these paths matches any other route, so a server without them answers 404.
The rules live in ``functions_group_settings``, ``functions_group_insights`` and
``functions_group_settings_policy``.
"""

from functools import wraps

from functions_authentication import get_current_user_id, login_required, user_required
from functions_case_details import read_case_details, update_case_details
from functions_group_insights import read_group_activity, read_group_file_count, read_group_stats
from functions_group_directory import reject_request_body
from functions_group_settings import (
    group_settings_error_response,
    no_store,
    read_group_settings,
    remove_group_logo,
    replace_group_logo,
    update_group_downloads,
    update_group_profile,
    update_group_retention,
)
from functions_settings import enabled_required
from functions_workspace_agreement_settings import (
    accept_workspace_agreement, read_workspace_agreement, update_workspace_agreement,
)
from swagger_wrapper import swagger_route, get_auth_security


def _group_settings_boundary(function):
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as error:  # noqa: BLE001 - all mapped to stable HTTP responses
            return group_settings_error_response(error)
    return guarded


def register_route_backend_group_settings(bp):
    """Register the native group settings and insights routes."""

    @bp.route('/api/groups/<group_id>/settings', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_read(group_id):
        """Read the group's settings, for the owner or an admin."""
        reject_request_body()
        return no_store(*read_group_settings(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/settings/profile', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_profile_update(group_id):
        """Change ``{revision, name?, description?, hero_color?}``."""
        return no_store(*update_group_profile(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/settings/logo', methods=['PUT'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_logo_replace(group_id):
        """Replace the logo from a multipart ``logo_file`` and ``revision``."""
        return no_store(*replace_group_logo(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/settings/logo', methods=['DELETE'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_logo_remove(group_id):
        """Remove the logo, given ``{revision}``."""
        return no_store(*remove_group_logo(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/settings/downloads', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_downloads_update(group_id):
        """Set ``{revision, disable_file_downloads}``."""
        return no_store(*update_group_downloads(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/settings/retention', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_settings_retention_update(group_id):
        """Merge ``{revision, conversation_retention_days?, document_retention_days?}``."""
        return no_store(*update_group_retention(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/case-details', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_case_details_read(group_id):
        """Read a legal workspace's case details, for any member."""
        reject_request_body()
        return no_store(*read_case_details(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/case-details', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_case_details_update(group_id):
        """Change the case details sent with ``revision``, for the owner or an admin."""
        return no_store(*update_case_details(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/agreement', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_agreement_read(group_id):
        """Read the group's workspace agreement and whether the caller accepted it, for any member."""
        reject_request_body()
        return no_store(*read_workspace_agreement(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/agreement', methods=['PATCH'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_agreement_update(group_id):
        """Change ``{revision, enabled?, text?, ask_on?}``, for the owner."""
        return no_store(*update_workspace_agreement(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/agreement/accept', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_agreement_accept(group_id):
        """Accept the text named by ``{version, text_sha256}``, for the caller only."""
        return no_store(*accept_workspace_agreement(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/insights/activity', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_insights_activity(group_id):
        """Read the group's activity feed: ``limit`` is 10, 20 or 50."""
        reject_request_body()
        return no_store(*read_group_activity(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/insights/stats', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_insights_stats(group_id):
        """Read the group's statistics for ``days`` or ``start_date`` and ``end_date``."""
        reject_request_body()
        return no_store(*read_group_stats(get_current_user_id(), group_id))

    @bp.route('/api/groups/<group_id>/insights/file-count', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @enabled_required("enable_group_workspaces")
    @_group_settings_boundary
    def api_group_insights_file_count(group_id):
        """Count the group's current documents, for the owner."""
        reject_request_body()
        return no_store(*read_group_file_count(get_current_user_id(), group_id))
