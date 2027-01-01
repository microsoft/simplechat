# orchestration_attempt_modules.py
"""
The orchestration route and the two modules its recovery code moved to, seen as one.
Version: 1.0.413
Implemented in: 1.0.413

Until 1.0.413 the code that admits an attempt and follows a failed one lived in
``route_backend_orchestration``. It now lives in ``functions_orchestration_attempt_inputs`` and
``functions_orchestration_attempt_follow``. A test that replaces a name such as ``get_settings``
for "the route" means every one of the three modules that uses it, and a test that reads "the
route's" source means the code wherever it now is.

The two new modules read their Cosmos containers as ``config.<name>``. Replacing a container
replaces it on that ``config`` as well.
"""

import importlib
from pathlib import Path


APPLICATION = Path(__file__).resolve().parents[2] / "application" / "single_app"
MODULE_NAMES = (
    "route_backend_orchestration",
    "functions_orchestration_attempt_follow",
    "functions_orchestration_attempt_inputs",
)


class AttemptModules:
    """Reads a name from the first module that has it, and replaces it in every one that does.

    A name none of them has can be set too, on the route module alone, as before 1.0.413. pytest
    gets that far only with ``raising=False``: without it, a missing name fails the test. Such a
    patch changes nothing the three modules call, so
    ``test_orchestration_attempt_modules_helper.py`` lists each one and fails for a new one.
    """

    def __init__(self, modules):
        object.__setattr__(self, "_modules", tuple(modules))
        object.__setattr__(self, "_holders", {})

    def holds(self, name):
        """Whether one of the modules has this name now."""
        return any(name in vars(module) for module in self._readers(name))

    def _readers(self, name):
        """The modules, and for a Cosmos container the ``config`` they read it from."""
        if not (name.startswith("cosmos_") and name.endswith("_container")):
            return self._modules
        read_from = {id(vars(module)["config"]): vars(module)["config"] for module in self._modules if "config" in vars(module)}
        return (*self._modules, *read_from.values())

    def _holding(self, name):
        holders = self._holders.get(name)
        if holders is None:
            holders = tuple(module for module in self._readers(name) if name in vars(module))
            if not holders:
                raise AttributeError(f"none of {MODULE_NAMES} has {name!r}")
            self._holders[name] = holders
        return holders

    def __getattr__(self, name):
        return getattr(self._holding(name)[0], name)

    def __setattr__(self, name, value):
        # A name deleted for a test is put back where it was.
        known = name in self._holders or self.holds(name)
        for module in self._holding(name) if known else self._modules[:1]:
            setattr(module, name, value)

    def __delattr__(self, name):
        for module in self._holding(name):
            delattr(module, name)


def attempt_modules():
    """The three modules as they are imported now (call it where the route was imported)."""
    return AttemptModules(importlib.import_module(name) for name in MODULE_NAMES)


def attempt_source():
    """The source of the three modules, one after the other."""
    return "\n\n".join(
        (APPLICATION / f"{name}.py").read_text(encoding="utf-8") for name in MODULE_NAMES
    )
