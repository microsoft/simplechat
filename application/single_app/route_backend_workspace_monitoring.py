# route_backend_workspace_monitoring.py
"""A group's monitoring: its setup, its runs, and the findings people review.

Under ``/api/groups/<group_id>/monitoring``:

- ``GET`` and ``PUT`` read the setup and save it; ``/turn-on``, ``/pause``, ``/resume``, ``/turn-off``
  and ``/run`` change what it is doing. Only the Owner may change anything here;
- ``GET /look-back`` counts the documents looking back would read, for the Owner;
- ``GET /agents`` and ``/agents/<agent_id>`` say which of the group's agents can be asked, for the Owner;
- ``GET /runs`` and ``/runs/<run_id>`` show what each run did, one run with every web search and every
  request to an agent it sent;
- ``GET /findings`` and ``/findings/<finding_id>`` show findings to every member, and
  ``/findings/summary`` how many there are for each follow-up;
- ``POST /findings/<finding_id>/review``, ``/findings/review`` for several, and
  ``/findings/<finding_id>/reopen`` are for the Owner and Admins.

There is no route that deletes a finding. Every rule is in ``functions_workspace_monitoring`` and
``functions_workspace_monitoring_findings``.
"""

import logging
from functools import wraps

from flask import jsonify, request, session

from functions_activity_logging import log_workspace_monitoring_event
from functions_appinsights import log_event
from functions_authentication import get_current_user_id, login_required, user_required
from functions_legal_hold import LegalHoldRefusal
from functions_settings import get_settings
from functions_workspace_agreement_policy import WorkspaceAgreementError
from functions_workspace_monitoring import (
    MonitoringConflictError, count_look_back, list_monitoring_agents, list_monitoring_runs, pause_monitoring,
    read_monitoring, read_monitoring_agent, read_monitoring_run, resume_monitoring, run_monitoring_now, save_monitoring_setup, turn_off_monitoring, turn_on_monitoring,
)
from functions_workspace_monitoring_findings import (
    count_findings, list_findings, read_finding, reopen_finding, review_finding, review_findings,
)
from functions_workspace_monitoring_outside import searches_of_run
from functions_workspace_monitoring_policy import FINDING_ACCEPTED, monitoring_enabled
from public_errors import PublicError, PublicLookupError, PublicPermissionError, PublicValueError
from swagger_wrapper import swagger_route, get_auth_security


_FILTERS = ('state', 'about', 'source', 'follow_up_id', 'run_id', 'relation', 'page', 'page_size')
_ERROR_STATUS = (
    (PublicValueError, 400), (PublicPermissionError, 403), (PublicLookupError, 404), (MonitoringConflictError, 409),
)


def _monitoring_boundary(function):
    """Answer 404 while monitoring is off, and turn each error into one a person can read."""
    @wraps(function)
    def guarded(group_id, *args, **kwargs):
        try:
            if not monitoring_enabled(get_settings()):
                return jsonify({'error': 'Not found.'}), 404
            payload, status = function(group_id, *args, **kwargs)
            response = jsonify(payload)
            response.headers['Cache-Control'] = 'no-store'
            return response, status
        except WorkspaceAgreementError as error:
            return jsonify(error.payload()), error.status_code
        except LegalHoldRefusal as error:
            return jsonify({'error': str(error), 'error_code': error.code}), error.status_code
        except PublicError as error:
            status = next((code for kind, code in _ERROR_STATUS if isinstance(error, kind)), 400)
            return jsonify({'error': error.public_message}), status
        except Exception as error:
            log_event(
                '[WORKSPACE_MONITORING] A monitoring request failed.',
                extra={'group_id': group_id, 'method': request.method, 'error_type': type(error).__name__},
                level=logging.ERROR, exceptionTraceback=True,
            )
            return jsonify({'error': 'Monitoring could not be read or changed. Try again.'}), 500
    return guarded


def _signed_in_person():
    return {'user_id': get_current_user_id(), 'display_name': (session.get('user') or {}).get('name')}


def _record(event, group_id, **details):
    user = session.get('user') or {}
    log_workspace_monitoring_event(
        event, group_id=group_id, details=details, user_id=get_current_user_id(),
        user_email=user.get('preferred_username', user.get('email', '')),
    )


def _record_review(group_id, finding, body):
    event = 'finding_accepted' if finding['state'] == FINDING_ACCEPTED else 'finding_dismissed'
    _record(event, group_id, finding_id=finding['id'], reason=body.get('reason') or '')


