# public_error_names.py
"""Give a hand-built test namespace the names ``public_errors`` exports.

Tests that run application functions from source, in a namespace they build, need the names the
module imports. The domain modules raise ``PublicValueError``, ``PublicPermissionError`` and
``PublicLookupError`` and their routes call ``public_error_message`` (from 1.0.312).
"""

from pathlib import Path
import sys

# This helper can be the first import in a fresh probe process, where neither conftest.py nor the
# test has put the application on the path yet, so it does that itself before the import below.
# Appended, not inserted: a path the caller already set up keeps its order.
APP_ROOT = str(Path(__file__).resolve().parents[2] / "application" / "single_app")
if APP_ROOT not in sys.path:
    sys.path.append(APP_ROOT)

import public_errors  # noqa: E402


def add_public_error_names(namespace):
    """Add each exported name that the namespace does not already define, and return it."""
    for name in public_errors.__all__:
        namespace.setdefault(name, getattr(public_errors, name))
    return namespace
