# agent_scope_plugin.py
"""A typed way for an agent to decline a request outside what it is for (from 1.0.59).

Offered beside ``UserInput.request_user_input``, on the same invocation-owned kernel. Before
this an agent's only interaction function was the question form, so a request outside its
scope could only be answered by asking the person for material (run 17, AGT-03).

The call is recorded through the plugin invocation logger, as every action call is, so the
reply's ``agent_citations`` carry it as typed data: plugin ``AgentScope``, function
``decline_request``, outcome ``declined`` with code ``outside_agent_scope``. The agent then
writes its reply. Nothing here reads the request or decides whether it is in scope.
"""

import json
import logging

from semantic_kernel.functions import kernel_function

from agent_execution_context import current_agent_execution
from functions_appinsights import log_event, workflow_log_context
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


AGENT_SCOPE_PLUGIN_NAME = "AgentScope"
DECLINE_FUNCTION_NAME = "decline_request"
DECLINE_CODE = "outside_agent_scope"
# What the explanation to the person may hold, in characters.
EXPLANATION_LIMIT = 600


def _decline_record(**facts):
    """Flags, counts and closed codes only; no part of the request or the explanation."""
    identity = getattr(current_agent_execution(), "identity", None)
    return {
        **workflow_log_context(conversation_id=getattr(identity, "conversation_id", None)),
        "stage": "agent_decline", **facts,
    }


class AgentScopePlugin:
    """One plugin per invocation-owned kernel, as ``UserInputPlugin`` is."""

    @plugin_function_logger(AGENT_SCOPE_PLUGIN_NAME)
    @kernel_function(
        name=DECLINE_FUNCTION_NAME,
        description=(
            "Decline the user's request because it is outside what this agent is for, as its "
            "description, instructions and runtime.agent.scope state. explanation is one or two "
            "sentences to the user saying what the request asks that this agent does not cover. "
            "Recorded as a typed outcome; write your reply to the user after it."
        ),
    )
    def decline(self, explanation: str) -> str:
        text = explanation.strip() if isinstance(explanation, str) else ""
        if not text or len(text) > EXPLANATION_LIMIT:
            # A fault in the call goes back to the model that made it, as data.
            log_event(
                "[AGENT_SCOPE] A decline was returned to its author.",
                level=logging.WARNING,
                extra=_decline_record(
                    explanation_length=len(text), explanation_limit=EXPLANATION_LIMIT,
                ),
            )
            return json.dumps({"finding": {
                "error_code": "explanation_length", "declined": False,
                "explanation_length": len(text), "explanation_limit": EXPLANATION_LIMIT,
            }}, ensure_ascii=True)
        log_event(
            "[AGENT_SCOPE] An agent declined a request as outside its scope.",
            extra=_decline_record(decline_code=DECLINE_CODE, explanation_length=len(text)),
        )
        return json.dumps({"declined": True, "code": DECLINE_CODE}, ensure_ascii=True)


def create_agent_scope_plugin():
    """The plugin's name and a new instance, for one invocation-owned kernel."""
    return AGENT_SCOPE_PLUGIN_NAME, AgentScopePlugin()
