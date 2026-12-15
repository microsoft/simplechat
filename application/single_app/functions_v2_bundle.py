# functions_v2_bundle.py
"""Where the compiled V2 interface is on disk, and whether it has been built."""

import os


V2_BUILD_SUBDIR = os.path.join("static", "v2")


def get_v2_build_root():
    """Return the absolute path of the compiled V2 bundle directory."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), V2_BUILD_SUBDIR)


def get_v2_index_path():
    """Return the absolute path of the compiled V2 SPA shell."""
    return os.path.join(get_v2_build_root(), "index.html")


def is_v2_bundle_available():
    """Return True when the compiled V2 SPA shell exists on disk."""
    return os.path.isfile(get_v2_index_path())
