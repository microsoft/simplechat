# functions_operation_journal_context.py
"""The operation journal of the orchestration step running in this context.

Version: 0.261.557
Implemented in: 0.261.557

This module imports nothing from the application. Microsoft 365 operations read the
journal here instead of importing functions_orchestration_operations, which reaches the
Microsoft 365 modules itself; that import was the start of every import cycle through
functions_m365_operations.
"""

from contextvars import ContextVar

OPERATION_JOURNAL = ContextVar('orchestration_operation_journal', default=None)


def current_operation_journal():
    """The journal of the explicit orchestration operation step running now, or None."""
    return OPERATION_JOURNAL.get()
