# agent_interaction_contracts.py
"""Typed, bootstrap-free stops at a retained agent tool boundary."""

from contextvars import ContextVar


agent_tool_call_id = ContextVar("agent_tool_call_id", default=None)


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
    """``rule`` names the one condition that refused the question; it is for logs, never shown."""

    def __init__(self, code="input_unavailable", status_code=409, *, rule=None):
        self.code, self.status_code, self.rule = code, status_code, rule
        super().__init__("This question could not be continued. Refresh the conversation.")
