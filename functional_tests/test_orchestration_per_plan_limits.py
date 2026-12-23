#!/usr/bin/env python3
# test_orchestration_per_plan_limits.py
"""
Functional test for per-plan capability limits.
Version: 1.0.209
Implemented in: 1.0.209

This test ensures that a capability keeps a per-plan step count only when each extra step spends
something the person agrees to or acts outside the conversation (generated images, workflow
proposals, workflow runs, hand-offs, sending to another conversation). Every capability that only
reads, searches, inspects, calculates, merges or composes is bounded by the plan's step budget and
run time, with no count of its own (run 23: "why any limit beyond the step limit?"). A per-step
document refusal never names a per-plan count that does not exist.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = ROOT / "application" / "single_app"
for _path in (APP_ROOT, ROOT / "functional_tests"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import pytest  # noqa: E402

from test_orchestration_agent_steps_bounded_by_plan_limit import modules  # noqa: E402,F401
from test_support.versioning import assert_app_version_at_least  # noqa: E402


MINIMUM_VERSION = "1.0.209"
# The capabilities that keep a count, and why each one does.
KEPT = {
    "generate_image": "each image is a generation the person pays for and sees on the plan card",
    "workflow_propose": "each step proposes a workflow the person decides on",
    "workflow_run": "each step starts a saved workflow outside this conversation",
    "workflow_handoff": "a hand-off is one run outside this conversation that the person accepts",
    "conversation_send": "each step posts into another conversation",
}


def test_only_capabilities_that_spend_or_act_keep_a_per_plan_count(modules):
    registry = modules.registry
    counted = {
        capability["id"]: capability["max_per_plan"] for capability in registry.CAPABILITY_REGISTRY
        if capability["max_per_plan"] is not None
    }
    assert set(counted) == set(KEPT), counted
    assert counted["generate_image"] == registry.MAX_GENERATED_IMAGES_PER_PLAN
    assert counted["workflow_run"] == registry.WORKFLOW_RUNS_MAX_PER_PLAN
    for capability_id in ("workflow_propose", "workflow_handoff", "conversation_send"):
        assert counted[capability_id] == 1
    source = (APP_ROOT / "functions_orchestration_registry.py").read_text(encoding="utf-8")
    assert source.count("# Kept (1.0.209):") == len(KEPT)


@pytest.mark.parametrize("capability_id", [
    "document_inspect", "document_search", "graph_query", "document_analyze", "document_compare", "tabular_analyze",
    "tabular_inspect", "tabular_merge", "document_merge", "web_search", "url_fetch", "deep_research",
    "workflow_results", "conversation_search", "conversation_read", "compose", "agent_invoke",
    "action_invoke",
])
def test_reading_and_computing_have_no_count(modules, capability_id):
    capability = modules.registry.get_capability(capability_id)
    assert capability["max_per_plan"] is None
    projection = modules.registry.build_planner_capability_projection([capability])
    assert projection[0]["max_per_plan"] is None


def test_a_saved_checkpoint_keeps_the_count_its_step_was_recorded_with():
    """A checkpoint saved before the counts were removed still matches its step.

    The step fingerprint holds the capability's per-plan count, so it keeps the recorded value of
    every count removed in 1.0.208 and 1.0.209; the pinned legacy fingerprint in
    test_orchestration_relational_results.py proves one of them end to end.
    """
    source = (APP_ROOT / "functions_orchestration_checkpoints.py").read_text(encoding="utf-8")
    start = source.index("CHECKPOINT_RECORDED_MAX_PER_PLAN = {")
    recorded = eval(source[source.index("{", start):source.index("}", start) + 1])  # noqa: S307
    assert recorded == {
        "document_inspect": 4, "document_search": 3, "document_analyze": 2, "document_compare": 1,
        "tabular_analyze": 2, "tabular_inspect": 2, "tabular_merge": 2, "document_merge": 2,
        "web_search": 2, "url_fetch": 1, "deep_research": 1, "workflow_results": 2,
        "conversation_search": 2, "conversation_read": 2,
    }
    assert not set(recorded) & set(KEPT)
    assert "capability_binding['max_per_plan'] = CHECKPOINT_RECORDED_MAX_PER_PLAN[" in source


def test_a_per_step_refusal_names_no_count_that_does_not_exist(modules):
    source = (APP_ROOT / "functions_orchestration_schema.py").read_text(encoding="utf-8")
    assert "if capability['max_per_plan'] is not None else {})" in source


def test_version_is_at_least_the_fix_release():
    assert_app_version_at_least(MINIMUM_VERSION)


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
