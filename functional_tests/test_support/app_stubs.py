# app_stubs.py
"""Import application modules in tests without standing up Azure clients.

``config.py`` builds a Cosmos client at import time, so any module that reaches
it transitively -- directly or through ``functions_settings`` and
``functions_activity_logging`` -- cannot be imported by a functional test on a
developer machine.

``test_terms_of_use.py`` solved this by installing stub modules in
``sys.modules`` before importing the module under test. This centralises that
approach so several tests can share it, and so the stub surface is described in
one place rather than drifting between copies.

Only the seams that keep a pure-logic module from importing are stubbed. A test
that needs real behaviour from one of these dependencies should not be using
this helper.

Version: 1.0.206
Workflow diagnostic import surface updated in: 0.261.140
Workflow creation activity stub added in: 0.261.207
Managed CA trust resolver added in: 0.261.485
Real module values for stubs added in: 0.261.497
enabled_required gate added in: 1.0.206
"""

import ast
import functools
import importlib
import sys
import types
from contextlib import contextmanager
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
APP_ROOT = REPO_ROOT / "application" / "single_app"

_MISSING = object()


@functools.lru_cache(maxsize=1)
def _load_real_ca_trust_resolver():
    # Deferred so the CA module loads only when a test reaches Custom transport trust.
    from model_endpoint_ca_bundles import ManagedCABundle, normalize_ca_bundle_reference

    source_path = APP_ROOT / "functions_settings.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8-sig"))
    node = next(
        item for item in tree.body
        if isinstance(item, ast.FunctionDef) and item.name == "resolve_model_endpoint_ca_trust"
    )

    def registry_unavailable(_settings):
        raise AssertionError("Managed CA bundles require the real functions_settings registry.")

    namespace = {
        "ManagedCABundle": ManagedCABundle,
        "normalize_ca_bundle_reference": normalize_ca_bundle_reference,
        "get_model_endpoint_ca_bundle_registry": registry_unavailable,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(source_path), "exec"), namespace)
    return namespace["resolve_model_endpoint_ca_trust"]


def resolve_model_endpoint_ca_trust(endpoint, settings, legacy_path):
    """Run the real inherited/public trust resolver; managed bundles fail loudly here."""
    return _load_real_ca_trust_resolver()(endpoint, settings, legacy_path)


def _enabled_required(settings_module, setting_key):
    """The real functions_settings.enabled_required gate, reading the stub's settings."""
    def decorator(function):
        @functools.wraps(function)
        def wrapper(*args, **kwargs):
            if not settings_module.get_settings().get(setting_key, False):
                from flask import jsonify

                setting_key_as_statement = setting_key.replace("_", " ").title()
                return jsonify({"error": f"{setting_key_as_statement} is disabled."}), 400
            return function(*args, **kwargs)
        return wrapper
    return decorator


def _build_stub_modules():
    """Return the stand-in modules that break the import chain to config.py."""
    activity_logging = types.ModuleType("functions_activity_logging")
    activity_logging.log_terms_of_use_accepted = lambda **payload: None
    activity_logging.log_terms_of_use_declined = lambda **payload: None
    activity_logging.log_general_admin_action = lambda **payload: None
    activity_logging.log_governance_change = lambda **payload: None
    activity_logging.log_web_search_consent_acceptance = lambda **payload: None
    # route_backend_orchestration imports it for accepted workflow proposals.
    activity_logging.log_workflow_creation = lambda **payload: None
    # And this one for an applied revision of a workflow chat created (1.0.326).
    activity_logging.log_workflow_update = lambda **payload: None
    activity_logging.log_agent_run = lambda **payload: None

    appinsights = types.ModuleType("functions_appinsights")
    appinsights.log_event = lambda *args, **kwargs: None
    appinsights.workflow_log_context = lambda **kwargs: {}
    # Several modules import this alongside log_event. Without it the import fails, and a
    # caller that lazily imports such a module reads that failure as the capability being
    # unavailable -- which is correct behaviour but makes the module untestable here.
    appinsights.debug_print = lambda *args, **kwargs: None
    appinsights.is_debug_enabled = lambda *args, **kwargs: False
    # route_backend_orchestration imports it to describe an unexpected failure.
    appinsights.exception_log_fields = lambda exc, **kwargs: {"error_type": type(exc).__name__}
    # functions_orchestration_execution imports it to record each chat turn's outcome.
    appinsights.log_chat_execution_outcome = lambda **kwargs: None
    # The plugin invocation logger imports it; an agent's interactive kernel loads that logger
    # with the decline function (1.0.59). ``None`` makes the logger use the standard logger.
    appinsights.get_appinsights_logger = lambda *args, **kwargs: None

    settings = types.ModuleType("functions_settings")
    settings.get_settings = lambda: {}
    settings.update_settings = lambda payload: True
    settings.get_user_settings = lambda user_id: {"id": user_id, "settings": {}}
    settings.update_user_settings = lambda user_id, payload: True
    settings.sanitize_settings_for_user = lambda values: dict(values or {})
    # Custom transport runtimes import this lazily when they build a guarded client.
    settings.resolve_model_endpoint_ca_trust = resolve_model_endpoint_ca_trust
    # Route modules decorate handlers with it when they register. functions_authentication
    # no longer passes it on through its star import (1.0.206), so the stub supplies it.
    settings.enabled_required = functools.partial(_enabled_required, settings)

    return {
        "functions_activity_logging": activity_logging,
        "functions_appinsights": appinsights,
        "functions_settings": settings,
    }


