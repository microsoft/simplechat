# functions_workspace_monitoring_agent_policy.py
"""Which of a group's agents and actions monitoring may use, when nobody is there to sign in.

A run reaches what the workspace can reach, never what its Owner can. So an action that signs in as
a person, or that needs each person's own saved credentials, is left out, whoever the Owner is.

An action type is used only after its plugin was read and found to sign in with what is stored on
the action. A type that is not listed is left out, and so is a kind of sign-in that is not listed.

It has no storage or configuration of its own.
"""

from action_credential_contracts import credential_slots
from functions_action_manifest import resolve_action_type


# Why an action is left out of a run.
LEFT_OUT_SIGN_IN = 'action_needs_sign_in'
LEFT_OUT_NOT_SUPPORTED = 'action_not_supported'
LEFT_OUT_NO_READS = 'action_has_no_reads'
LEFT_OUT_NOT_AVAILABLE = 'action_not_available'
LEFT_OUT_MESSAGES = {
    LEFT_OUT_SIGN_IN: 'This action needs a person to sign in, and nobody is there when monitoring runs.',
    LEFT_OUT_NOT_SUPPORTED: 'Monitoring can\'t use this kind of action.',
    LEFT_OUT_NO_READS: 'Monitoring only looks things up, and this action has nothing that is known to only read.',
    LEFT_OUT_NOT_AVAILABLE: 'This action couldn\'t be loaded.',
}

# Why an agent can't be asked at all.
AGENT_MISSING = 'agent_missing'
AGENT_REMOTE = 'agent_runs_elsewhere'
AGENT_NOT_AVAILABLE = 'agent_not_available'
AGENT_MESSAGES = {
    AGENT_MISSING: 'This agent is no longer in the group.',
    AGENT_REMOTE: 'This agent runs in another service, so monitoring can\'t make sure that it only looks things up.',
    AGENT_NOT_AVAILABLE: 'This agent couldn\'t be started.',
}

# These always act as the signed-in person.
SIGNED_IN_ACTION_TYPES = frozenset({
    'msgraph', 'm365_calendar', 'm365_email', 'm365_onedrive', 'm365_sharepoint', 'simplechat', 'control_center',
})
UNATTENDED_ACTION_TYPES = frozenset({
    'openapi', 'mcp', 'sql_query', 'sql_schema', 'cosmos_query', 'databricks', 'snowflake', 'tableau',
    'log_analytics', 'blob_storage', 'queue_storage', 'rocksdb', 'yamcs', 'microsoft_decision',
})
UNATTENDED_SIGN_INS = frozenset({
    '', 'none', 'noauth', 'key', 'api_key', 'bearer', 'basic', 'username_password', 'connection_string', 'identity',
    'serviceprincipal',
})


def left_out_reason(manifest):
    """Why a run can't use this action, or ``None``. Read from the stored action, so nothing is loaded."""
    try:
        action_type, personal = resolve_action_type(manifest).lower(), credential_slots(manifest)
    except ValueError:
        return LEFT_OUT_NOT_SUPPORTED
    auth = manifest.get('auth')
    sign_in = str((auth if isinstance(auth, dict) else {}).get('type') or '').strip().lower()
    if personal or action_type in SIGNED_IN_ACTION_TYPES or sign_in == 'user':
        return LEFT_OUT_SIGN_IN
    if action_type == 'bitbucket':
        # Its OAuth connection is each person's own. With a stored token it still reads the
        # repository for the person of a conversation, which a run doesn't have.
        fields = manifest.get('additionalFields')
        method = (fields if isinstance(fields, dict) else {}).get('auth_method') or 'oauth'
        return LEFT_OUT_SIGN_IN if method == 'oauth' else LEFT_OUT_NOT_SUPPORTED
    if action_type not in UNATTENDED_ACTION_TYPES or sign_in not in UNATTENDED_SIGN_INS:
        return LEFT_OUT_NOT_SUPPORTED
    return None


def agent_refusal(agent):
    """Why this agent can't be asked, or ``None``.

    An agent that runs in Azure AI Foundry calls its tools there, where a run can't see or stop them.
    """
    if not agent:
        return AGENT_MISSING
    return None if (agent.get('agent_type') or 'local').strip().lower() == 'local' else AGENT_REMOTE
