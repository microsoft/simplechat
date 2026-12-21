# functions_orchestration_workflow_availability.py
"""Whether a request may propose, start, read or hand off a workflow from chat orchestration.

The settings gates, the caller's role gates and the readiness of the stored planning context for the
four workflow capabilities. The capability registry calls the four ``*_unavailable_reason`` checks;
``functions_orchestration_workflow_context`` builds the planning context they read and keeps every
name here importable.
"""

import logging

from functions_appinsights import log_event
from functions_orchestration_capability_allowlist import (
    CAPABILITY_WORKFLOW_HANDOFF as WORKFLOW_HANDOFF_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_PROPOSE as WORKFLOW_PROPOSE_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_RESULTS as WORKFLOW_RESULTS_CAPABILITY_ID,
    CAPABILITY_WORKFLOW_RUN as WORKFLOW_RUN_CAPABILITY_ID,
    WORKFLOW_HANDOFF_SETTING,
    WORKFLOW_PROPOSALS_SETTING,
    WORKFLOW_RESULTS_SETTING,
    WORKFLOW_RUNS_SETTING,
    capability_allowlisted,
)


# Closed reasons. They are mapped to application-owned text; none of them carries caller data.
# Closed reasons. They are mapped to application-owned text; none of them carries caller data.
WORKFLOW_REASON_DISABLED = 'workflow_proposals_disabled'
WORKFLOW_RUNS_REASON_DISABLED = 'workflow_runs_disabled'
WORKFLOW_RESULTS_REASON_DISABLED = 'workflow_results_disabled'
WORKFLOW_RESULTS_REASON_NO_WORKFLOWS = 'workflow_results_no_workflows'
WORKFLOW_HANDOFF_REASON_DISABLED = 'workflow_handoff_disabled'
WORKFLOW_REASON_ROLE_REQUIRED = 'workflow_role_required'
WORKFLOW_REASON_SHARED_CONVERSATION = 'workflow_shared_conversation'
WORKFLOW_REASON_QUOTA_REACHED = 'workflow_quota_reached'
WORKFLOW_REASON_CONTEXT_UNAVAILABLE = 'workflow_context_unavailable'


def workflow_proposals_configured(settings):
    """Whether an administrator turned on workflow proposals for chat orchestration.

    Only a real boolean ``True`` turns them on, so a stored string such as ``"false"`` leaves them off.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_PROPOSALS_SETTING) is True


def workflow_runs_configured(settings):
    """Whether an administrator turned on starting saved workflows from chat orchestration.

    Only a real boolean ``True`` turns it on. It is independent of workflow proposals: either can be
    on without the other.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_RUNS_SETTING) is True


def workflow_results_configured(settings):
    """Whether an administrator lets chat orchestration read stored workflow results.

    Only a real boolean ``True`` for Use Workflow Results In Chat turns it on. It is independent of
    workflow proposals and runs: any of the three can be on without the others.
    """
    settings = settings if isinstance(settings, dict) else {}
    return bool(settings.get('enable_chat_orchestration')) and settings.get(WORKFLOW_RESULTS_SETTING) is True


def workflow_planning_gate(settings, user_roles):
    """Return None when this user may be offered workflow proposals, else a closed reason."""
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_proposals_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_REASON_DISABLED
    if not capability_allowlisted(settings, WORKFLOW_PROPOSE_CAPABILITY_ID):
        return WORKFLOW_REASON_DISABLED
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_user_workflows_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_user_workflows_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_run_settings_gate(settings):
    """Return None when the deployment lets a plan start a saved workflow, else a closed reason.

    Settings and the capability allowlist only. The caller's WorkflowUser role is checked by
    ``workflow_run_gate``; linking a run that already started needs only this part.
    """
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_runs_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_RUNS_REASON_DISABLED
    if not capability_allowlisted(settings, WORKFLOW_RUN_CAPABILITY_ID):
        return WORKFLOW_RUNS_REASON_DISABLED
    return None


