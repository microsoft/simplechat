#!/usr/bin/env python3
# test_orchestration_run25_offer_lineage.py
"""
Functional test for earlier results offered with everything they were made from.
Version: 1.0.413
Implemented in: 1.0.250

This test ensures, on the scrubbed saved turns of FEMA-02, FDA-10 and USFS-08 in run 25
(run25_offer_lineage.json), that a follow-up whose request names only the last turn is offered
the records that turn's answer was written from, and that the answer names them in
``made_from``; that the lineage is followed by result to its end, within the run limit, with
selected runs first and a typed count when something is left out; that a run outside a fresh
content review, or whose turn is hidden, is never offered; and that the plan rule
``earlier_output_not_bound`` follows the lineage through a composed answer.
"""

import importlib
import json
import os
import sys
from types import SimpleNamespace

import pytest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.append(TESTS_DIR)

from test_support.orchestration_attempt_modules import attempt_modules
from test_support.earlier_outputs import CONVERSATION_ID, USER_ID, build_runs  # noqa: E402
from test_support.offline_bootstrap import offline_app_imports  # noqa: E402

import functions_orchestration_schema as schema  # noqa: E402
import functions_orchestration_services as services  # noqa: E402
from functions_orchestration_shown_outputs import result_alias  # noqa: E402

with open(os.path.join(TESTS_DIR, "run25_offer_lineage.json"), encoding="utf-8") as handle:
    CASES = json.load(handle)["cases"]

# The records the third turn needed and was not offered, and what else its answer was made from.
EARLIER_RECORDS = {
    "FEMA-02": ("@1.calculate_usable_space.records", 4),
    "FDA-10": ("@1.analyze_quality_narratives.findings", 61),
    "USFS-08": ("@1.calculate_scheduler_conflicts.records", 33),
}
OFFER_SIZES = {"FEMA-02": (1, 5), "FDA-10": (2, 11), "USFS-08": (1, 6)}


class Results:
    """The result reader's admission: opens every result except the ones refused."""

    access = SimpleNamespace(user_id=USER_ID, conversation_id=CONVERSATION_ID)

    def __init__(self, refused=()):
        self.refused, self.opened = set(refused), []

    def open_result(self, reference, **_options):
        self.opened.append(result_alias(reference))
        if result_alias(reference) in self.refused:
            raise PermissionError("Not accessible.")
        return SimpleNamespace(recheck=lambda: None)


class Messages:
    """The conversation's messages, every one of them shown unless changed."""

    def __init__(self, runs):
        self.items = {
            run[key]: {"id": run[key], "conversation_id": CONVERSATION_ID, "role": role, "metadata": {}}
            for run in runs for key, role in (("user_message_id", "user"), ("assistant_message_id", "assistant"))
        }
        self.queries = 0

    def query_items(self, query, parameters, partition_key):
        self.queries += 1
        wanted = next(item["value"] for item in parameters if item["name"] == "@message_ids")
        return [self.items[item] for item in wanted if item in self.items]


@pytest.fixture(scope="module")
def route():
    before = set(sys.modules)
    with offline_app_imports():
        yield attempt_modules()
    for name in set(sys.modules) - before:
        path = getattr(sys.modules.get(name), "__file__", None)
        if path and "single_app" in path:
            sys.modules.pop(name, None)


def _labels(references):
    return {result_alias(item): f"@{turn}.{step}.{output}" for (turn, step, output), item in references.items()}


def _offer(route, monkeypatch, runs, resolution, *, context_ids=None, results=None, messages=None):
    messages = messages or Messages(runs)
    monkeypatch.setattr(route, "cosmos_messages_container", messages)
    monkeypatch.setattr(route, "sanitize_saved_analysis_messages", lambda items, user_id: items)
    return route._offered_results(
        runs, resolution, context_ids, results or Results(),
        conversation_id=CONVERSATION_ID, user_id=USER_ID,
    )


def _naming(prefix, *turns, retrieval=False):
    return {"requires_retrieval": retrieval, "message_ids": [f"{prefix}-answer-{turn}" for turn in turns]}


def _chain(length, *, prefix="chain"):
    """Turn 1 calculates records; every later turn writes its answer from the answer before it."""
    turns = [{"turn": 1, "final": "write.answer", "steps": [
        {"step_id": "calculate", "capability_id": "tabular_analyze", "arguments": {}, "inputs": {},
         "outputs": [["records", "records-v1", 7], ["coverage", "structured-v1"]]},
        {"step_id": "write", "capability_id": "compose", "arguments": {},
         "inputs": {"rows": "calculate.records"}, "outputs": [["answer", "markdown-v1"]]},
    ]}]
    turns += [{"turn": turn, "final": "write.answer", "steps": [
        {"step_id": "write", "capability_id": "compose", "arguments": {},
         "inputs": {"before": f"@{turn - 1}.write.answer"}, "outputs": [["answer", "markdown-v1"]]},
    ]} for turn in range(2, length + 1)]
    return build_runs(turns, prefix=prefix)


# --- the three saved turns -------------------------------------------------------------------

