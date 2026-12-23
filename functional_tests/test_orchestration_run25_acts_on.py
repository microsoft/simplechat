#!/usr/bin/env python3
# test_orchestration_run25_acts_on.py
"""
Functional test for follow-ups held to the earlier outputs they act on.
Version: 1.0.262
Implemented in: 1.0.262

This test ensures, on the scrubbed saved turns of USFS-03, FDA-05 and ARMY-07 in run 25
(run25_acts_on.json), that the resolver is shown what each earlier turn gave the person and
states which of it a follow-up changes or reads; that a reply naming anything else is refused
with a closed reason; that the runs holding what it named are offered; that a plan which does
not read it, or does not make a changed output again, is refused; that a chart drawn from an
answer reads the records behind that answer; and that a change whose maker is not available is
stated to the person by the server.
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

import functions_orchestration_acts_on as acts_on  # noqa: E402
import functions_orchestration_deliverables as deliverables  # noqa: E402
import functions_orchestration_schema as schema  # noqa: E402
import functions_orchestration_services as services  # noqa: E402
import functions_orchestration_shown_outputs as shown  # noqa: E402
from functions_orchestration_turn_ledger import TurnLedger  # noqa: E402

with open(os.path.join(TESTS_DIR, "run25_acts_on.json"), encoding="utf-8") as handle:
    CASES = json.load(handle)["cases"]


def every_maker(_maker):
    """Everything that made an earlier output can run this turn."""
    return True


class Results:
    """The result reader's admission: opens every result except the ones refused."""

    access = SimpleNamespace(user_id=USER_ID, conversation_id=CONVERSATION_ID)

    def __init__(self, refused=()):
        self.refused = set(refused)

    def open_result(self, reference, **_options):
        if shown.result_alias(reference) in self.refused:
            raise PermissionError("Not accessible.")
        return SimpleNamespace(recheck=lambda: None)


@pytest.fixture(scope="module")
def app():
    before = set(sys.modules)
    with offline_app_imports():
        yield SimpleNamespace(
            route=attempt_modules(),
            planner=importlib.import_module("functions_orchestration_planner"),
        )
    for name in set(sys.modules) - before:
        path = getattr(sys.modules.get(name), "__file__", None)
        if path and "single_app" in path:
            sys.modules.pop(name, None)


def _turns(case):
    runs, references = build_runs(CASES[case], prefix=case)
    return runs, references


def _listed(runs):
    return acts_on.resolver_outputs(runs, [{"run_id": run["id"]} for run in runs])


def _ids(listed, kind):
    return [output["id"] for outputs in listed.values() for output in outputs if output["kind"] == kind]


def _offered(runs):
    found = services.discover_result_aliases(runs, Results())
    return found["aliases"], schema.retained_result_producers(found["aliases"], found["details"])


def _refusal(rule, *arguments):
    """The refusal a plan rule gives, or None when it accepts the plan."""
    try:
        rule(*arguments)
    except schema.PlanValidationError as error:
        return error
    return None


def _held(case, turn, stated, *, maker_is_available=every_maker):
    """What the rule says of a saved turn's plan, given what its request acts on."""
    runs, _references = _turns(case)
    earlier = runs[:turn - 1]
    entries = acts_on.normalize_acts_on(
        [{"output": output, "relation": relation} for output, relation in stated], _listed(earlier), "follow_up",
    )
    aliases, producers = _offered(earlier)
    kept, missing = acts_on.offered_acts_on(entries, aliases)
    assert missing == 0
    return _refusal(schema.validate_acts_on, runs[turn - 1]["plan"], kept, producers, maker_is_available)


# --- what the resolver is shown --------------------------------------------------------------

def test_the_resolver_is_shown_the_map_the_saved_turn_drew():
    runs, references = _turns("USFS-03")
    listed = _listed(runs[:3])
    third = listed[runs[2]["id"]]
    assert [(item["id"], item["kind"]) for item in third] == [("o3_1", "answer"), ("o3_2", "map")]
    assert third[1]["results"] == [shown.result_alias(references[(3, "render_azure_map", "prepared")])]
    assert third[1]["maker"] == {"capability_id": "action_invoke", "action_ref": "action-maps"}
    # The resolver is given an id, a kind and a name: no alias, maker or run.
    visible = acts_on.shown_to_resolver(third)
    assert all(set(item) == {"id", "kind", "name"} for item in visible)


