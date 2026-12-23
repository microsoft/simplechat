# public_errors.py
"""Errors whose message is written for the person using the application.

A route that catches ``ValueError``, ``LookupError`` or ``PermissionError`` may return the
message of one of these classes as it is. Any other error of those types can come from a library
or carry internal detail, so the route returns its own fixed sentence and the detail goes to the
application log. ``public_error_message`` makes that choice in one place.

The classes subclass the built-in types, so every ``except ValueError`` (and the others) still
catches them. They are defined in ``public_error_types``, which loads nothing else, for a module that
must load without the logging code.
"""

import logging

from functions_appinsights import log_event
from public_error_types import PublicError, PublicLookupError, PublicPermissionError, PublicValueError


def public_error_message(error, fallback, *, context=None):
    """Return the message to send for ``error``: its own text when it is public, else ``fallback``.

    When the error is not public, its type and text go to the application log with ``context``
    so the detail is not lost.
    """
    if isinstance(error, PublicError):
        return error.public_message
    log_event(
        "[PUBLIC_ERRORS] A request failed with an error that is not shown to the person.",
        extra={
            "context": str(context or ""),
            "error_type": type(error).__name__,
            "error": str(error),
        },
        level=logging.WARNING,
    )
    return fallback


__all__ = [
    "PublicError",
    "PublicLookupError",
    "PublicPermissionError",
    "PublicValueError",
    "public_error_message",
]