@pytest.mark.parametrize("case", sorted(CASES))
def test_the_saved_follow_up_is_offered_the_records_its_answer_was_made_from(route, monkeypatch, case):
    runs, references = build_runs(CASES[case], prefix=case)
    labels, third = _labels(references), CASES[case][2]
    resolution = _naming(case, *third["resolution"]["answers_of_turns"])
    before = services.discover_result_aliases([runs[1]], Results())
    _runs, after = _offer(route, monkeypatch, runs[:2], resolution)

    # What the saved turn was offered is what the named run alone gives.
    assert [labels[alias] for alias in before["aliases"]] == third["offered_then"]
    records, count = EARLIER_RECORDS[case]
    offered = {labels[alias]: reference for alias, reference in after["aliases"].items()}
    assert (len(before["aliases"]), len(offered)) == OFFER_SIZES[case]
    assert records not in third["offered_then"] and offered[records].item_count == count
    # The named answer says which offered results it was written from, and all are offered.
    answer = next(alias for alias in after["aliases"] if labels[alias] == f"@2.{CASES[case][1]['final']}")
    detail = after["details"][answer]
    assert records in [labels[alias] for alias in detail["made_from"]]
    assert set(detail["made_from"]) <= set(after["aliases"]) and "made_from_not_offered" not in detail
    assert after["runs_not_offered"] == 0
    print(case, "offered", len(before["aliases"]), "->", len(offered), "with", records, count)


@pytest.mark.parametrize("case", sorted(CASES))
def test_the_second_turn_is_offered_what_it_was_offered_before(route, monkeypatch, case):
    runs, references = build_runs(CASES[case], prefix=case)
    labels, second = _labels(references), CASES[case][1]
    resolution = _naming(case, 1, retrieval=second["resolution"]["requires_retrieval"])
    _runs, offer = _offer(route, monkeypatch, runs[:1], resolution)
    assert [labels[alias] for alias in offer["aliases"]] == second["offered_then"]


# --- the lineage -----------------------------------------------------------------------------

def test_the_lineage_is_followed_to_its_end_by_result(route, monkeypatch):
    runs, references = _chain(4)
    labels = _labels(references)
    offered_runs, offer = _offer(route, monkeypatch, runs, _naming("chain", 4))
    assert [run["id"] for run in offered_runs] == [run["id"] for run in runs]
    # Turn 1's coverage was read by nothing in the lineage, so it is not offered.
    assert [labels[alias] for alias in offer["aliases"]] == [
        "@1.calculate.records", "@1.write.answer", "@2.write.answer", "@3.write.answer", "@4.write.answer",
    ]
    assert set(offer["details"]) == set(offer["documents"]) == set(offer["aliases"])


def test_selected_runs_keep_their_places_and_the_nearest_earlier_runs_fill_the_rest(route, monkeypatch):
    runs, references = _chain(14)
    labels = _labels(references)
    offered_runs, offer = _offer(route, monkeypatch, runs, _naming("chain", 13, 14))
    assert [run["turn_index"] + 1 for run in offered_runs] == list(range(5, 15))
    assert offer["runs_not_offered"] == 4
    cut = {labels[alias]: detail.get("made_from_not_offered") for alias, detail in offer["details"].items()}
    assert {label: count for label, count in cut.items() if count is not None} == {"@5.write.answer": 1}

    # Ten selected runs leave no room: none of them is given up for an earlier one.
    offered_runs, offer = _offer(route, monkeypatch, runs, _naming("chain", *range(1, 15), retrieval=True))
    assert [run["turn_index"] + 1 for run in offered_runs] == list(range(5, 15))
    assert offer["runs_not_offered"] == 4


def test_the_alias_limit_never_takes_a_place_from_a_selected_run(route, monkeypatch):
    runs, references = _chain(3)
    labels = _labels(references)
    monkeypatch.setattr(services, "MAX_RESULT_ALIASES", 2)
    offer = services.discover_result_aliases(
        runs, Results(), offered=services.offered_result_lineage(runs[2:], runs)["offered"],
    )
    assert "@3.write.answer" in [labels[alias] for alias in offer["aliases"]] and len(offer["aliases"]) == 2
    assert any(detail.get("made_from_not_offered") for detail in offer["details"].values())


def test_a_result_no_longer_accessible_is_counted_not_offered(route, monkeypatch):
    runs, references = _chain(2)
    records = result_alias(references[(1, "calculate", "records")])
    _runs, offer = _offer(route, monkeypatch, runs, _naming("chain", 2), results=Results({records}))
    assert records not in offer["aliases"] and offer["unavailable_count"] == 1
    first = offer["details"][result_alias(references[(1, "write", "answer")])]
    assert first["made_from"] == [records] and first["made_from_not_offered"] == 1


def test_a_compacted_detail_keeps_what_was_not_offered(monkeypatch):
    monkeypatch.setattr(services, "RESULT_DETAILS_MAX_BYTES", 0)
    runs, references = _chain(2)
    offer = services.discover_result_aliases([runs[1]], Results())
    [detail] = offer["details"].values()
    assert detail["details_not_listed"] is True
    assert detail["made_from"] == [result_alias(references[(1, "write", "answer")])]
    assert detail["made_from_not_offered"] == 1


