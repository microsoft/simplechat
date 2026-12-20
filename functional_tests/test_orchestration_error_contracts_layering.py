#!/usr/bin/env python3
# test_orchestration_error_contracts_layering.py
"""
Functional test for the orchestration error contracts that moved below the modules that use them.
Version: 1.0.404
Implemented in: 1.0.307

This test ensures that the planner client and its base error, the checkpoint error, and the
external directory and configuration errors each live in one module below the modules that use
them, that each moved definition has one copy, that the planner subclasses set their reason through
the base class without making it their code, that no application module imports a moved name
through its old module, that the output storage checks still recognise each error, and that the
five import layering links this change removed stay off the allow-list.
"""

import ast
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "application" / "single_app"
sys.path.insert(0, str(APP))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

REMOVED_LINKS = [
    ["functions_orchestration_artifacts", "functions_orchestration_checkpoints"],
    ["functions_orchestration_artifacts", "functions_orchestration_external_configuration"],
    ["functions_orchestration_artifacts", "functions_orchestration_external_identity"],
    ["functions_orchestration_models", "functions_orchestration_planner"],
    ["functions_source_review", "functions_orchestration_external_configuration"],
]
# New home: (the module it came from, the definitions that moved)
MOVED = {
    "functions_orchestration_planner_client": (
        "functions_orchestration_planner", {"PlannerError", "resolve_planner_client"}),
    "functions_orchestration_checkpoint_errors": (
        "functions_orchestration_checkpoints", {"CheckpointError"}),
    "functions_orchestration_external_identity_errors": (
        "functions_orchestration_external_identity",
        {"_SERVICE_ERRORS", "ExternalIdentityServiceError", "ExternalIdentityCancelledError"}),
    "functions_orchestration_external_configuration_contracts": (
        "functions_orchestration_external_configuration",
        {"EXTERNAL_ACQUISITION_VERSION", "_SERVICE_CODES", "ExternalConfigurationServiceError",
         "ExternalConfigurationCancelledError"}),
}
# Importers another part of the import layering work owns, left for that part to repoint. Each
# still gets the same object: its old module imports the name back for its own use.
LEFT_FOR_THEIR_OWNER = {
    ("functions_orchestration_recovery", "CheckpointError"),
}


def _tree(name):
    return ast.parse((APP / f"{name}.py").read_text(encoding="utf-8-sig"))


def _top_level_names(name):
    """The functions, classes and constants a module defines itself, not the names it imports."""
    names = set()
    for node in _tree(name).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names |= {target.id for target in targets if isinstance(target, ast.Name)}
    return names


def _imports(name):
    nodes = list(ast.walk(_tree(name)))
    return {node.module for node in nodes if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in nodes if isinstance(node, ast.Import) for alias in node.names
    }


def test_the_removed_links_stay_off_the_allow_list():
    layers = json.loads((ROOT / "functional_tests" / "import_layers.json").read_text(encoding="utf-8"))
    # The guard has no allow-list since stage 9; an upward link fails test_import_layering.
    assert "allowed_links" not in layers


def test_the_model_resolver_and_output_checks_do_not_import_their_callers():
    assert "functions_orchestration_planner" not in _imports("functions_orchestration_models")
    for module in (
        "functions_orchestration_checkpoints", "functions_orchestration_external_configuration",
        "functions_orchestration_external_identity",
    ):
        assert module not in _imports("functions_orchestration_artifacts"), module
    assert "functions_orchestration_external_configuration" not in _imports("functions_source_review")


@pytest.mark.parametrize("module", sorted(MOVED))
def test_each_moved_definition_has_one_copy(module):
    """An error class defined twice would not be caught by a handler that names its other copy."""
    came_from, names = MOVED[module]
    assert names <= _top_level_names(module)
    assert names.isdisjoint(_top_level_names(came_from))
    assert came_from not in _imports(module)