def test_only_turns_the_ledger_lists_are_shown():
    runs, _references = _turns("ARMY-07")
    listed = acts_on.resolver_outputs(runs, [{"run_id": runs[1]["id"]}, {"run_id": "not-a-run"}])
    assert list(listed) == [runs[1]["id"]]


def test_a_file_is_named_by_the_results_it_was_rendered_from():
    runs, references = build_runs([{"turn": 1, "final": "write.answer", "steps": [
        {"step_id": "write", "capability_id": "compose", "arguments": {}, "inputs": {},
         "outputs": [["answer", "markdown-v1"], ["rows", "records-v1", 3]]},
        {"step_id": "save", "capability_id": "render_file",
         "arguments": {"file_name": "register.xlsx", "output_format": "xlsx"},
         "inputs": {"source": "write.rows"}, "outputs": []},
    ]}], prefix="file")
    runs[0]["execution_steps"][1]["shown_outputs"] = [{"kind": "file", "digest": "0" * 64, "key": "save/1"}]
    outputs = shown.run_named_outputs(runs[0])
    assert outputs[1] == {
        "kind": "file", "name": "register.xlsx",
        "results": [shown.result_alias(references[(1, "write", "rows")])],
        "maker": {"capability_id": "render_file", "output_format": "xlsx"},
    }


# --- what the resolver may state --------------------------------------------------------------

@pytest.mark.parametrize("value, relationship, reason", [
    (None, "follow_up", acts_on.ACTS_ON_MISSING),
    ("o1_1", "follow_up", acts_on.ACTS_ON_INVALID),
    ([{"output": "o1_1", "relation": "mention"}], "follow_up", acts_on.ACTS_ON_INVALID),
    ([{"output": "o9_9", "relation": "read"}], "follow_up", acts_on.ACTS_ON_UNKNOWN),
    ([{"output": "o1_1", "relation": "read"}, {"output": "o1_1", "relation": "change"}], "follow_up",
     acts_on.ACTS_ON_DUPLICATE),
    ([{"output": "o1_1", "relation": "read"}], "new_topic", acts_on.ACTS_ON_UNEXPECTED),
])
def test_a_statement_that_cannot_be_used_is_refused_with_its_reason(value, relationship, reason):
    runs, _references = _turns("ARMY-07")
    with pytest.raises(acts_on.ActsOnError) as refused:
        acts_on.normalize_acts_on(value, _listed(runs[:2]), relationship)
    assert refused.value.reason == reason


def test_nothing_is_stated_by_a_question_a_new_topic_or_a_conversation_with_no_outputs():
    runs, _references = _turns("ARMY-07")
    listed = _listed(runs[:2])
    stated = [{"output": "o1_1", "relation": "read"}]
    question = acts_on.normalize_acts_on(stated, listed, "clarification")
    topic = acts_on.normalize_acts_on(None, listed, "new_topic")
    no_outputs = acts_on.normalize_acts_on(None, {}, "follow_up")
    none_of_them = acts_on.normalize_acts_on([], listed, "follow_up")
    assert question == topic == no_outputs == none_of_them == []


def _resolve(planner, monkeypatch, runs, replies, *, earlier_runs, ledger=None):
    """One resolver exchange over a saved conversation, with the model's replies given."""
    history = [
        {"id": run[key], "role": role, "content": "Text."}
        for run in runs for key, role in (("user_message_id", "user"), ("assistant_message_id", "assistant"))
    ]
    sent = []

    def call(_client, _deployment, messages, **_options):
        sent.append(json.loads(json.dumps(messages)))
        reply = replies[len(sent) - 1]
        if isinstance(reply, Exception):
            raise reply
        return json.dumps(reply), None

    monkeypatch.setattr(planner, "resolve_planner_client", lambda settings: (object(), "planner"))
    monkeypatch.setattr(planner, "_call_planner", call)
    resolution = planner.resolve_conversation_request(
        "Check both against the exclusion areas.", {"messages": history, "truncated": False}, settings={},
        previous_source_requests=[
            {"run_id": run["id"], "source_message_ids": [run["user_message_id"], run["assistant_message_id"]]}
            for run in runs
        ],
        earlier_runs=earlier_runs, ledger=ledger,
    )
    return resolution, sent


def _reply(runs, **fields):
    return {
        "relationship": "follow_up", "resolved_message": "Check the layouts.", "clarification": "",
        "message_ids": [runs[-1]["assistant_message_id"]], "requires_retrieval": True, "source_requirement": "none",
        **fields,
    }


