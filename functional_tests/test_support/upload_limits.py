# upload_limits.py
"""Load the real upload limits module for a test that stubs ``config`` and ``functions_settings``.

The extension sets and limit constants are read from the application's source, so a test runs the
limits a deployment has. ``functions_upload_limits`` and its two dependencies are never left in
``sys.modules``: a fixture that needs the module there installs the returned one itself.

Version: 1.0.343
Implemented in: 1.0.343
"""

import ast
import functools
import importlib.util
import sys
from types import ModuleType

from test_support.app_stubs import APP_ROOT

_EXTENSION_SETS = {
    "AUDIO_EXTENSIONS", "DOCUMENT_EXTENSIONS", "GEOSPATIAL_EXTENSIONS", "IMAGE_EXTENSIONS",
    "ONENOTE_EXTENSIONS", "TABULAR_EXTENSIONS", "VIDEO_EXTENSIONS",
}
_SETTINGS_NAMES = {
    "DEFAULT_MAX_FILE_SIZE_MB", "MAX_FILE_SIZE_MB_CEILING", "UPLOAD_CATEGORY_LIMIT_DEFAULTS",
    "get_max_file_size_bytes", "get_max_file_size_mb", "is_geotiff_processing_enabled", "normalize_upload_limit_mb",
}


def _defined_name(node):
    if isinstance(node, ast.FunctionDef):
        return node.name
    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id
    return None


def _partial_module(name, names):
    """A module holding only the named top-level definitions of an application module."""
    tree = ast.parse((APP_ROOT / f"{name}.py").read_text(encoding="utf-8"))
    tree.body = [node for node in tree.body if _defined_name(node) in names]
    module = ModuleType(name)
    exec(compile(tree, f"{name}.py", "exec"), vars(module))  # noqa: S102
    return module


@functools.lru_cache(maxsize=1)
def load_upload_limits():
    """The real functions_upload_limits module, bound to the application's own constants."""
    dependencies = {
        "config": _partial_module("config", _EXTENSION_SETS),
        "functions_settings": _partial_module("functions_settings", _SETTINGS_NAMES),
    }
    originals = {name: sys.modules.get(name) for name in dependencies}
    sys.modules.update(dependencies)
    try:
        spec = importlib.util.spec_from_file_location(
            "functions_upload_limits", APP_ROOT / "functions_upload_limits.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        for name, original in originals.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original
