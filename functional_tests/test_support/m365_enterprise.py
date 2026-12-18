# m365_enterprise.py
"""The Enterprise Connections bound that functional tests run under.

Version: 1.0.293
Implemented in: 0.261.557
Updated in: 1.0.293 (every caller is also admitted past the M365User app role requirement)

Admin Settings > Enterprise Connections turns each Microsoft 365 source on by an enabled
global action, and every personal, group and global Microsoft 365 action runs only inside
that bound (functions_m365_enterprise.py). The offline Cosmos store starts with no global
actions, so without this every Microsoft 365 test would run in an organization that has
turned everything off.

The plugin below gives each test an organization that has turned every operation of every
source on and admits every caller whatever their app roles, which is what tests written
before the switches and the M365User requirement assumed, whether the test
imported the Microsoft 365 modules before it ran or imports them while it runs. A test
that starts a fresh Python process sets the same policy there itself. A test of the switches
themselves marks itself ``@pytest.mark.m365_enterprise_policy`` and reads the real policy,
or sets the one it needs with ``set_m365_source_policy``.
"""

import importlib.abc
import importlib.util
import sys

import pytest

MODULE = "functions_m365_enterprise"


def all_m365_operations_policy():
    """{source: every function name} for the typed actions and the legacy Microsoft Graph action."""
    from functions_m365_operations import (
        M365_ACTION_DEFINITIONS,
        M365_LEGACY_OPERATION_SOURCES,
    )

    policy = {}
    for definition in M365_ACTION_DEFINITIONS.values():
        policy.setdefault(definition["source"], set()).update(
            item["function_name"] for item in definition["capabilities"]
        )
    for function_name, source in M365_LEGACY_OPERATION_SOURCES.items():
        policy.setdefault(source, set()).add(function_name)
    return {source: frozenset(functions) for source, functions in policy.items()}


def set_m365_source_policy(monkeypatch, policy):
    """Make the organization allow exactly ``policy`` ({source: function names}) for one test.

    Every caller is admitted too, so the bound does not depend on the settings store or on
    the session's roles; a test of the M365User requirement marks itself and sets neither.
    """
    import functions_m365_enterprise

    frozen = {source: frozenset(functions) for source, functions in policy.items()}
    monkeypatch.setattr(functions_m365_enterprise, "_read_source_policy", lambda: frozen)
    monkeypatch.setattr(functions_m365_enterprise, "_caller_admitted", lambda: True)
    functions_m365_enterprise.forget_m365_source_policy()
    return frozen


class _PolicyOnImport(importlib.abc.MetaPathFinder):
    """Set the policy when a test first imports functions_m365_enterprise itself.

    Many tests import the Microsoft 365 modules inside the test, after this fixture ran,
    and importing them here for every test would load them into tests that stub them.
    """

    def __init__(self, monkeypatch):
        self.monkeypatch = monkeypatch

    def find_spec(self, name, path=None, target=None):
        if name != MODULE:
            return None
        sys.meta_path.remove(self)
        spec = importlib.util.find_spec(name)
        if spec is None or spec.loader is None:
            return spec
        loader, monkeypatch = spec.loader, self.monkeypatch

        class SetPolicyAfterExec(importlib.abc.Loader):
            def create_module(self, spec):
                return loader.create_module(spec)

            def exec_module(self, module):
                loader.exec_module(module)
                sys.modules[MODULE] = module
                set_m365_source_policy(monkeypatch, all_m365_operations_policy())

        spec.loader = SetPolicyAfterExec()
        return spec


class M365EnterprisePolicyPlugin:
    @pytest.fixture(autouse=True)
    def _m365_enterprise_sources_on(self, request):
        # Its own MonkeyPatch, not the test's ``monkeypatch`` fixture: requesting that here
        # would set it up before the test file's own autouse fixtures, so the test's patches
        # would be undone only after those fixtures' teardown ran against them.
        if request.node.get_closest_marker("m365_enterprise_policy"):
            yield
            return
        patch = pytest.MonkeyPatch()
        finder = None
        try:
            if MODULE in sys.modules:
                set_m365_source_policy(patch, all_m365_operations_policy())
            else:
                finder = _PolicyOnImport(patch)
                sys.meta_path.insert(0, finder)
            yield
        finally:
            if finder is not None and finder in sys.meta_path:
                sys.meta_path.remove(finder)
            patch.undo()


def register(config):
    config.addinivalue_line(
        "markers",
        "m365_enterprise_policy: read the real Enterprise Connections bound instead of every source on",
    )
    config.pluginmanager.register(M365EnterprisePolicyPlugin(), "m365-enterprise-policy")