def register_route_backend_workspace_monitoring(bp):
    """Register the monitoring routes."""

    @bp.route('/api/groups/<group_id>/monitoring', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring(group_id):
        """The setup, what monitoring is doing now, and why it needs attention if it does."""
        return read_monitoring(get_current_user_id(), group_id), 200

    @bp.route('/api/groups/<group_id>/monitoring', methods=['PUT'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_save_group_monitoring(group_id):
        """Save the settings that were sent. The first save needs a schedule and leaves monitoring off."""
        payload, changed = save_monitoring_setup(_signed_in_person(), group_id, request.get_json(silent=True))
        if changed:
            _record('changed', group_id, changed=changed)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/turn-on', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_turn_on_group_monitoring(group_id):
        """Start with documents added from now on, or from ``look_back_days`` ago."""
        body = request.get_json(silent=True) or {}
        payload = turn_on_monitoring(_signed_in_person(), group_id, body)
        _record('turned_on', group_id, look_back_days=body.get('look_back_days', 0))
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/look-back', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_look_back(group_id):
        """About how many documents the first run would read when looking back ``days`` days."""
        return count_look_back(_signed_in_person(), group_id, request.args.get('days')), 200

    @bp.route('/api/groups/<group_id>/monitoring/agents', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_agents(group_id):
        """The group's agents, with whether each one and its actions can be used without a person."""
        return list_monitoring_agents(_signed_in_person(), group_id), 200

    @bp.route('/api/groups/<group_id>/monitoring/agents/<agent_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_agent(group_id, agent_id):
        """One agent, with how many lookups each action offers. It loads the actions to count them."""
        return read_monitoring_agent(_signed_in_person(), group_id, agent_id), 200

    @bp.route('/api/groups/<group_id>/monitoring/pause', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_pause_group_monitoring(group_id):
        """Stop scheduled runs. Documents added meanwhile are read after it is resumed."""
        payload = pause_monitoring(_signed_in_person(), group_id)
        _record('paused', group_id)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/resume', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_resume_group_monitoring(group_id):
        """Go on from where monitoring was paused."""
        payload = resume_monitoring(_signed_in_person(), group_id)
        _record('resumed', group_id)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/turn-off', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_turn_off_group_monitoring(group_id):
        """Turn it off. The setup, findings and runs are kept."""
        payload = turn_off_monitoring(_signed_in_person(), group_id)
        _record('turned_off', group_id)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/run', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_run_group_monitoring(group_id):
        """Start a run now, besides the scheduled ones."""
        payload = run_monitoring_now(_signed_in_person(), group_id)
        _record('run_requested', group_id, run_id=payload['run']['id'])
        return payload, 202

    @bp.route('/api/groups/<group_id>/monitoring/runs', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_runs(group_id):
        """The latest runs, newest first."""
        return list_monitoring_runs(get_current_user_id(), group_id), 200

    @bp.route('/api/groups/<group_id>/monitoring/runs/<run_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_run(group_id, run_id):
        """What one run read, saved and used, and each text it sent to a web search."""
        payload = read_monitoring_run(get_current_user_id(), group_id, run_id)
        return {**payload, 'searches': searches_of_run(group_id, run_id)}, 200

    @bp.route('/api/groups/<group_id>/monitoring/findings', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_findings(group_id):
        """One page of findings. ``state`` is new, accepted or dismissed."""
        filters = {name: str(request.args.get(name) or '').strip() for name in _FILTERS}
        return list_findings(get_current_user_id(), group_id, filters), 200

    @bp.route('/api/groups/<group_id>/monitoring/findings/summary', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_findings_summary(group_id):
        """How many findings are in ``state``, in all and for each follow-up. Without it, those to review."""
        return count_findings(get_current_user_id(), group_id, request.args.get('state')), 200

    @bp.route('/api/groups/<group_id>/monitoring/findings/<finding_id>', methods=['GET'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_group_monitoring_finding(group_id, finding_id):
        """One finding with its quotes and every decision made about it."""
        return read_finding(get_current_user_id(), group_id, finding_id), 200

    @bp.route('/api/groups/<group_id>/monitoring/findings/<finding_id>/review', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_review_group_monitoring_finding(group_id, finding_id):
        """Accept or dismiss one finding. Dismissing needs a reason."""
        body = request.get_json(silent=True)
        payload = review_finding(_signed_in_person(), group_id, finding_id, body)
        _record_review(group_id, payload['finding'], body)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/findings/review', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_review_group_monitoring_findings(group_id):
        """The same decision for up to 50 findings. The answer names any that were left as they were."""
        body = request.get_json(silent=True)
        payload = review_findings(_signed_in_person(), group_id, body)
        for finding in payload['reviewed']:
            _record_review(group_id, finding, body)
        return payload, 200

    @bp.route('/api/groups/<group_id>/monitoring/findings/<finding_id>/reopen', methods=['POST'])
    @swagger_route(security=get_auth_security())
    @login_required
    @user_required
    @_monitoring_boundary
    def api_reopen_group_monitoring_finding(group_id, finding_id):
        """Put a reviewed finding back with the new ones."""
        payload = reopen_finding(_signed_in_person(), group_id, finding_id, request.get_json(silent=True))
        _record('finding_reopened', group_id, finding_id=finding_id)
        return payload, 200
