# route_backend_workspace_archive.py
"""Start, follow, retry and cancel a group's archive packages. Control Center administrators only.

Archiving a group with a second person's approval, and downloading a package, are not offered here.
"""

import logging

from flask import current_app, jsonify, request, session

from functions_activity_logging import log_workspace_archive_event
from functions_appinsights import log_event
from functions_authentication import (
    control_center_required, get_current_user_id, login_required,
)
from functions_data_management import (
    DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE, DataManagementSettingsValidationError,
    get_data_management_job, queue_data_management_job, request_data_management_job_cancellation,
    retry_data_management_workspace_archive_job, submit_data_management_job,
)
from functions_settings import get_settings
from functions_workspace_archive import (
    WorkspaceArchiveConflictError, list_workspace_archives, plan_workspace_archive,
    public_workspace_archive, workspace_archive_enabled,
)
from public_errors import PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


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
    except Exception as error:
        log_event(
            '[WORKSPACE_ARCHIVE] A workspace archive request failed.',
            extra={**context, 'error_type': type(error).__name__},
            level=logging.ERROR, exceptionTraceback=True,
        )
        return jsonify({'error': 'The archive request could not be completed. Try again.'}), 500


def _archive_job(archive_id):
    job = get_data_management_job(archive_id)
    if not job or job.get('operation') != DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE:
        raise PublicLookupError('Archive not found.')
    return job


def _log(event, job, actor):
    plan = job['archive_plan']
    log_workspace_archive_event(
        event, group_id=plan['group_id'], archive_id=job['id'], user_id=actor['user_id'],
        user_email=actor['user_email'], reason=plan['reason'], case_number=plan['case_number'],
    )


def _start(group_id):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise PublicValueError('Enter a reason for the archive.')
    actor = _actor()
    plan = plan_workspace_archive(
        group_id, **actor, reason=body.get('reason'), case_number=body.get('case_number'),
    )
    job = queue_data_management_job(
        DATA_MANAGEMENT_OPERATION_WORKSPACE_ARCHIVE, requested_by=actor['user_id'],
        requested_by_email=actor['user_email'], options={'archive_plan': plan},
    )
    _log('requested', job, actor)
    submit_data_management_job(current_app._get_current_object(), job['id'])
    return jsonify({'archive': public_workspace_archive(job)}), 202


def _retry(archive_id):
    _archive_job(archive_id)
    job = retry_data_management_workspace_archive_job(archive_id)
    _log('retried', job, _actor())
    submit_data_management_job(current_app._get_current_object(), archive_id)
    return jsonify({'archive': public_workspace_archive(job)}), 202


def _cancel(archive_id):
    _archive_job(archive_id)
    actor = _actor()
    job = request_data_management_job_cancellation(
        archive_id, requested_by=actor['user_id'], requested_by_email=actor['user_email'],
    )
    _log('canceled', job, actor)
    return jsonify({'archive': public_workspace_archive(job)}), 202


def register_route_backend_workspace_archive(bp):
    @bp.route('/api/v2/control-center/groups/<group_id>/archive-packages', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_group_archive_packages(group_id):
        """List a group's archive packages, newest first, or start a new one."""
        if request.method == 'POST':
            return _answer(lambda: _start(group_id), group_id=group_id)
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

    @bp.route('/api/v2/control-center/archive-packages/<archive_id>/retry', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_archive_package_retry(archive_id):
        """Carry on with a package that failed or was canceled."""
        return _answer(lambda: _retry(archive_id), archive_id=archive_id)

    @bp.route('/api/v2/control-center/archive-packages/<archive_id>/cancel', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @control_center_required('admin')
    def api_v2_control_center_archive_package_cancel(archive_id):
        """Stop building a package. What is already copied stays, unsealed."""
        return _answer(lambda: _cancel(archive_id), archive_id=archive_id)
