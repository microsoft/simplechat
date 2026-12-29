# functions_v2_bundle.py
"""Where the compiled V2 interface is on disk, and whether it has been built."""

import os


V2_BUILD_SUBDIR = os.path.join("static", "v2")

# The setup steps an administrator follows when the compiled interface was not deployed.
MODERN_UI_SETUP_URL = (
    "https://microsoft.github.io/simplechat/deploy/manual/"
    "installing-and-deploying-application-code/#build-the-modern-ui"
)


def get_v2_build_root():
    """Return the absolute path of the compiled V2 bundle directory."""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), V2_BUILD_SUBDIR)


def get_v2_index_path():
    """Return the absolute path of the compiled V2 SPA shell."""
    return os.path.join(get_v2_build_root(), "index.html")


def is_v2_bundle_available():
    """Return True when the compiled V2 SPA shell exists on disk."""
    return os.path.isfile(get_v2_index_path())


def get_modern_ui_install_context():
    """Return what templates need to explain a deployment that has no compiled interface."""
    return {
        "modern_ui_installed": is_v2_bundle_available(),
        "modern_ui_setup_url": MODERN_UI_SETUP_URL,
    }
