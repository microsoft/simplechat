# functions_scheduled_work_facts.py
"""Where scheduled, repeated and alerting work can be set up, as typed facts for a chat turn.

A chat reply runs once, now. Work that runs later, repeats or sends an alert is a saved workflow,
made on the Workflows page of the workspace or proposed from chat with Orchestrate on. Before
1.0.319 a turn's context said none of this: in run 26 (WF-03) an agent asked to watch a battery
every hour said, truthfully, that it could not schedule anything, and had no fact that would
let it say where scheduling lives.

The facts come from the deployment's settings and the caller's app roles through the same gates
that decide whether workflows and workflow proposals are offered, with their closed reason codes.
Nothing is read from the request's text. The labels are the page's own names for the surfaces.
"""

from functions_orchestration_workflow_availability import (
    WORKFLOW_REASON_DISABLED,
    WORKFLOW_REASON_ROLE_REQUIRED,
    workflow_planning_gate,
)

SCHEDULED_WORK_FACTS_VERSION = 1

# Closed reasons beside the workflow gates' own.
SCHEDULED_WORK_REASON_ORCHESTRATION_UNAVAILABLE = 'orchestration_unavailable'

# The page's names for the two places a workflow is made.
WORKFLOWS_SURFACE_LABEL = 'Workspace > Workflows'
ORCHESTRATE_SURFACE_LABEL = 'Orchestrate'


def _saved_workflows_reason(settings, user_roles):
    # Settings initialize application storage, so they are imported only when the facts are built.
    from functions_settings import is_user_workflows_enabled_for_user
    if not settings.get('allow_user_workflows'):
        return WORKFLOW_REASON_DISABLED
    if not is_user_workflows_enabled_for_user(settings, user_roles=user_roles):
        return WORKFLOW_REASON_ROLE_REQUIRED
    return None


def _proposal_reason(settings, user_roles):
    from functions_settings import is_chat_orchestration_enabled_for_user
    if not is_chat_orchestration_enabled_for_user(settings, user_roles=user_roles):
        return SCHEDULED_WORK_REASON_ORCHESTRATION_UNAVAILABLE
    return workflow_planning_gate(settings, user_roles)


def build_scheduled_work_facts(settings, user_roles):
    """What this reply can do over time, and where work that runs later can be set up.

    ``this_reply`` is the same for every chat turn. ``saved_workflows`` says whether the caller may
    have saved workflows (run on a schedule or on demand, with alerts); ``propose_from_chat`` says
    whether a turn with Orchestrate on may propose one. Each carries ``available`` and, when it is
    not, one closed ``unavailable_reason``.
    """
    settings = settings if isinstance(settings, dict) else {}
    roles = list(user_roles) if isinstance(user_roles, (list, tuple, set)) else []
    saved_reason = _saved_workflows_reason(settings, roles)
    proposal_reason = _proposal_reason(settings, roles) if saved_reason is None else saved_reason
    return {
        'version': SCHEDULED_WORK_FACTS_VERSION,
        'this_reply': {
            'runs': 'once_now',
            'can_run_later': False,
            'can_repeat_on_a_schedule': False,
            'can_send_alerts_later': False,
        },
        'saved_workflows': {
            'available': saved_reason is None,
            'unavailable_reason': saved_reason,
            'run_kinds': ['schedule', 'on_demand'],
            'can_send_alerts': True,
            'made_on': WORKFLOWS_SURFACE_LABEL,
        },
        'propose_from_chat': {
            'available': proposal_reason is None,
            'unavailable_reason': proposal_reason,
            'needs': ORCHESTRATE_SURFACE_LABEL,
            'orchestrate_on_this_turn': False,
        },
    }
