# user_input_plugin.py
"""Interactive questions, scoped to a retained V2 local-agent execution.

A question opens when the agent asks it. From 1.0.90 to 1.0.149 the first question an agent
asked before it had consulted its own sources was returned to it with the typed finding
``knowledge_not_consulted``; no agent searched after it (run 21), and the agent's own document
search is now run for the request before its first model call
(``functions_agent_source_search``, from 1.0.160).
"""

import json
import logging

from semantic_kernel.functions import kernel_function
from azure.core.exceptions import AzureError

from agent_execution_context import current_agent_execution
from agent_interaction_contracts import agent_tool_call_id, UserInputError, UserInputRequired
from functions_appinsights import exception_log_fields, log_event, workflow_log_context
from functions_operation_journal_context import current_step_calls
from functions_orchestration_correction import finding_identity
from functions_orchestration_turn_ledger import FINDING_ASKED_AGAIN, FINDING_CEILING, current_ledger
from functions_user_input import question_run_state, request_user_input


USER_INPUT_PLUGIN_NAME = "UserInput"
REQUEST_FUNCTION_NAME = "request_user_input"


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
    def __init__(self):
        # One plugin is added to one kernel, and a kernel is built for one invocation.
        self._findings_returned = 0

    def call_only_reads(self, function_name, arguments=None):
        """A question changes nothing outside the conversation, so a step that asked one may go on (1.0.269)."""
        return True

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
        step = current_step_calls()
        response = json.loads(answer).get("response") or {}
        if step is not None and response.get("action") == "accept":
            # What the person answers is their own words, for an address the agent sends to.
            step.note_answer(response.get("content"))
        log_event(
            "[USER_INPUT] An agent received the answer to its question.",
            extra=_question_record("user_input_request"),
        )
        return answer
