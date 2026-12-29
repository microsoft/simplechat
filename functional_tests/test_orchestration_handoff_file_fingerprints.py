#!/usr/bin/env python3
# test_orchestration_handoff_file_fingerprints.py
"""
Functional test for step fingerprints across the hand-off files upgrade.
Version: 1.0.423
Implemented in: 1.0.210

This test ensures that a plan step saved before hand-offs could make files keeps the fingerprint
it was saved with, so its checkpoint still matches it after the upgrade: a saved workflow_handoff
step with no outputs, and a compose step, fingerprint exactly as on 1.0.209 (the pinned values
were computed on 1.0.209's own code), and revalidating the saved plan links no deliverable to the
hand-off step.
"""

import importlib
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parent))

# Computed with 1.0.209 (Development before this change) for the steps below.
RECORDED = {
    "handoff": "420c80f8e2844a90d0df7d7ba8cfa56e52a84d90936673647cd39b324951e417",
    "compose": "e44a0124995f4f5946d299caf794cb049e3eb4d1b93698b6312671b79d747cf3",
}
HANDOFF_STEP = {
    "step_id": "handoff", "capability_id": "workflow_handoff", "role": "reason", "enabled": True,
    "optional": False, "depends_on": [], "inputs": {}, "delivers": [],
    "outputs": [{"name": "handoff", "kind": "structured-v1"}],
    "arguments": {"blueprint": {
        "name": "Review contracts", "loop": {"source": "documents", "documents": ["doc-a", "doc-b"]},
        "tasks": [{"title": "Review one", "instructions": "Review this contract."},
                  {"title": "Report", "instructions": "Write the report."}],
    }},
}
COMPOSE_STEP = {
    "step_id": "answer", "capability_id": "compose", "role": "reason", "enabled": True, "optional": False,
    "depends_on": [], "inputs": {}, "delivers": ["answer"],
    "outputs": [{"name": "answer", "kind": "markdown-v1"}],
    "arguments": {"instructions": "Answer the question."},
}
SETTINGS = {"enable_chat_orchestration": True}


def _context():
    return SimpleNamespace(
        task_results={}, result_aliases={}, selected_document_ids=[], model_context={}, memory_context=None,
        binding_contract=1,  # A run saved before 1.0.423 is compared as it was saved.
    )


def _fingerprint(step):
    checkpoints = importlib.import_module("functions_orchestration_checkpoints")
    return checkpoints.step_input_fingerprint(step, _context(), "recorded", settings=SETTINGS)


@pytest.mark.parametrize(("name", "step"), [("handoff", HANDOFF_STEP), ("compose", COMPOSE_STEP)])
def test_a_step_saved_before_the_upgrade_keeps_its_fingerprint(name, step):
    assert _fingerprint(deepcopy(step)) == RECORDED[name]


def test_revalidating_a_saved_hand_off_plan_leaves_its_step_as_saved():
    deliverables = importlib.import_module("functions_orchestration_deliverables")
    steps = [deepcopy(HANDOFF_STEP)]
    # A saved plan is revalidated without availability; a hand-off saved then has no outputs.
    deliverables.compile_deliverables([], steps)
    # Nothing is linked to it: its outputs, the only source of a hand-off's delivers, are absent.
    assert steps[0].get("delivers", []) == []


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
