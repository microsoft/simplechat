# public_error_types.py
"""The errors whose message is written for the person using the application.

``public_errors`` exports them with the function that picks the message to send, and most modules
import them from there. This module imports nothing, so a module that must load without the logging
code can still raise or recognise one.
"""


class PublicError(Exception):
    """An error whose message may be shown to the person as it is."""

    def __init__(self, message):
        super().__init__(message)
        self.public_message = str(message)


class PublicValueError(PublicError, ValueError):
    """A request the person can correct, stated for them."""


class PublicLookupError(PublicError, LookupError):
    """Something the person asked for that does not exist, stated for them."""


class PublicPermissionError(PublicError, PermissionError):
    """An action the person may not take, stated for them."""
