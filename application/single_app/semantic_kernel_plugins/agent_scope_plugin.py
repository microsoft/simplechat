# agent_scope_plugin.py
"""A typed way for an agent to decline a request outside what it is for (from 1.0.59).

Offered beside ``UserInput.request_user_input``, on the same invocation-owned kernel. Before
this an agent's only interaction function was the question form, so a request outside its
scope could only be answered by asking the person for material (run 17, AGT-03).

The call is recorded through the plugin invocation logger, as every action call is, so the
reply's ``agent_citations`` carry it as typed data: plugin ``AgentScope``, function
``decline_request``, outcome ``declined`` with code ``outside_agent_scope``. The agent then
writes its reply. Nothing here reads the request or decides whether it is in scope.

When the person turned web search on for the turn and its results were given to the agent,
the first decline in an invocation is returned to the agent as the typed finding
``web_results_provided``, with the result count, instead of declining (from 1.0.90; in run 18
AGT-05 declined a question its web results answered). A decline made again stands.
"""

import json
import logging

from semantic_kernel.functions import kernel_function

from agent_execution_context import current_agent_execution
from functions_action_credential_continuation import invocation_calls
from functions_action_credentials import _continuation
from functions_appinsights import log_event, workflow_log_context
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, current_ledger
from semantic_kernel_plugins.plugin_invocation_logger import plugin_function_logger


AGENT_SCOPE_PLUGIN_NAME = "AgentScope"
DECLINE_FUNCTION_NAME = "decline_request"
DECLINE_CODE = "outside_agent_scope"
# What the explanation to the person may hold, in characters.
EXPLANATION_LIMIT = 600
WEB_RESULTS_PROVIDED_CODE = "web_results_provided"
WEB_RESULTS_PROVIDED_RULE = "first_decline_in_invocation"


def _web_result_count():
    """How many web results the person's turn gave this agent; 0 when none or not this agent.

    Read from the turn's continuation, so an agent continued after a form sees the same
    count. Only the agent the turn was sent to (depth 0) was given them.
    """
    frame, descriptor = current_agent_execution(), _continuation.get()
    if frame is None or frame.depth != 0 or not isinstance(descriptor, dict):
        return 0
    count = descriptor.get("web_result_count")
    return count if type(count) is int and count > 0 else 0


def _first_decline():
    """No decline was made earlier in this invocation, on either side of a form."""
    return (AGENT_SCOPE_PLUGIN_NAME, DECLINE_FUNCTION_NAME) not in (invocation_calls() or ())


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
        web_result_count = _web_result_count()
        if web_result_count and _first_decline():
            return _web_results_finding(web_result_count)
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


def _web_results_finding(web_result_count):
    """The first decline, returned to the agent as data: the turn gave it web results.

    Recorded in the ledger of the turn this invocation runs in, as a question's specification
    finding is; the log holds flags and counts only.
    """
    finding = {
        "error_code": WEB_RESULTS_PROVIDED_CODE, "declined": False,
        "web_result_count": web_result_count, "decline_stands_if_called_again": True,
    }
    ledger, place = current_ledger()
    ledger.append(
        "step", "agent", "finding", identity=finding_identity(finding), code=WEB_RESULTS_PROVIDED_CODE,
        rule=WEB_RESULTS_PROVIDED_RULE, outcome=FINDING_ASKED_AGAIN, count=1, **place,
    )
    log_event(
        "[AGENT_SCOPE] A decline was returned to its author: the turn gave it web results.",
        extra=_decline_record(
            finding_code=WEB_RESULTS_PROVIDED_CODE, web_results_provided=True,
            web_result_count=web_result_count,
        ),
    )
    return json.dumps({"finding": finding}, ensure_ascii=True)


def create_agent_scope_plugin():
    """The plugin's name and a new instance, for one invocation-owned kernel."""
    return AGENT_SCOPE_PLUGIN_NAME, AgentScopePlugin()
