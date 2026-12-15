#!/usr/bin/env python3
# test_orchestration_run24_usfs03_outputs.py
"""
Functional test for the earlier-output facts and binding rule on USFS-03's saved plans.
Version: 1.0.230
Implemented in: 1.0.230

This test ensures, on the scrubbed saved plans of USFS-03 in run 24 and run 23
(run24_usfs03_earlier_outputs.json), that the planner's facts for run 24 turn 4, rebuilt from
turns 1 to 3, name the map turn 3 drew and the result it was drawn from; that run 24's saved
turn 4 plan (the map action with no inputs) is refused by ``earlier_output_not_bound`` with both
named in the finding; and that run 23's saved turn 4 plan is admitted when the result it bound
is turn 3's map, the likely reading, and refused when it is turn 2's answer.
"""

import json
import os
import sys

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from test_support.earlier_outputs import build_runs  # noqa: E402

import functions_orchestration_context as context_module  # noqa: E402
import functions_orchestration_schema as schema  # noqa: E402
import functions_orchestration_services as services  # noqa: E402
from functions_orchestration_schema import PlanValidationError  # noqa: E402
from functions_orchestration_shown_outputs import result_alias  # noqa: E402

with open(os.path.join(TESTS_DIR, "run24_usfs03_earlier_outputs.json"), encoding="utf-8") as handle:
    FIXTURE = json.load(handle)


def _turn_four(runs_key, binding=None):
    """Turns 1 to 3 as saved runs, the facts turn 4 is planned with, and turn 4's saved plan."""
    extra = {"RUN23_TURN4_BINDING": FIXTURE["run23_turn4_binding"][binding]} if binding else None
    runs, references = build_runs(FIXTURE[runs_key], prefix=runs_key, resolve_extra=extra)
    earlier = [run for run in runs if run["turn_index"] < 3]
    offered = {
        result_alias(item): item for (turn, _step, _output), item in references.items() if turn < 4
    }
    facts = services.describe_result_aliases(offered, earlier)
    producers = schema.retained_result_producers(offered, facts["details"])
    plan = runs[3]["plan"]
    return earlier, references, facts, producers, plan


def _label(references):
    return {result_alias(item): f"t{turn}.{step}.{output}" for (turn, step, output), item in references.items()}


def test_run24_turn4_facts_name_the_map_and_what_it_was_drawn_from():
    earlier, references, facts, _producers, _plan = _turn_four("run24")
    labels = _label(references)
    map_alias = result_alias(references[(3, "render_azure_map", "prepared")])
    detail = facts["details"][map_alias]
    assert detail["made_by"] == {"action_ref": FIXTURE["action_ref"]}
    assert detail["shown_outputs"] == ["map"]
    assert [labels[item] for item in detail["made_from"]] == ["t3.extract_geometry.report"]
    turn3 = context_module.build_run_ledger(earlier)["runs"][-1]
    maps = [item for item in turn3["artifacts"] if item.get("kind") == "map"]
    assert [labels[item["result"]] for item in maps] == ["t3.render_azure_map.prepared"]
    assert [labels[item] for item in maps[0]["made_from"]] == ["t3.extract_geometry.report"]
    print("Run 24 turn 4 facts:", json.dumps({
        "map": labels[map_alias], **{
            name: ([labels[item] for item in value] if name == "made_from" else value)
            for name, value in detail.items() if name in ("made_by", "shown_outputs", "made_from")
        },
    }, sort_keys=True))


def test_run24_saved_turn4_plan_is_refused():
    _earlier, references, _facts, producers, plan = _turn_four("run24")
    label = next(step for step in plan["steps"] if step["capability_id"] == "action_invoke")
    assert label["inputs"] == {}
    with pytest.raises(PlanValidationError) as error:
        schema.validate_earlier_output_bindings(plan, producers)
    labels = _label(references)
    feedback = error.value.feedback
    assert error.value.rule == "earlier_output_not_bound"
    assert [labels[item["alias"]] for item in feedback["earlier_outputs"]] == ["t3.render_azure_map.prepared"]
    assert [labels[item] for item in feedback["earlier_outputs"][0]["made_from"]] == ["t3.extract_geometry.report"]
    print("Run 24 turn 4 plan refused:", error.value.rule, json.dumps({
        "step": feedback["step"],
        "earlier_outputs": [
            {"alias": labels[item["alias"]], "shown_outputs": item["shown_outputs"],
             "made_from": [labels[source] for source in item["made_from"]]}
            for item in feedback["earlier_outputs"]
        ],
    }, sort_keys=True))


def test_run23_saved_turn4_plan_is_admitted_when_it_bound_the_map():
    _earlier, _references, _facts, producers, plan = _turn_four("run23", "likely")
    schema.validate_earlier_output_bindings(plan, producers)


def test_run23_saved_turn4_plan_is_refused_if_it_bound_turn2s_answer():
    # Turn 2's answer is neither the map nor anything the map was drawn from. The saved alias
    # cannot be read back to its producer, so both readings are stated.
    _earlier, _references, _facts, producers, plan = _turn_four("run23", "other")
    with pytest.raises(PlanValidationError) as error:
        schema.validate_earlier_output_bindings(plan, producers)
    assert error.value.rule == "earlier_output_not_bound"
