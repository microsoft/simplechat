# screening_bindings.py
"""Patch a Content Screening name everywhere the application binds that same object.

Import layering part C moved the scan pipeline, the job runner and the review decisions into
``content_screening.document_scans`` and the job lease fence into ``content_screening.job_fence``.
Those modules import the service, jobs and review helpers they call by name, so a test that
replaces ``service._save_scan`` must also replace the composer's own binding of it, or the moved
code keeps calling the original. ``patch_bound`` follows the bindings by identity: it replaces the
name on the module the test names and every screening module attribute that is the same object.

    patch_bound(monkeypatch, service, "_save_scan", crash)
    stack.enter_context(patch_bound_object(service, "_settings", return_value={...}))

Version: 1.0.413
"""

from contextlib import ExitStack, contextmanager
import importlib
from unittest.mock import DEFAULT, patch


SCREENING_MODULES = (
    "content_screening.service",
    "content_screening.jobs",
    "content_screening.reviews",
    "content_screening.job_fence",
    "content_screening.document_scans",
)


def _bindings(module, name):
    """Return ``(module, name)`` first, then every other screening module attribute bound to that object.

    A module may bind it under another name: the composer imports the service's ``_log`` as
    ``_service_log``.
    """
    original = getattr(module, name)
    # A constant (a number, a string) is only the same binding under the same name: equal small
    # values are often the same object without one being imported from the other.
    aliased = callable(original)
    found = [(module, name)]
    for module_name in SCREENING_MODULES:
        other = importlib.import_module(module_name)
        if other is module:
            continue
        found.extend(
            (other, attribute) for attribute, value in vars(other).items()
            if value is original and (attribute == name or aliased)
        )
    return found


def patch_bound(patcher, module, name, value):
    """Replace ``name`` through ``patcher.setattr`` (a pytest ``monkeypatch``) wherever it is bound."""
    for holder, attribute in _bindings(module, name):
        patcher.setattr(holder, attribute, value)


@contextmanager
def patch_bound_object(module, name, new=DEFAULT, **kwargs):
    """Like ``unittest.mock.patch.object``; every binding of the object gets the same replacement."""
    (first, first_name), *others = _bindings(module, name)
    with ExitStack() as stack:
        replacement = stack.enter_context(patch.object(first, first_name, new, **kwargs))
        for holder, attribute in others:
            stack.enter_context(patch.object(holder, attribute, replacement))
        yield replacement
