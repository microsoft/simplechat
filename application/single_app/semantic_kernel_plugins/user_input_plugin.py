# user_input_plugin.py
"""Interactive questions, scoped to a retained V2 local-agent execution.

The first question in an invocation is returned to the agent as the typed finding
``knowledge_not_consulted`` while the agent has assigned knowledge, or attached read actions
it has not called in that invocation (from 1.0.80; in run 18 AGT-01, AGT-06 and NASA-02 asked
the person before reading their own sources). The finding lists the knowledge counts and the
actions not yet called. Asked again, the question opens.
"""

import json
import logging

from semantic_kernel.functions import kernel_function
from azure.core.exceptions import AzureError

from agent_execution_context import current_agent_execution
from agent_interaction_contracts import agent_tool_call_id, UserInputError, UserInputRequired
from functions_appinsights import exception_log_fields, log_event, workflow_log_context
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, FINDING_CEILING, current_ledger
from functions_user_input import question_run_state, request_user_input


USER_INPUT_PLUGIN_NAME = "UserInput"
REQUEST_FUNCTION_NAME = "request_user_input"
KNOWLEDGE_NOT_CONSULTED_CODE = "knowledge_not_consulted"
KNOWLEDGE_NOT_CONSULTED_RULE = "first_question_in_invocation"


INTERACTIVE_INPUT_INSTRUCTIONS = (
    "When a missing fact genuinely prevents you from continuing, use "
    "UserInput.request_user_input rather than asking an unstructured question in the final reply. "
    "Collect all currently known missing facts in one question set, usually two to four. "
    "Use useful suggestions with a custom answer for open questions. Do not invent optional "
    "interviews, repeat answered questions, ask for secrets, or use answers as action approval."
)


def _question_record(stage, **facts):
    """What every question record carries: the conversation, hashed, and how the run stood.

    Flags, counts and closed codes only. No part of a question or an answer is recorded.
    """
    identity = getattr(current_agent_execution(), "identity", None)
    return {
        **workflow_log_context(conversation_id=getattr(identity, "conversation_id", None)),
        "stage": stage, **question_run_state(), **facts,
    }


def log_question_function_offered(*, function_already_present, instructions_already_present):
    """The question function was given to an agent for one invocation.

    The application builds a kernel for each invocation that may ask, so the function is not
    there beforehand. A kernel that already holds it has outlived the invocation that added it,
    and a later run that may not ask could still call it.
    """
    log_event(
        "[USER_INPUT] The question function was offered to an agent.",
        extra=_question_record(
            "user_input_offer", function_already_present=bool(function_already_present),
            instructions_already_present=bool(instructions_already_present),
        ),
    )


def _scalars(detail):
    """The part of a refusal's detail a log record holds: its counts, indexes, flags and codes."""
    return {key: value for key, value in detail.items() if type(value) in (bool, int, str)}


def _log_refusal(error, cause=None, *, findings_returned=0):
    """Why a question could not be opened: its code, its rule and where it was raised.

    Every refusal reads the same to the person and ends the agent's answer, so without this
    record the conditions cannot be told apart. No part of the question is recorded.
    """
    log_event(
        "[USER_INPUT] An agent's question to the user could not be opened.",
        level=logging.WARNING,
        extra=_question_record(
            "user_input_request", **_scalars(error.detail),
            validation_code=error.code, validation_rule=error.rule,
            status_code=error.status_code, tool_call_id_present=bool(agent_tool_call_id.get()),
            specification_finding_count=findings_returned,
            **exception_log_fields(cause if cause is not None else error),
        ),
    )


# How many times one invocation's model is told what is wrong with a specification it wrote.
# The next faulty specification is refused, which ends the answer as every refusal does.
SPECIFICATION_FINDING_LIMIT = 2


