#!/usr/bin/env python3
# test_workflow_next_look_field.py
"""
Functional test for the next look time a waiting workflow's record carries.
Version: 1.0.421
Implemented in: 1.0.421

This test ensures that ``runtime_not_before`` belongs to the runtime: an editor's save neither
loses nor sets it, it is no part of the definition's revision, and the store's three writers keep
their behaviour on the SDK's own response documents.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "application" / "single_app"))

# Import the store after adding the worktree modules.
from azure.cosmos._cosmos_responses import CosmosDict
from functions_workflow_definition_store import (
    create_workflow_definition_record_if_absent, save_workflow_definition_record, update_workflow_runtime_record,
)
from functions_workflow_definitions import workflow_definition_revision
from test_support.orchestration_revisions import AtomicMemoryContainer


DUE = "2030-01-01T12:00:05+00:00"


def stored():
    container = AtomicMemoryContainer("user_id")
    created, is_new = create_workflow_definition_record_if_absent(container, "owner", {
        "id": "workflow", "user_id": "owner", "name": "Briefing", "task_prompt": "Write it.", "is_enabled": True,
    })
    assert is_new and created["definition_revision"]
    assert isinstance(container.read_item(item="workflow", partition_key="owner"), CosmosDict)
    return container


def test_an_editors_save_neither_loses_nor_sets_the_next_look():
    container = stored()
    before = container.read_item(item="workflow", partition_key="owner")
    updated = update_workflow_runtime_record(
        container, "owner", "workflow", {"runtime_not_before": DUE, "status": "waiting_output"}, DUE,
    )
    assert updated["runtime_not_before"] == DUE
    assert updated["definition_revision"] == workflow_definition_revision(before)
    existing = dict(container.read_item(item="workflow", partition_key="owner"))
    draft = {**{key: value for key, value in existing.items() if not key.startswith("_")}, "name": "Daily briefing",
             "runtime_not_before": "2099-01-01T00:00:00+00:00"}
    saved = save_workflow_definition_record(container, "owner", draft, existing)
    assert saved["name"] == "Daily briefing" and saved["runtime_not_before"] == DUE
    assert saved["status"] == "waiting_output"


def test_creating_the_same_workflow_again_returns_the_one_there():
    container = stored()
    again, is_new = create_workflow_definition_record_if_absent(
        container, "owner", {"id": "workflow", "user_id": "owner", "name": "Another"},
    )
    assert not is_new and again["name"] == "Briefing"


def test_a_field_the_runtime_does_not_own_is_refused():
    with pytest.raises(ValueError):
        update_workflow_runtime_record(stored(), "owner", "workflow", {"name": "Another"}, DUE)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