def test_the_resolver_is_asked_again_when_it_leaves_the_statement_out(app, monkeypatch):
    runs = _turns("ARMY-07")[0][:2]
    both = [{"output": "o1_1", "relation": "read"}, {"output": "o2_1", "relation": "read"}]
    resolution, sent = _resolve(
        app.planner, monkeypatch, runs, [_reply(runs), _reply(runs, acts_on=both)], earlier_runs=runs,
    )
    payload = json.loads(sent[0][1]["content"])
    assert [entry["outputs"][0]["id"] for entry in payload["previous_source_requests"]] == ["o1_1", "o2_1"]
    assert '"acts_on"' in sent[0][0]["content"]
    assert acts_on.ACTS_ON_MISSING in sent[1][-1]["content"]
    assert [entry["run_id"] for entry in resolution["acts_on"]] == [run["id"] for run in runs]


def test_a_conversation_with_no_outputs_is_resolved_as_before(app, monkeypatch):
    runs = _turns("ARMY-07")[0][:2]
    resolution, sent = _resolve(app.planner, monkeypatch, runs, [_reply(runs)], earlier_runs=[])
    assert "acts_on" not in resolution
    assert sent[0][0]["content"] == app.planner.RESOLUTION_SYSTEM_PROMPT
    assert "outputs" not in json.loads(sent[0][1]["content"])["previous_source_requests"][0]


@pytest.mark.parametrize("second", [
    None,  # The same omission again.
    {"acts_on": [{"output": "o9_9", "relation": "read"}]},
    {"relationship": "unknown"},  # A reply the first one was better than.
    RuntimeError,
])
def test_a_resolver_that_never_states_it_usably_leaves_nothing_stated(app, monkeypatch, second):
    """It is asked once, and the turn goes on from its complete reply: no failure and no question."""
    runs = _turns("ARMY-07")[0][:2]
    again = app.planner.PlannerError("The model failed.") if second is RuntimeError else _reply(runs, **(second or {}))
    ledger = TurnLedger()
    resolution, sent = _resolve(
        app.planner, monkeypatch, runs, [_reply(runs), again], earlier_runs=runs, ledger=ledger,
    )
    assert len(sent) == 2
    assert resolution["relationship"] == "follow_up" and resolution["clarification"] == ""
    assert resolution["message_ids"] == [runs[-1]["assistant_message_id"]]
    assert "acts_on" not in resolution
    recorded = [(entry["code"], entry["outcome"]) for entry in ledger.entries(kind="observation")]
    assert recorded == [("acts_on_not_stated", "stands")]


# --- what the turn is offered -------------------------------------------------------------------

class Messages:
    def __init__(self, runs):
        self.items = {
            run[key]: {"id": run[key], "conversation_id": CONVERSATION_ID, "role": role, "metadata": {}}
            for run in runs for key, role in (("user_message_id", "user"), ("assistant_message_id", "assistant"))
        }

    def query_items(self, query, parameters, partition_key):
        wanted = next(item["value"] for item in parameters if item["name"] == "@message_ids")
        return [self.items[item] for item in wanted if item in self.items]


def _offer(route, monkeypatch, runs, resolution, results=None, context_ids=None):
    monkeypatch.setattr(route, "cosmos_messages_container", Messages(runs))
    monkeypatch.setattr(route, "sanitize_saved_analysis_messages", lambda items, user_id: items)
    return route._offered_results(
        runs, resolution, context_ids, results or Results(), conversation_id=CONVERSATION_ID, user_id=USER_ID,
    )


def _second_turn_alone(runs):
    """ARMY-07 turn 3 as resolved: only the second turn's messages, and nothing to retrieve."""
    return {"requires_retrieval": False, "message_ids": ["ARMY-07-answer-2"], "acts_on": acts_on.normalize_acts_on(
        [{"output": "o1_1", "relation": "read"}, {"output": "o2_1", "relation": "read"}], _listed(runs), "follow_up",
    )}


def test_a_turn_the_request_acts_on_is_offered_though_its_message_is_not_named(app, monkeypatch):
    runs, references = _turns("ARMY-07")
    first = shown.result_alias(references[(1, "draft_layout_options", "answer")])
    resolution = _second_turn_alone(runs[:2])
    without = {key: value for key, value in resolution.items() if key != "acts_on"}
    _runs, before = _offer(app.route, monkeypatch, runs[:2], without)
    _runs, after = _offer(app.route, monkeypatch, runs[:2], resolution)
    assert first not in before["aliases"]
    assert first in after["aliases"]
    assert "acts_on_not_offered" not in resolution and len(resolution["acts_on"]) == 2