@contextmanager
def stubbed_app_imports():
    """Temporarily install the stub modules and put the app root on sys.path."""
    added_path = str(APP_ROOT) not in sys.path
    if added_path:
        sys.path.insert(0, str(APP_ROOT))

    stubs = _build_stub_modules()
    originals = {}
    for name, module in stubs.items():
        originals[name] = sys.modules.get(name, _MISSING)
        sys.modules[name] = module

    try:
        yield
    finally:
        for name, original in originals.items():
            if original is _MISSING:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original


def import_app_module(module_name):
    """Import an application module with the Azure-dependent seams stubbed.

    The module is removed from ``sys.modules`` afterwards so a later import in
    the same process, made without stubs, is not served the stubbed copy.
    """
    with stubbed_app_imports():
        previously_loaded = module_name in sys.modules
        module = importlib.import_module(module_name)
        if not previously_loaded:
            sys.modules.pop(module_name, None)
        return module


def real_module_values(module_name):
    """Every public name a real application module defines, for a stub to start from.

    The test process imports ``config.py`` against in-memory Cosmos (``offline_cosmos``), so
    application modules import for real. A stub built from these values has every name the app
    imports, and a test overrides only the ones it controls. A stub another test left in
    ``sys.modules`` is never read: the real module is imported in its place and the stub is
    put back.
    """
    return {name: value for name, value in vars(_real_module(module_name)).items() if not name.startswith("__")}


def overlay_real_modules(stubs):
    """Lay each stub module over its real module: real names first, the stub's values on top."""
    overlaid = {}
    for module_name, stub in stubs.items():
        module = types.ModuleType(module_name)
        module.__dict__.update(real_module_values(module_name))
        module.__dict__.update({name: value for name, value in vars(stub).items() if not name.startswith("__")})
        overlaid[module_name] = module
    return overlaid


def _is_application_stub(module_name, module):
    """A stand-in (no source file) for a module that exists under application/single_app."""
    if module is None or getattr(module, "__file__", None):
        return False
    relative = Path(*module_name.split("."))
    return (APP_ROOT / relative.with_suffix(".py")).is_file() or (APP_ROOT / relative / "__init__.py").is_file()


@functools.lru_cache(maxsize=None)
def _real_module(module_name):
    current = sys.modules.get(module_name)
    if current is not None and getattr(current, "__file__", None):
        return current
    # Stand-ins installed by the calling test are set aside, so the real module binds real
    # dependencies; they are put back afterwards, so the test still sees its own.
    stand_ins = {name: module for name, module in list(sys.modules.items()) if _is_application_stub(name, module)}
    for name in stand_ins:
        del sys.modules[name]
    try:
        return importlib.import_module(module_name)
    finally:
        sys.modules.update(stand_ins)


@contextmanager
def stubbed_config(**values):
    """Stand in for ``config`` so a module that reads a few constants can import.

    ``config.py`` builds a Cosmos client at module scope, which is why nothing
    that imports it can be loaded in a test process. A module that only needs a
    handful of constants from it -- ``functions_mcp_server_config`` needs five --
    can be imported for real against a stub carrying exactly those, which is
    worth doing when the point of the test is to exercise that module's actual
    behaviour rather than to read its source.

    Every name the module asks for must be supplied. A missing one raises at
    import, rather than silently producing a module that behaves differently
    from the deployed one.
    """
    config = types.ModuleType("config")
    for name, value in values.items():
        setattr(config, name, value)

    original = sys.modules.get("config", _MISSING)
    sys.modules["config"] = config
    try:
        with stubbed_app_imports():
            yield
    finally:
        if original is _MISSING:
            sys.modules.pop("config", None)
        else:
            sys.modules["config"] = original