class UserInputPlugin:
    def __init__(self, read_sources=None, invocation_calls=None):
        # One plugin is added to one kernel, and a kernel is built for one invocation.
        self._findings_returned = 0
        # What the agent can read before it asks: describe_read_sources(agent), from its
        # configuration, and the reader of the calls made earlier in the invocation. Both are
        # given by the continuation that builds this plugin, which imports this module, so this
        # module does not import it. None for a plugin built without an agent.
        has_sources = isinstance(read_sources, dict) and callable(invocation_calls)
        self._read_sources = read_sources if has_sources else None
        self._invocation_calls = invocation_calls if has_sources else None

    def _sources_finding(self):
        """The first question in an invocation, returned while the agent's sources are unread.

        ``None`` when a question was already asked in this invocation (on either side of a
        form), or when the agent has no assigned knowledge and has called each read action.
        """
        if self._read_sources is None:
            return None
        calls = self._invocation_calls() or ()
        if (USER_INPUT_PLUGIN_NAME, REQUEST_FUNCTION_NAME) in calls:
            return None
        called_plugins = {plugin_name for plugin_name, _function_name in calls}
        knowledge = self._read_sources.get("assigned_knowledge")
        not_called = [
            action for action in self._read_sources.get("read_actions") or []
            if action.get("plugin_name") not in called_plugins
        ]
        if not knowledge and not not_called:
            return None
        finding = {
            "error_code": KNOWLEDGE_NOT_CONSULTED_CODE, "question_opened": False,
            "assigned_knowledge": knowledge,
            "actions_not_called": [
                {"name": action.get("name"), "plugin_name": action.get("plugin_name")} for action in not_called
            ],
            "question_opens_if_asked_again": True,
        }
        ledger, place = current_ledger()
        ledger.append(
            "step", "agent", "finding", identity=finding_identity(finding), code=KNOWLEDGE_NOT_CONSULTED_CODE,
            rule=KNOWLEDGE_NOT_CONSULTED_RULE, outcome=FINDING_ASKED_AGAIN, count=1, **place,
        )
        log_event(
            "[USER_INPUT] A question was returned to its author: its own sources are unread.",
            extra=_question_record(
                "user_input_request", finding_code=KNOWLEDGE_NOT_CONSULTED_CODE,
                assigned_knowledge_enabled=bool(knowledge),
                read_action_count=len(self._read_sources.get("read_actions") or []),
                actions_not_called_count=len(not_called),
            ),
        )
        return json.dumps({"finding": finding}, ensure_ascii=True)

    def _specification_finding(self, error):
        """A fault in the specification goes back to the model that wrote it, as data.

        Returned as the function's result, so the model can call again with a corrected
        specification. It names the rule and where, never the question's text, and says that
        no question was opened. ``None`` when the fault is not in the specification or the
        limit is reached.
        """
        # Recorded in the ledger of the turn this invocation runs in, when it runs in one.
        ledger, place = current_ledger()
        if not error.in_specification or self._findings_returned >= SPECIFICATION_FINDING_LIMIT:
            if error.in_specification:
                ledger.append(
                    "step", "agent", "finding", code=error.code, rule=error.rule,
                    outcome=FINDING_CEILING, count=self._findings_returned, **place,
                )
            return None
        self._findings_returned += 1
        log_event(
            "[USER_INPUT] A question's specification was returned to its author.",
            level=logging.WARNING,
            extra=_question_record(
                "user_input_request", **_scalars(error.detail),
                validation_code=error.code, validation_rule=error.rule,
                tool_call_id_present=bool(agent_tool_call_id.get()),
                specification_finding_count=self._findings_returned,
                specification_finding_limit=SPECIFICATION_FINDING_LIMIT,
            ),
        )
        finding = {
            "error_code": error.code, "validation_rule": error.rule, **error.detail,
            "question_opened": False, "findings_returned": self._findings_returned,
            "finding_limit": SPECIFICATION_FINDING_LIMIT,
        }
        ledger.append(
            "step", "agent", "finding", identity=finding_identity(finding), code=error.code,
            rule=error.rule, outcome=FINDING_ASKED_AGAIN, count=self._findings_returned, **place,
        )
        return json.dumps({"finding": finding}, ensure_ascii=True)

    @kernel_function(
        name=REQUEST_FUNCTION_NAME,
        description=(
            "Ask only for facts needed to continue the user's task. Collect all currently missing facts "
            "(usually 2-4) in one request. specification is JSON with message, requested_schema "
            "(a flat object schema with primitive properties and required names), and ui_hints. "
            "For open suggestions use a string/string-array without enum and "
            'ui_hints.fields[name]={"input":"choices","allow_custom":true,'
            '"choices":[{"value":"...","label":"..."}]}. '
            "Use enum only for genuinely closed choices. Never ask for secrets or treat an answer as "
            "permission to execute an outgoing action. Do not ask what the user already answered."
        ),
    )
    def ask(self, specification: str) -> str:
        unread = self._sources_finding()
        if unread is not None:
            return unread
        try:
            answer = request_user_input(specification, agent_tool_call_id.get())
        except UserInputRequired as waiting:
            # The run stops here until the person answers. ``request_saved`` is false when a
            # resumed run reaches a question it had already saved and that is still unanswered.
            log_event(
                "[USER_INPUT] An agent's question to the user was opened.",
                extra=_question_record("user_input_request", request_saved=bool(waiting.created)),
            )
            raise
        except UserInputError as error:
            finding = self._specification_finding(error)
            if finding is not None:
                return finding
            _log_refusal(error, findings_returned=self._findings_returned)
            raise
        except (AzureError, ValueError, TypeError, PermissionError) as error:
            failure = UserInputError("input_unavailable", 503, rule="request_could_not_be_saved_or_normalized")
            _log_refusal(failure, cause=error, findings_returned=self._findings_returned)
            raise failure from error
        log_event(
            "[USER_INPUT] An agent received the answer to its question.",
            extra=_question_record("user_input_request"),
        )
        return answer
