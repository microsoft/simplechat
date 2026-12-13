# agent_interaction_contracts.py
"""Typed, bootstrap-free stops at a retained agent tool boundary."""

from contextvars import ContextVar


agent_tool_call_id = ContextVar("agent_tool_call_id", default=None)

# What a reply says when its agent finished without writing anything. One sentence for a
# first reply and for one written after a form, so neither is saved empty.
AGENT_EMPTY_REPLY_NOTE = 'The agent finished without writing a reply. Send the request again to get an answer.'
# The same, for a turn that asked for a file that was not made (from 1.0.59; a form's
# continuation ended with neither words nor a CSV).
AGENT_EMPTY_REPLY_NO_FILE_NOTE = (
    'The agent finished without writing a reply, and no {output_format} file was made. '
    'Send the request again to get an answer.'
)
# Added to a written reply that owed a file the server did not make (from 1.0.90): the file is
# made only from rows the reply names, and a reply may say a file is attached when none is.
REPLY_NO_FILE_NOTE = (
    'No {output_format} file was made for this reply. A file is made from a table in the reply, '
    "or from one of the agent's action results named for it; this reply gave neither in a form "
    'the server could write.'
)


class AgentInteractionRequired(RuntimeError):
    """A tool is waiting for a person, not a failed model invocation."""


def find_agent_interaction(error, error_type=AgentInteractionRequired):
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, error_type):
            return error
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return None


class UserInputRequired(AgentInteractionRequired):
    """``created`` says whether this call saved the question or found it already saved; for logs."""

    def __init__(self, input_request, *, created=None):
        super().__init__("The agent is waiting for an answer.")
        self.input_request = input_request
        self.created = created

    @property
    def event(self):
        return {"type": "user_input_required", "input_request": self.input_request}


class UserInputError(ValueError):
    """``rule`` names the one condition that refused the question; it is for logs, never shown.

    ``in_specification`` marks a fault in the specification the question's author wrote, which
    that author can correct, its text withheld by the content check included. ``detail`` then says where, in indexes, counts, limits and closed
    codes, so it can be logged and returned to the author without any of the question's text.
    """

    def __init__(self, code="input_unavailable", status_code=409, *, rule=None, detail=None, in_specification=False):
        self.code, self.status_code, self.rule = code, status_code, rule
        self.detail = dict(detail) if isinstance(detail, dict) else {}
        self.in_specification = bool(in_specification)
        super().__init__("This question could not be continued. Refresh the conversation.")


class QuestionWithheld(UserInputError):
    """The question's own text did not pass the content check a reply passes (from 1.0.195).

    A fault in what the question's author wrote, so it goes back to that author as a finding
    while the finding limit allows: ``rule`` says why (``content_check_findings`` or
    ``content_check_incomplete``), never what. ``decision`` is the check, kept private: the
    route that ends the turn after the limit saves the reply's withheld notice from it.
    """

    orchestration_failure_code = "display_text_withheld"

    def __init__(self, decision):
        super().__init__(
            "input_withheld", 400,
            rule="content_check_findings" if decision.reason == "findings" else "content_check_incomplete",
            in_specification=True,
        )
        self.decision = decision
