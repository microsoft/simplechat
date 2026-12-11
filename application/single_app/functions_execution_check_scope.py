# functions_execution_check_scope.py
"""The checks of an attempt shared within one bounded read of results (from 1.0.168).

Version: 1.0.181
Implemented in: 1.0.181

A store bound to an orchestration attempt checks the attempt before and after each guard and
control read of a result. ``shared_execution_checks`` opens a bounded read in which a check that
only reads reuses the first read of its attempt; ``current_execution_checks`` is how the store
finds that scope. The scope was defined in ``functions_workflow_result_store`` until 1.0.181. It
lives here, with only the standard library, so the orchestration results module can open a
bounded read without importing the result store.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import get_ident


class _SharedExecutionChecks:
    """The checks of attempts made within one bounded read of results (from 1.0.168).

    A store bound to an attempt checks the attempt (its run and its conversation) before and
    after each guard and control read of a result. Within one bounded read, in its own thread,
    the first check of an attempt that only reads reads now and the others reuse that read. A
    check before a write always reads now. Nothing is kept when the bounded read ends.
    """

    def __init__(self):
        self.thread_id = get_ident()
        self.active = True
        self.reads = {}
        self.checked = {}

    def close(self):
        """Stop sharing: from here every check reads now (a bounded read's final validation)."""
        self.active = False
        self.reads = {}

    def recheck(self):
        """Check each attempt this bounded read checked once more, on a read made now."""
        for execution, identity in list(self.checked.items()):
            execution.check(identity)


_EXECUTION_CHECKS = ContextVar("orchestration_execution_checks", default=None)


def current_execution_checks():
    """The bounded read open in this thread and context, or None where checks read now."""
    shared = _EXECUTION_CHECKS.get()
    if shared is not None and shared.active and shared.thread_id == get_ident():
        return shared
    return None


@contextmanager
def shared_execution_checks():
    """Share the checks of an attempt within one bounded read of results (from 1.0.168).

    Yields the shared checks. Each bounded read has its own: one entered inside another shares
    nothing with it. A bounded read spans no write, wait or provider call. A reader that escapes
    it, another thread or a copied context reads now. A bounded read whose answer must be
    current calls ``close`` before its final validation, which then reads live with no reuse,
    and ``recheck`` after it.
    """
    shared = _SharedExecutionChecks()
    token = _EXECUTION_CHECKS.set(shared)
    try:
        yield shared
    finally:
        shared.active = False
        _EXECUTION_CHECKS.reset(token)
