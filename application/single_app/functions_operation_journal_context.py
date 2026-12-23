# functions_operation_journal_context.py
"""The operation journal of the orchestration step running in this context.

Version: 1.0.269
Implemented in: 0.261.557

This module imports nothing from the application. Microsoft 365 operations read the
journal here instead of importing functions_orchestration_operations, which reaches the
Microsoft 365 modules itself; that import was the start of every import cycle through
functions_m365_operations.

Beside it is what the running action or agent step may ask its person at a call (from 1.0.269;
functions_orchestration_call_requests). The thread a paused call continues from reads it here, for
the same reason.
"""

from contextlib import contextmanager
from contextvars import ContextVar

OPERATION_JOURNAL = ContextVar('orchestration_operation_journal', default=None)


def current_operation_journal():
    """The journal of the explicit orchestration operation step running now, or None."""
    return OPERATION_JOURNAL.get()


STEP_CALLS = ContextVar('orchestration_step_calls', default=None)


def current_step_calls():
    """The ``StepCalls`` of the orchestration step running now, or None for any other call."""
    return STEP_CALLS.get()


@contextmanager
def step_calls_scope(calls):
    """Make ``calls`` the running step's, for its kernel, its Microsoft 365 calls and its thread."""
    token = STEP_CALLS.set(calls)
    try:
        yield calls
    finally:
        STEP_CALLS.reset(token)
