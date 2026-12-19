# functions_workflow_alert_signals.py
"""Collect the alert signals an agent raises during a workflow run.

Version: 1.0.402
Implemented in: 1.0.402

Moved unchanged from ``functions_workflow_runner`` so the SimpleChat operations can record a signal
without importing the workflow runner.
"""

from contextlib import contextmanager
from contextvars import ContextVar

from functions_workflow_alerts import normalize_agent_alert_signal

__all__ = ['get_workflow_alert_signals', 'is_workflow_alert_signal_scope_active', 'record_workflow_alert_signal', 'workflow_alert_signal_scope']


# Alert signals raised by an agent during a run are collected per run through a
# context variable so the SimpleChat plugin can hand them to the rule engine
# without threading the run through every kernel invocation.
_workflow_alert_signal_context = ContextVar('workflow_alert_signals', default=None)


@contextmanager
def workflow_alert_signal_scope(workflow=None, run_id=None):
    """Collect agent raised alert signals for the duration of a workflow run."""
    scope = {
        'workflow_id': str((workflow or {}).get('id') or '').strip(),
        'run_id': str(run_id or '').strip(),
        'signals': [],
    }
    token = _workflow_alert_signal_context.set(scope)
    try:
        yield scope
    finally:
        _workflow_alert_signal_context.reset(token)


def is_workflow_alert_signal_scope_active():
    """Return True when the caller is running inside a workflow run."""
    return isinstance(_workflow_alert_signal_context.get(), dict)


def record_workflow_alert_signal(severity, title='', reason='', signal_name=''):
    """Record an agent raised alert signal for the active workflow run.

    Returns the normalized signal, or None when no workflow run is active so the
    caller can refuse instead of fabricating a notification.
    """
    scope = _workflow_alert_signal_context.get()
    if not isinstance(scope, dict):
        return None

    signal = normalize_agent_alert_signal({
        'severity': severity,
        'title': title,
        'reason': reason,
        'signal_name': signal_name,
    })
    scope['signals'].append(signal)
    return signal


def get_workflow_alert_signals():
    """Return the alert signals raised so far during the active workflow run."""
    scope = _workflow_alert_signal_context.get()
    if not isinstance(scope, dict):
        return []
    return list(scope.get('signals') or [])
