# route_backend_workspace_archive.py
"""Ask to archive a group, follow its archive, and retry it, stop it or accept its gaps.

- ``/api/groups/<group_id>/archive`` is for the group's Owner and Admins.
- ``/api/v2/control-center/groups/<group_id>/archive`` is for Control Center administrators, and also
  says where a package is stored.

Nothing here starts a package. ``.../archive/request`` only asks: a different person approves it
through the approvals API, which starts it. Downloading a package is not offered yet.
"""

import logging

from flask import current_app, jsonify, request, session

from functions_activity_logging import log_workspace_archive_event
from functions_appinsights import log_event
from functions_authentication import (
    control_center_required, get_current_user_id, login_required, user_required,
)
from functions_data_management import (
    DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE, DataManagementSettingsValidationError,
    get_data_management_job, request_data_management_job_cancellation, require_workspace_archive_storage,
    retry_data_management_workspace_archive_job, submit_data_management_job, workspace_archive_job_is_stalled,
)
from functions_group import assert_group_role, get_user_role_in_group
from functions_settings import get_settings
from functions_workspace_archive import (
    WorkspaceArchiveConflictError, list_workspace_archives, public_workspace_archive,
)
from functions_workspace_archive_approval import (
    accept_archive_gaps, ask_to_archive_group, group_archive_view, stop_group_archive,
)
from functions_workspace_archive_state import workspace_archive_enabled
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


ARCHIVE_ROLES = ('Owner', 'Admin')


def _actor():
    user = session.get('user', {})
    return {
        'user_id': get_current_user_id(), 'user_name': user.get('name', ''),
        'user_email': user.get('preferred_username', user.get('email', '')),
    }


def _answer(action, **context):
    """Run one request and turn its known refusals into answers."""
    try:
        if not workspace_archive_enabled(get_settings()):
            return jsonify({'error': 'Workspace archive is not turned on.'}), 403
        return action()
    except PublicValueError as error:
        return jsonify({'error': error.public_message}), 400
    except PublicPermissionError as error:
        return jsonify({'error': error.public_message}), 403
    except PublicLookupError as error:
        return jsonify({'error': error.public_message}), 404
    except WorkspaceArchiveConflictError as error:
        return jsonify({'error': error.public_message}), 409
    except DataManagementSettingsValidationError as error:
        # The engine raises this with sentences written for administrators.
        return jsonify({'error': str(error)}), 409
    except LookupError:
        return jsonify({'error': 'Group not found.'}), 404
    except PermissionError:
        return jsonify({'error': 'Only the group\'s Owner and Admins can archive it.'}), 403
    except Exception as error:
        log_event(
            '[WORKSPACE_ARCHIVE] A workspace archive request failed.',
            extra={**context, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        return jsonify({'error': 'The archive request could not be completed. Try again.'}), 500


def _archive_job(archive_id, group_id=None):
    job = get_data_management_job(archive_id)
    if (
        not job or job.get('operation') != DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE
        or (group_id and job['archive_plan']['group_id'] != group_id)
    ):
        raise PublicLookupError('Archive not found.')
    return job


def _ask(group_id, actor, body, _from_control_center):
    require_workspace_archive_storage()
    ask_to_archive_group(group_id, **actor, reason=body.get('reason'), case_number=body.get('case_number'))
    return 201


def _retry(group_id, actor, body, _from_control_center):
    archive_id = body.get('archive_id')
    _archive_job(archive_id, group_id)
    job = retry_data_management_workspace_archive_job(archive_id)
    plan = job['archive_plan']
    log_workspace_archive_event(
        'retried', group_id=group_id, archive_id=job['id'], user_id=actor['user_id'], user_email=actor['user_email'],
        reason=plan['reason'], case_number=plan['case_number'],
    )
    submit_data_management_job(current_app._get_current_object(), job['id'])
    return 202


def _stop(group_id, actor, body, _from_control_center):
    stop_group_archive(
        group_id, body.get('archive_id'), **actor, cancel_job=request_data_management_job_cancellation,
    )
    return 202


def _accept_gaps(group_id, actor, body, from_control_center):
    def check_rights(group):
        if get_user_role_in_group(group, actor['user_id']) not in ARCHIVE_ROLES:
            raise PermissionError()

    accept_archive_gaps(
        group_id, body.get('archive_id'), **actor, check_rights=None if from_control_center else check_rights,
    )
    return 200


def _group_archive(group_id, *, from_control_center, change=None):
    """Read a group's archive, or make one change to it and return what it is then."""
    def respond():
        actor, status = _actor(), 200
        if not from_control_center:
            assert_group_role(actor['user_id'], group_id, allowed_roles=ARCHIVE_ROLES)
        if change:
            body = request.get_json(silent=True)
            status = change(group_id, actor, body if isinstance(body, dict) else {}, from_control_center)
        return jsonify(group_archive_view(
            group_id, user_id=actor['user_id'], with_location=from_control_center,
            job_stalled=workspace_archive_job_is_stalled,
        )), status
    return _answer(respond, group_id=group_id)


def register_route_backend_workspace_archive(bp):
    @bp.route('/api/groups/<group_id>/archive', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_archive(group_id):
        """Read a group's archive: a waiting request, its progress, its gaps and its check."""
        return _group_archive(group_id, from_control_center=False)

    @bp.route('/api/groups/<group_id>/archive/request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_archive_request(group_id):
        """Ask for the group to be archived. A different person has to approve it."""
        return _group_archive(group_id, from_control_center=False, change=_ask)

    @bp.route('/api/groups/<group_id>/archive/retry', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_archive_retry(group_id):
        """Carry on with an approved package that failed."""
        return _group_archive(group_id, from_control_center=False, change=_retry)

    @bp.route('/api/groups/<group_id>/archive/stop', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_archive_stop(group_id):
        """End an unfinished archive and put the group back as it was."""
        return _group_archive(group_id, from_control_center=False, change=_stop)

    @bp.route('/api/groups/<group_id>/archive/accept-gaps', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    def api_group_archive_accept_gaps(group_id):
        """Mark the group archived with a package that has gaps. The requester can't."""
        return _group_archive(group_id, from_control_center=False, change=_accept_gaps)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive(group_id):
        """Read a group's archive, and where its package is stored."""
        return _group_archive(group_id, from_control_center=True)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive/request', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_request(group_id):
        """Ask for the group to be archived. A different person has to approve it."""
        return _group_archive(group_id, from_control_center=True, change=_ask)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive/retry', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_retry(group_id):
        """Carry on with an approved package that failed."""
        return _group_archive(group_id, from_control_center=True, change=_retry)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive/stop', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_stop(group_id):
        """End an unfinished archive and put the group back as it was."""
        return _group_archive(group_id, from_control_center=True, change=_stop)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive/accept-gaps', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_accept_gaps(group_id):
        """Mark the group archived with a package that has gaps. The requester can't."""
        return _group_archive(group_id, from_control_center=True, change=_accept_gaps)

    @bp.route('/api/v2/control-center/groups/<group_id>/archive-packages', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_packages(group_id):
        """List a group's archive packages, newest first, with the ones that were stopped."""
        return _answer(lambda: jsonify({'archives': list_workspace_archives(group_id)}), group_id=group_id)

    @bp.route('/api/v2/control-center/archive-packages/<archive_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_archive_package(archive_id):
        """Read one archive package: its progress, its counts, its gaps and its check."""
        return _answer(
            lambda: jsonify({'archive': public_workspace_archive(_archive_job(archive_id))}), archive_id=archive_id,
        )