def test_an_output_no_longer_accessible_is_left_out_and_counted(app, monkeypatch):
    runs, references = _turns("ARMY-07")
    first = shown.result_alias(references[(1, "draft_layout_options", "answer")])
    resolution = _second_turn_alone(runs[:2])
    _offer(app.route, monkeypatch, runs[:2], resolution, Results({first}))
    assert resolution["acts_on_not_offered"] == 1
    assert [entry["run_id"] for entry in resolution["acts_on"]] == [runs[1]["id"]]


@pytest.mark.parametrize("content, kept", [
    ("The drawn plan.\n", ["answer", "map"]),
    ("The plan, edited.", ["map"]),
    (None, ["map"]),
])
def test_an_answer_edited_or_masked_since_is_never_to_be_read_as_it_was_saved(content, kept):
    """The kept result holds the original text. What else the turn showed is still acted on."""
    runs, _references = _turns("USFS-03")
    third = {**runs[2], "message": "The drawn plan."}
    entries = acts_on.normalize_acts_on(
        [{"output": "o3_1", "relation": "read"}, {"output": "o3_2", "relation": "change"}], _listed(runs[:3]), "follow_up",
    )
    messages = [] if content is None else [{"id": third["assistant_message_id"], "role": "assistant", "content": content}]
    left, changed = acts_on.acts_on_as_shown(entries, [*runs[:2], third], messages)
    assert [entry["kind"] for entry in left] == kept
    assert changed == 2 - len(kept)


def test_a_turn_outside_a_fresh_content_review_is_not_offered_for_being_named(app, monkeypatch):
    runs, references = _turns("ARMY-07")
    resolution = _second_turn_alone(runs[:2])
    admitted = {runs[1]["user_message_id"], runs[1]["assistant_message_id"]}
    _runs, offered = _offer(app.route, monkeypatch, runs[:2], resolution, context_ids=admitted)
    assert shown.result_alias(references[(1, "draft_layout_options", "answer")]) not in offered["aliases"]
    assert resolution["acts_on_not_offered"] == 1


# --- what the saved plans are held to -------------------------------------------------------------

def test_a_label_for_the_plan_and_its_map_is_not_a_sentence_about_it():
    """USFS-03 turn 4: the saved plan wrote one text; the map was to change."""
    refused = _held("USFS-03", 4, [("o3_1", "change"), ("o3_2", "change")])
    assert refused.rule == acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE
    listed = refused.feedback["outputs_to_change_no_step_makes_again"]
    assert [(item["kind"], item["made_by"]["action_ref"]) for item in listed] == [("map", "action-maps")]
    # The answer itself was read, so only the map is listed as unread.
    assert [item["kind"] for item in refused.feedback["outputs_no_step_reads"]] == ["map"]


def test_a_plan_that_draws_the_map_again_from_the_map_is_accepted():
    runs, references = _turns("USFS-03")
    the_map = shown.result_alias(references[(3, "render_azure_map", "prepared")])
    _aliases, producers = _offered(runs[:3])
    entries = acts_on.normalize_acts_on([{"output": "o3_2", "relation": "change"}], _listed(runs[:3]), "follow_up")

    def plan(action_ref):
        return {"steps": [{
            "step_id": "label", "capability_id": "action_invoke", "arguments": {"action_ref": action_ref},
            "inputs": {"map": {"binding": {"existing_result": the_map}}}, "outputs": [],
        }]}

    same_maker = _refusal(schema.validate_acts_on, plan("action-maps"), entries, producers, every_maker)
    another = _refusal(schema.validate_acts_on, plan("action-other"), entries, producers, every_maker)
    assert same_maker is None
    assert another.rule == acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE


def test_a_check_of_both_layouts_reads_both_answers():
    """ARMY-07 turn 3: the saved plan read the second turn alone."""
    both = _held("ARMY-07", 3, [("o1_1", "read"), ("o2_1", "read")])
    second = _held("ARMY-07", 3, [("o2_1", "read")])
    assert both.rule == acts_on.RULE_ACTS_ON_NOT_READ
    assert len(both.feedback["outputs_no_step_reads"]) == 1
    assert second is None


def test_a_revision_of_an_earlier_option_reads_the_answer_that_held_it():
    """ARMY-07 turn 2, accepted before 1.0.262: it revised an option without reading it."""
    refused = _held("ARMY-07", 2, [("o1_1", "change")])
    assert refused.rule == acts_on.RULE_ACTS_ON_NOT_READ