def workflow_run_gate(settings, user_roles):
    """Return None when this user may be offered starting a saved workflow, else a closed reason."""
    reason = workflow_run_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_user_workflows_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_user_workflows_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_results_settings_gate(settings):
    """Return None when the deployment lets a plan read stored workflow results, else a closed reason.

    Settings and the capability allowlist only; ``workflow_results_gate`` adds the caller's roles.
    """
    settings = settings if isinstance(settings, dict) else {}
    if not workflow_results_configured(settings) or not settings.get('allow_user_workflows'):
        return WORKFLOW_RESULTS_REASON_DISABLED
    if not capability_allowlisted(settings, WORKFLOW_RESULTS_CAPABILITY_ID):
        return WORKFLOW_RESULTS_REASON_DISABLED
    return None


def workflow_results_gate(settings, user_roles):
    """Return None when this user may be offered reading their workflow results, else a closed reason.

    The role check is the one that decides whether chat answers from a finished run's result at all,
    so a plan never reads a result the user could not ask about in chat.
    """
    reason = workflow_results_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_chat_workflow_results_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_chat_workflow_results_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_handoff_configured(settings):
    """Whether an administrator turned on handing large work off to a one-time workflow.

    A hand-off creates a workflow, starts its one run and posts that run's result back into the
    chat, so proposals, runs and results must be on as well. Only real booleans ``True`` count.
    """
    settings = settings if isinstance(settings, dict) else {}
    return (
        settings.get(WORKFLOW_HANDOFF_SETTING) is True and workflow_proposals_configured(settings)
        and workflow_runs_configured(settings) and workflow_results_configured(settings)
    )


def workflow_handoff_settings_gate(settings):
    """Return None when the deployment lets a plan hand work off to a one-time workflow, else a closed reason.

    Settings and the capability allowlist only; ``workflow_handoff_gate`` adds the caller's roles.
    With results in chat off, the run's summary could never be posted back, so that has its own
    reason.
    """
    settings = settings if isinstance(settings, dict) else {}
    if (
        settings.get(WORKFLOW_HANDOFF_SETTING) is not True or not workflow_proposals_configured(settings)
        or not workflow_runs_configured(settings) or not settings.get('allow_user_workflows')
    ):
        return WORKFLOW_HANDOFF_REASON_DISABLED
    if not workflow_results_configured(settings):
        return WORKFLOW_RESULTS_REASON_DISABLED
    if not capability_allowlisted(settings, WORKFLOW_HANDOFF_CAPABILITY_ID):
        return WORKFLOW_HANDOFF_REASON_DISABLED
    return None


