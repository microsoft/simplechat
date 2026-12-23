# functions_workflow_execution_context.py
"""The durable workflow execution bound to the current worker, and the signal that suspends it.

The runtime journal and the result store read both, and the execution engine is built on those
stores, so they live below all three. This module imports nothing from the application.
"""

from contextlib import contextmanager
from contextvars import ContextVar


_execution = ContextVar("durable_workflow_execution", default=None)


class WorkflowSuspended(BaseException):
    """A durable wait releases the worker; ordinary task retries must not catch it."""

    def __init__(self, state):
        self.state = state
        super().__init__(state)


def current_workflow_execution():
    return _execution.get()


@contextmanager
def workflow_execution_scope(execution):
    token = _execution.set(execution)
    try:
        yield execution
    finally:
        _execution.reset(token)