def test_reading_what_an_output_was_made_from_is_reading_it():
    runs, references = _turns("FDA-05")
    findings = shown.result_alias(references[(1, "analyze_device_reports", "findings")])
    _aliases, producers = _offered(runs[:1])
    entries = acts_on.normalize_acts_on([{"output": "o1_1", "relation": "read"}], _listed(runs[:1]), "follow_up")
    plan = {"steps": [{"step_id": "a", "capability_id": "compose", "arguments": {},
                       "inputs": {"rows": {"binding": {"existing_result": findings}}}}]}
    off = {"steps": [{**plan["steps"][0], "enabled": False}]}
    read = _refusal(schema.validate_acts_on, plan, entries, producers, every_maker)
    turned_off = _refusal(schema.validate_acts_on, off, entries, producers, every_maker)
    assert read is None
    assert turned_off.rule == acts_on.RULE_ACTS_ON_NOT_READ


# One way to make each maker's output again, and one step that does not.
REMADE_BY = {
    "action_invoke": ({"action_ref": "a"}, "map", {"action_ref": "a"}, {"action_ref": "b"}),
    "agent_invoke": ({"agent_name": "a"}, "operation", {"agent_name": "a"}, {"agent_name": "b"}),
    "generate_image": ({}, "image", {"prompt": "A"}, None),
    "render_file": ({"output_format": "xlsx"}, "file", {"output_format": "pdf"}, None),
}


def test_every_capability_that_shows_outputs_has_a_case_for_a_change():
    assert set(REMADE_BY) == {name for name, row in shown.CAPABILITY_SHOWN_OUTPUTS.items() if row}


@pytest.mark.parametrize("capability_id", sorted(REMADE_BY))
def test_a_change_is_made_by_a_step_of_the_same_maker(capability_id):
    maker, kind, again, other = REMADE_BY[capability_id]
    entry = {"kind": kind, "name": "N", "relation": "change", "results": ["saved_1"],
             "maker": {"capability_id": capability_id, **maker}}

    def rules(step):
        found = acts_on.acts_on_findings({"steps": [step]}, [entry], {"saved_1"}, set, every_maker)
        return [rule for rule, _facts in found]

    made = rules({"step_id": "s", "capability_id": capability_id, "arguments": again})
    text_only = rules({"step_id": "s", "capability_id": "compose", "arguments": {}})
    assert made == []
    assert text_only == [acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE]
    if other is not None:
        another = rules({"step_id": "s", "capability_id": capability_id, "arguments": other})
        assert another == [acts_on.RULE_CHANGED_OUTPUT_NOT_REMADE]


def test_an_answer_step_may_draw_a_chart_again_and_an_image_need_not_be_bound():
    chart = {"kind": "chart", "relation": "change", "results": ["saved_1"],
             "maker": {"capability_id": "action_invoke", "action_ref": "a"}}
    image = {"kind": "image", "relation": "change", "results": ["saved_2"], "maker": {"capability_id": "generate_image"}}
    drawn = acts_on.acts_on_findings(
        {"steps": [{"step_id": "s", "capability_id": "compose", "arguments": {"visuals": ["chart"]}}]},
        [chart], {"saved_1"}, set, every_maker,
    )
    generated = acts_on.acts_on_findings(
        {"steps": [{"step_id": "s", "capability_id": "generate_image", "arguments": {}}]},
        [image], set(), set, every_maker,
    )
    assert drawn == generated == []


# --- a change that cannot be made ---------------------------------------------------------------

def test_a_change_whose_maker_is_not_available_is_stated_by_the_server():
    runs, _references = _turns("USFS-03")
    entries = acts_on.normalize_acts_on([{"output": "o3_2", "relation": "change"}], _listed(runs[:3]), "follow_up")

    def available(maker):
        return acts_on.maker_available(
            maker, capability_ids=["action_invoke", "compose"], action_refs=["action-other"], agent_names=[],
        )

    refused = _held("USFS-03", 4, [("o3_2", "change")], maker_is_available=available)
    # No step is asked for; the plan still reads the map, or what it was made from.
    assert refused.rule == acts_on.RULE_ACTS_ON_NOT_READ
    notes = acts_on.earlier_output_notes(entries, available)
    note = deliverables.delivery_notes({"steps": [], "earlier_output_notes": notes}, {})
    nothing_to_say = acts_on.earlier_output_notes(entries, every_maker)
    assert note == (
        "Delivery notes:\n- Not changed: An earlier output. "
        "The action that made it is not available for this request."
    )
    assert nothing_to_say == []