def test_a_plan_revision_is_told_the_same_facts():
    runs, references = _chain(2)
    answer = references[(2, "write", "answer")]
    facts = services.describe_result_aliases({result_alias(answer): answer}, runs)
    [detail] = facts["details"].values()
    assert detail["made_from"] == [result_alias(references[(1, "write", "answer")])]
    assert detail["made_from_not_offered"] == 1


# --- what is never followed ------------------------------------------------------------------

def test_a_fresh_content_review_bounds_the_lineage(route, monkeypatch):
    runs, references = _chain(3)
    labels = _labels(references)
    reviewed = {"chain-question-2", "chain-answer-2", "chain-question-3", "chain-answer-3"}
    for resolution in (_naming("chain", 3), _naming("chain", 3, retrieval=True)):
        results = Results()
        _runs, offer = _offer(route, monkeypatch, runs, resolution, context_ids=reviewed, results=results)
        assert [labels[alias] for alias in offer["aliases"]] == ["@2.write.answer", "@3.write.answer"]
        # Turn 1's results were not even opened.
        assert {labels[alias] for alias in results.opened} == {"@2.write.answer", "@3.write.answer"}
        assert offer["details"][result_alias(references[(2, "write", "answer")])]["made_from_not_offered"] == 1


@pytest.mark.parametrize("metadata", [
    {"masked": True}, {"masked_ranges": [{"start": 0, "end": 4}]}, {"content_moderation": {"removed": True}},
    {"thread_info": {"active_thread": False}}, None,
])
def test_an_earlier_turn_that_is_hidden_is_not_offered(route, monkeypatch, metadata):
    runs, references = _chain(2)
    labels, messages = _labels(references), Messages(runs)
    if metadata is None:
        del messages.items["chain-answer-1"]
    else:
        messages.items["chain-answer-1"]["metadata"] = metadata
    results = Results()
    _runs, offer = _offer(route, monkeypatch, runs, _naming("chain", 2), messages=messages, results=results)
    assert [labels[alias] for alias in offer["aliases"]] == ["@2.write.answer"]
    assert [labels[alias] for alias in results.opened] == ["@2.write.answer"]
    [detail] = offer["details"].values()
    assert detail["made_from_not_offered"] == 1 and offer["runs_not_offered"] == 0


def test_messages_are_read_only_when_the_lineage_leaves_the_selected_runs(route, monkeypatch):
    runs, _references = _chain(2)
    messages = Messages(runs)
    _offer(route, monkeypatch, runs, _naming("chain", 1), messages=messages)
    assert messages.queries == 0
    _offer(route, monkeypatch, runs, _naming("chain", 2), messages=messages)
    assert messages.queries == 1


def test_a_run_that_read_a_saved_workflow_result_stays_unoffered(route, monkeypatch):
    runs, references = _chain(2)
    runs[0]["plan"]["steps"].append({
        "step_id": "saved", "capability_id": "workflow_results", "arguments": {}, "inputs": {}, "outputs": [],
    })
    _runs, offer = _offer(route, monkeypatch, runs, _naming("chain", 2))
    assert list(offer["aliases"]) == [result_alias(references[(2, "write", "answer")])]


# --- the plan rule that reads the lineage ----------------------------------------------------

def test_the_earlier_output_rule_follows_a_composed_answer():
    turns = [{"turn": 1, "final": "write.answer", "steps": [
        {"step_id": "read", "capability_id": "document_analyze", "arguments": {}, "inputs": {},
         "outputs": [["findings", "records-v1", 3], ["coverage", "structured-v1"]]},
        {"step_id": "write", "capability_id": "compose", "arguments": {},
         "inputs": {"findings": "read.findings"}, "outputs": [["answer", "markdown-v1"]]},
        {"step_id": "draw", "capability_id": "action_invoke", "arguments": {"action_ref": "action-maps"},
         "inputs": {"text": "write.answer"}, "outputs": [["prepared", "structured-v1"]],
         "map_call": {"render_type": "azure_maps_openlayers", "areas": 1, "markers": 1, "paths": 0}},
    ]}]
    runs, references = build_runs(turns, prefix="map")
    offered = {result_alias(item): item for item in references.values()}
    producers = schema.retained_result_producers(
        offered, services.describe_result_aliases(offered, runs)["details"],
    )

    def plan(output):
        return {"steps": [{
            "step_id": "redraw", "capability_id": "action_invoke", "arguments": {"action_ref": "action-maps"},
            "inputs": {"source": {"binding": {"existing_result": result_alias(references[(1, "read", output)])}}},
        }]}

    # The map was drawn from the answer, and the answer was written from the findings.
    schema.validate_earlier_output_bindings(plan("findings"), producers)
    with pytest.raises(schema.PlanValidationError) as error:
        schema.validate_earlier_output_bindings(plan("coverage"), producers)
    assert error.value.rule == "earlier_output_not_bound"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
