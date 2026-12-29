# test_support/workspace_artifacts.py
"""The workspace artifact rules, for tests that run single functions out of the application's files.

``functions_documents`` and the document routes import these from ``functions_workspace_artifacts``. The
module needs nothing but the standard library, so a test gives its namespace the real ones.
"""

import importlib
import sys
from pathlib import Path


APP_ROOT = Path(__file__).resolve().parents[2] / "application" / "single_app"
NAMES = (
    "ArtifactOperationError", "apply_system_tags", "artifact_not_a_file_message", "check_artifact_update",
    "delete_artifact_source", "document_name_identity", "is_artifact_document", "is_system_tag",
    "rename_artifact_source", "without_artifacts", "without_saved_items_if_asked",
)


def workspace_artifact_names():
    """Every artifact rule by the name the application imports it under."""
    if str(APP_ROOT) not in sys.path:
        sys.path.insert(0, str(APP_ROOT))
    module = importlib.import_module("functions_workspace_artifacts")
    return {name: getattr(module, name) for name in NAMES}
