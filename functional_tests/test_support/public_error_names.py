# public_error_names.py
"""Give a hand-built test namespace the names ``public_errors`` exports.

Tests that run application functions from source, in a namespace they build, need the names the
module imports. The domain modules raise ``PublicValueError``, ``PublicPermissionError`` and
``PublicLookupError`` and their routes call ``public_error_message`` (from 1.0.312).
"""

import public_errors


def add_public_error_names(namespace):
    """Add each exported name that the namespace does not already define, and return it."""
    for name in public_errors.__all__:
        namespace.setdefault(name, getattr(public_errors, name))
    return namespace
