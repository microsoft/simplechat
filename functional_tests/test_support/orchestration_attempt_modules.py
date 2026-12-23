# orchestration_attempt_modules.py
"""
The orchestration route and the two modules its recovery code moved to, seen as one.
Version: 1.0.426
Implemented in: 1.0.426

Until 1.0.426 the code that admits an attempt and follows a failed one lived in
``route_backend_orchestration``. It now lives in ``functions_orchestration_attempt_inputs`` and
``functions_orchestration_attempt_follow``. A test that replaces a name such as ``get_settings``
for "the route" means every one of the three modules that uses it, and a test that reads "the
route's" source means the code wherever it now is.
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
    """Reads a name from the first module that has it, and replaces it in every one that does."""

    def __init__(self, modules):
        object.__setattr__(self, "_modules", tuple(modules))
        object.__setattr__(self, "_holders", {})

    def _holding(self, name):
        holders = self._holders.get(name)
        if holders is None:
            holders = tuple(module for module in self._modules if name in vars(module))
            if not holders:
                raise AttributeError(f"none of {MODULE_NAMES} has {name!r}")
            self._holders[name] = holders
        return holders

    def __getattr__(self, name):
        return getattr(self._holding(name)[0], name)

    def __setattr__(self, name, value):
        for module in self._holding(name):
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
