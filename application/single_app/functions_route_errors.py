# functions_route_errors.py
"""Log an unexpected exception from a route without returning its text to the caller.

An exception's message can carry internal detail: Cosmos DB and Azure SDK error
bodies, resource and container names, endpoint URLs and file paths. Routes that catch
an unexpected exception log it here, with its traceback, and send the caller a fixed
message instead.
"""

import logging

from functions_appinsights import log_event


def log_route_exception(context, exc, extra=None):
    """Log an unexpected route exception and its traceback to Application Insights.

    Call this from inside the ``except`` block so the traceback is captured.
    """
    properties = dict(extra or {})
    properties["exception_type"] = type(exc).__name__
    log_event(
        f"[ROUTE_ERROR] {context}: {exc}",
        extra=properties,
        level=logging.ERROR,
        exceptionTraceback=True,
    )