def workflow_handoff_gate(settings, user_roles):
    """Return None when this user may be offered a hand-off, else a closed reason.

    The role check is the one that decides whether chat answers from a finished run's result, so
    a hand-off is never offered to a user whose run's summary could not be posted back.
    """
    reason = workflow_handoff_settings_gate(settings)
    if reason:
        return reason
    # Settings initialize application storage, so they are imported only once a gate is reached.
    from functions_settings import is_chat_workflow_results_enabled_for_user
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    if not is_chat_workflow_results_enabled_for_user(settings, user_roles=roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def workflow_planning_ready(context):
    """Whether a stored planning context can support a proposal in this turn."""
    return (
        isinstance(context, dict)
        and context.get('conversation_private') is True
        and context.get('quota_reached') is False
        and not context.get('context_unavailable')
        and isinstance(context.get('catalog'), dict)
        and isinstance(context.get('handles'), dict)
    )


def workflow_planning_unavailable_reason(settings, request_context):
    """Return None when this request may propose a workflow, else a closed reason. Never raises.

    ``request_context`` is the capability request context: its ``user_roles`` gate personal
    workflows, and its ``workflow_planning`` is the context stored with the turn. A context that
    is missing or could not be built fails closed, so a proposal is never offered on a guess.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_planning_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if planning.get('quota_reached') is True:
            return WORKFLOW_REASON_QUOTA_REACHED
        if not workflow_planning_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_WORKFLOWS] Workflow proposal access could not be checked; proposals are unavailable for this request.',
            extra={'stage': 'workflow_planning', 'reason': WORKFLOW_REASON_CONTEXT_UNAVAILABLE,
                   'error_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_run_ready(context):
    """Whether a stored planning context can support starting a saved workflow in this turn."""
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_runs')
    catalog = context.get('catalog')
    handles = context.get('handles')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(catalog, dict) and isinstance(catalog.get('workflows'), list)
        and isinstance(handles, dict) and isinstance(handles.get('workflows'), dict)
    )


def workflow_run_unavailable_reason(settings, request_context):
    """Return None when this request may start a saved workflow, else a closed reason. Never raises.

    Like ``workflow_planning_unavailable_reason``, but the per-user cap does not apply: it limits
    workflows created from chat, not runs of workflows the user already has.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_run_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_run_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_WORKFLOWS] Workflow run access could not be checked; starting a workflow is unavailable for this request.',
            extra={'stage': 'workflow_planning', 'reason': WORKFLOW_REASON_CONTEXT_UNAVAILABLE,
                   'error_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_results_ready(context):
    """Whether a stored planning context can support reading a saved workflow's results in this turn."""
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_results')
    catalog = context.get('catalog')
    handles = context.get('handles')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(catalog, dict) and isinstance(catalog.get('workflows'), list)
        and isinstance(handles, dict) and isinstance(handles.get('workflows'), dict)
    )


def workflow_results_unavailable_reason(settings, request_context):
    """Return None when this request may read a saved workflow's results, else a closed reason. Never raises.

    Like ``workflow_run_unavailable_reason``, plus at least one saved workflow to name: a user with
    none has no result a plan could read.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_results_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_results_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if not planning['catalog']['workflows']:
            return WORKFLOW_RESULTS_REASON_NO_WORKFLOWS
        return None
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_WORKFLOWS] Workflow results access could not be checked; reading workflow results is unavailable for this request.',
            extra={'stage': 'workflow_planning', 'reason': WORKFLOW_REASON_CONTEXT_UNAVAILABLE,
                   'error_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE


def workflow_handoff_ready(context):
    """Whether a stored planning context can support handing work off to a one-time workflow in this turn.

    The hand-off part is self-contained under ``workflow_handoff``: it does not depend on the
    proposal catalogs, so a user at the proposal cap can still hand work off.
    """
    if not isinstance(context, dict) or context.get('conversation_private') is not True:
        return False
    marker = context.get('workflow_handoff')
    return (
        isinstance(marker, dict) and marker.get('ready') is True
        and isinstance(marker.get('catalog'), dict) and isinstance(marker.get('handles'), dict)
    )


def workflow_handoff_unavailable_reason(settings, request_context):
    """Return None when this request may hand work off to a one-time workflow, else a closed reason. Never raises.

    Like ``workflow_run_unavailable_reason``, with the hand-off gate: proposals, runs and results
    must all be open to the user as well.
    """
    try:
        request_context = request_context if isinstance(request_context, dict) else {}
        reason = workflow_handoff_gate(settings, request_context.get('user_roles'))
        if reason is not None:
            return reason
        planning = request_context.get('workflow_planning')
        if not isinstance(planning, dict):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        if planning.get('conversation_private') is not True:
            return WORKFLOW_REASON_SHARED_CONVERSATION
        if not workflow_handoff_ready(planning):
            return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
        return None
    except Exception as exc:
        log_event(
            '[ORCHESTRATION_WORKFLOWS] Workflow hand-off access could not be checked; handing work off is unavailable for this request.',
            extra={'stage': 'workflow_planning', 'reason': WORKFLOW_REASON_CONTEXT_UNAVAILABLE,
                   'error_type': type(exc).__name__},
            level=logging.WARNING,
        )
        return WORKFLOW_REASON_CONTEXT_UNAVAILABLE