def test_each_maker_has_a_reason_it_can_be_unavailable_for():
    assert set(acts_on.MAKER_UNAVAILABLE_REASONS) == {
        name for name, row in shown.CAPABILITY_SHOWN_OUTPUTS.items() if row
    }


# --- where the rules hold -----------------------------------------------------------------------

def test_a_first_plan_is_held_and_an_edited_or_reduced_one_is_not():
    runs, _references = _turns("ARMY-07")
    _aliases, producers = _offered(runs[:1])
    entries = acts_on.normalize_acts_on([{"output": "o1_1", "relation": "read"}], _listed(runs[:1]), "follow_up")

    def requirements(**change):
        plan = {"steps": [{"step_id": "a", "capability_id": "compose", "arguments": {}, "inputs": {}}],
                **change.pop("plan", {})}
        return _refusal(lambda: schema.validate_plan_requirements(
            plan, {}, result_producers=producers, acts_on=entries, maker_is_available=every_maker, **change,
        ))

    first = requirements()
    edited = requirements(allow_changes=True)
    reduced = requirements(plan={"not_delivered": [{"id": "d1"}]})
    assert first.rule == acts_on.RULE_ACTS_ON_NOT_READ
    assert edited is None and reduced is None


# --- a chart and the records behind it -------------------------------------------------------------

def test_a_chart_drawn_from_an_answer_reads_the_records_behind_it():
    """FDA-05 turn 3: two answers bound, the 107 records behind the first offered and unread."""
    runs, references = _turns("FDA-05")
    findings = shown.result_alias(references[(1, "analyze_device_reports", "findings")])
    _aliases, producers = _offered(runs[:2])
    plan = runs[2]["plan"]
    refused = _refusal(schema.validate_chart_records, plan, producers)
    assert refused.rule == "chart_values_not_bound"
    assert refused.feedback["records_behind_the_answers_this_step_reads"] == [
        {"existing_result": findings, "item_count": 107},
    ]
    plan["steps"][0]["inputs"]["rows"] = {"binding": {"existing_result": findings}}
    bound = _refusal(schema.validate_chart_records, plan, producers)
    assert bound is None


def test_a_chart_from_an_answer_with_no_records_offered_is_accepted():
    runs, references = _turns("FDA-05")
    findings = shown.result_alias(references[(1, "analyze_device_reports", "findings")])
    _aliases, producers = _offered(runs[:2])
    producers.pop(findings)
    accepted = _refusal(schema.validate_chart_records, runs[2]["plan"], producers)
    assert accepted is None


def test_the_records_are_followed_through_answers_of_the_same_plan():
    def plan(*extra):
        return {"steps": [
            {"step_id": "read", "capability_id": "document_analyze", "arguments": {}, "inputs": {},
             "outputs": [{"name": "findings", "kind": "records-v1"}]},
            {"step_id": "write", "capability_id": "compose", "arguments": {},
             "inputs": {"rows": {"binding": {"step_id": "read", "output_name": "findings"}}},
             "outputs": [{"name": "answer", "kind": "markdown-v1"}]},
            {"step_id": "draw", "capability_id": "compose", "arguments": {"visuals": ["chart"]},
             "inputs": {"text": {"binding": {"step_id": "write", "output_name": "answer"}}, **dict(extra)},
             "outputs": [{"name": "answer", "kind": "markdown-v1"}]},
        ]}

    refused = _refusal(schema.validate_chart_records, plan(), {})
    bound = _refusal(schema.validate_chart_records, plan(
        ("rows", {"binding": {"step_id": "read", "output_name": "findings"}}),
    ), {})
    assert refused.feedback["records_behind_the_answers_this_step_reads"] == [
        {"step_id": "read", "output_name": "findings"},
    ]
    assert bound is None


@pytest.mark.parametrize("case, refused_turns", [("USFS-03", []), ("FDA-05", [3]), ("ARMY-07", [])])
def test_the_chart_rule_refuses_no_other_saved_plan(case, refused_turns):
    runs, _references = _turns(case)
    found = []
    for position, run in enumerate(runs):
        _aliases, producers = _offered(runs[:position]) if position else ({}, {})
        refusal = _refusal(schema.validate_chart_records, run["plan"], producers)
        if refusal is not None:
            found.append(position + 1)
    assert found == refused_turns


if __name__ == "__main__":
    sys.exit(pytest.main([os.path.abspath(__file__), "-q"]))