def test_no_module_imports_a_moved_name_through_its_old_module():
    """A patch of the old module's copy would not reach a caller that uses the new module."""
    moved = {module: (came_from, _top_level_names(module)) for module, (came_from, _names) in MOVED.items()}
    homes = set(MOVED) | {came_from for came_from, _names in MOVED.values()}
    found = []
    for path in sorted(APP.rglob("*.py")):
        stem = path.relative_to(APP).with_suffix("").as_posix().replace("/", ".")
        if stem in homes:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            for came_from, names in moved.values():
                if node.module == came_from:
                    found += [(stem, alias.name) for alias in node.names if alias.name in names]
    assert set(found) == LEFT_FOR_THEIR_OWNER


def test_the_output_checks_still_recognise_each_error():
    from functions_orchestration_artifacts import (
        external_authority_failure, external_identity_failure, output_storage_failure,
    )
    from functions_orchestration_checkpoint_errors import CheckpointError
    from functions_orchestration_external_configuration import (
        ExternalConfigurationCancelledError, ExternalConfigurationServiceError,
    )
    from functions_orchestration_external_identity import ExternalIdentityCancelledError, ExternalIdentityServiceError

    stored = CheckpointError("checkpoint_storage_unavailable")
    assert output_storage_failure(stored) is stored
    wrapped = PermissionError("refused")
    wrapped.__cause__ = stored
    assert output_storage_failure(wrapped) is stored
    assert output_storage_failure(CheckpointError()) is None

    directory = ExternalIdentityServiceError("external_identity_timeout")
    assert external_identity_failure(directory) == (directory, directory.code, directory.retryable is True)
    cancelled = ExternalIdentityCancelledError()
    assert external_identity_failure(cancelled) == (cancelled, "output_cancelled", False)

    configuration = ExternalConfigurationServiceError("external_configuration_metadata_invalid")
    assert external_identity_failure(configuration) is None
    assert external_authority_failure(configuration) == (
        configuration, configuration.code, configuration.retryable is True)
    stopped = ExternalConfigurationCancelledError()
    assert external_authority_failure(stopped) == (stopped, "output_cancelled", False)


def test_the_planner_errors_share_the_one_base_class():
    from functions_orchestration_planner import ConversationResolutionError, PlannerError, PlannerResponseError
    from functions_orchestration_planner_client import PlannerError as client_error

    assert PlannerError is client_error
    for subclass in (PlannerResponseError, ConversationResolutionError):
        assert issubclass(subclass, client_error)


def test_the_planner_subclasses_set_their_reason_through_the_base_class():
    """The base class sets ``reason``; a subclass reason never becomes the client-facing code."""
    from functions_orchestration_planner import ConversationResolutionError, PlannerError, PlannerResponseError

    cut = PlannerResponseError("length", finish_reason="length", completion_tokens=5)
    assert (cut.reason, cut.code, cut.finish_reason, cut.completion_tokens) == ("length", None, "length", 5)
    assert cut.message == "The model did not return a complete response."
    resolution = ConversationResolutionError(reason="planner_unavailable", attempts=2)
    assert (resolution.reason, resolution.code, resolution.attempts) == ("planner_unavailable", None, 2)
    assert ConversationResolutionError().reason == "invalid_resolution"
    assert PlannerError("unplanned", reason="no_route").code == "no_route"
    assert PlannerError("unplanned", reason="no_route", code="other").code == "other"
    for subclass in (PlannerResponseError, ConversationResolutionError):
        init = next(node for node in ast.walk(ast.parse(Path(sys.modules[subclass.__module__].__file__).read_text(encoding="utf-8")))
                    if isinstance(node, ast.ClassDef) and node.name == subclass.__name__)
        assigned = {
            target.attr for node in ast.walk(init) if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Attribute)
        }
        assert not assigned & {"message", "reason", "code", "stage", "rule", "attempt"}, subclass.__name__


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
