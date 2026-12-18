#!/usr/bin/env python3
# test_workflow_assist_step_operations.py
"""
Functional test for Ask AI adding, moving, removing and setting up workflow steps.
Version: 1.0.292
Implemented in: 1.0.292

This test ensures that Ask AI can build every kind of step the task builder offers, and that what
it builds saves. It runs the real personal workflow store and dry run (the doubles of
``test_workflow_draft_service.py``) with a scripted model:

* a decision with a check step, a decision on a choice, a Skip ahead, a For each over a list or
  over chosen documents with Gather results, and a Repeat until each pass the real save check and
  save exactly as checked;
* adding a task to a plain list keeps it a plain list, and a decision or loop turns it into a
  flow only where the server can hold one;
* the model sees each step with where it sits and how it is set up, in plain terms;
* a decision that looks at a later step, an answer the result does not have, a check on a result
  that already has answers, a skip backwards, a skip to the end of a loop's path, more Repeat until
  rounds than the administrator allows and removing a step that holds an approval task are each
  refused with a message for the correction round;
* the model is told the Repeat until round limit, and documents a For each loops over are not
  reported as read only for context;
* changing steps in a draft that already fails the save check goes back to the model, because the
  check cannot see past the draft's own problem.

The model is scripted; nothing here reaches Azure or a model.
"""

import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "application" / "single_app"))
sys.path.insert(0, str(ROOT / "functional_tests"))

import functions_workflow_assist_runtime as runtime  # noqa: E402
from functions_workflow_assist import WorkflowAssistError  # noqa: E402
from test_support import workflow_assist as wa  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_workflow_assist_dry_run_parity import CHECKLIST, OPTIONS, _resolve, _save_as_checked, _seed  # noqa: E402
from test_workflow_draft_save_parity import OWNER_ID  # noqa: E402
from test_workflow_draft_service import DraftHarness, WriteGuard  # noqa: E402

FLOW_OPTIONS = {
    **OPTIONS,
    "supported_definition_versions": [1, 2, 3],
    "supported_node_kinds": ["task", "if", "route", "for_each", "collect", "repeat_until"],
    "supported_binding_sources": ["node_output", "loop_item", "repeat_state"],
    "flow_limits": {"max_loop_items": 500, "max_repeat_iterations": 100, "hard_repeat_iterations": 1000},
}

NEW_DOCUMENTS_CHECK = [
    {"op": "add_step", "key": "new_1", "kind": "if", "place": {"after": "task_1"}},
    {"op": "add_answer_check", "key": "new_2", "step": "new_1", "look_at": "task_1",
     "question": "Are there any new documents?", "answer_type": "yes_no"},
]


@pytest.fixture
def harness():
    return DraftHarness()


def test_version_is_at_least_the_implementing_release():
    assert_app_version_at_least("1.0.292")


def _services(harness, model, options=FLOW_OPTIONS):
    guarded = WriteGuard("personal_workflows", harness.containers["personal_workflows"])

    def read_base(user_id, workflow_id):
        return runtime.read_workflow_base(guarded, user_id, workflow_id)

    def dry_run(user_id, payload):
        return harness.call(
            "dry_run_personal_workflow", user_id, payload, actor_user_id=user_id, settings=harness.settings,
        )

    return wa.services(model, options=options, dry_run=dry_run, read_base=read_base, resolve=_resolve)


def _changed(harness, operations, *, options=FLOW_OPTIONS, **fields):
    stored = _seed(harness)
    model = wa.ScriptedModel(wa.reply("changed", "Done.", operations))
    bundle = _services(harness, model, options)
    body = wa.request_body(stored=stored, instruction="Change the steps.", **fields)
    with harness.guarded():
        result = wa.run(body, bundle, user_id=OWNER_ID)
    assert result["outcome"] == "changed", result
    _projection, saved = _save_as_checked(harness, stored, result["candidate"])
    return result, saved, model


def _correction(harness, operations, *, options=FLOW_OPTIONS, stored=None):
    stored = stored if stored is not None else _seed(harness)
    reply = wa.reply("changed", "Done.", operations)
    model = wa.ScriptedModel(reply, reply)
    bundle = _services(harness, model, options)
    body = wa.request_body(stored=stored, instruction="Change the steps.")
    with harness.guarded(), pytest.raises(WorkflowAssistError):
        wa.run(body, bundle, user_id=OWNER_ID)
    return model.envelope(1)["previous_attempt_errors"]


def _steps(region, depth=0):
    """``(kind, depth, task name or step id)`` for every step, in the order it runs."""
    rows = []
    for node in region["nodes"]:
        rows.append((node["kind"], depth, node.get("task_id") or node["id"]))
        for branch in ("then", "else", "body"):
            if branch in node:
                rows.extend(_steps(node[branch], depth + 1))
    return rows


def _task_named(saved, name):
    return next(task for task in saved["tasks"] if task["name"] == name)


def _node(saved, kind):
    found = []

    def walk(region):
        for node in region["nodes"]:
            if node["kind"] == kind:
                found.append(node)
            for branch in ("then", "else", "body"):
                if branch in node:
                    walk(node[branch])
    walk(saved["flow"])
    assert len(found) == 1, found
    return found[0]


# ---------------------------------------------------------------------------------------------
# Every kind of step saves as checked
# ---------------------------------------------------------------------------------------------

def test_a_decision_with_a_check_step_saves(harness):
    _result, saved, _model = _changed(harness, [
        *NEW_DOCUMENTS_CHECK,
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "yes"}},
    ])
    assert saved["definition_version"] == 3
    check = _task_named(saved, "Are there any new documents?")
    decision = _node(saved, "if")
    assert [(kind, depth) for kind, depth, _id in _steps(saved["flow"])] == [
        ("task", 0), ("task", 0), ("if", 0), ("task", 1),
    ]
    assert _steps(saved["flow"])[1][2] == check["id"] and _steps(saved["flow"])[3][2] == "review"
    assert decision["condition"] == {"op": "eq", "left": {"input": "previous", "path": "/are_there_any_new_documents"},
                                     "right": {"literal": True}}
    assert decision["inputs"][0]["source"]["node_id"] == check["id"]
    # The checked task is left as it was: the check reads its result and answers only the question.
    assert "output_contract" not in _task_named(saved, "Collect")
    assert check["output_contract"]["schema"]["properties"] == {"are_there_any_new_documents": {"type": "boolean"}}


def test_a_decision_on_a_choice_saves(harness):
    _result, saved, _model = _changed(harness, [
        {"op": "add_step", "key": "new_1", "kind": "if", "place": {"at": "end"}},
        {"op": "add_answer_check", "key": "new_2", "step": "new_1", "look_at": "task_2",
         "question": "How serious are the problems?", "answer_type": "choice", "choices": ["none", "minor", "major"]},
        {"op": "set_decision", "step": "new_1", "look_at": "new_2", "answer": "how_serious_are_the_problems",
         "is": "ne", "value": "none"},
        {"op": "add_step", "key": "new_3", "kind": "task", "place": {"inside": "new_1", "path": "yes"},
         "name": "Escalate", "instructions": "Write an escalation note for the problems found."},
    ])
    decision = _node(saved, "if")
    assert decision["condition"]["op"] == "ne" and decision["condition"]["right"] == {"literal": "none"}
    assert [node["task_id"] for node in decision["then"]["nodes"]] == [_task_named(saved, "Escalate")["id"]]


def test_a_skip_ahead_saves(harness):
    _result, saved, _model = _changed(harness, [
        *NEW_DOCUMENTS_CHECK,
        {"op": "add_step", "key": "new_3", "kind": "task", "place": {"inside": "new_1", "path": "yes"},
         "name": "Triage", "instructions": "Sort the new documents by urgency."},
        {"op": "add_step", "key": "new_4", "kind": "route", "place": {"inside": "new_1", "path": "yes"}},
        {"op": "add_answer_check", "step": "new_4", "look_at": "new_3", "question": "Is anything urgent?",
         "answer_type": "yes_no"},
        {"op": "set_skip_target", "step": "new_4", "to": "end_of_path"},
        {"op": "add_step", "key": "new_6", "kind": "task", "place": {"inside": "new_1", "path": "yes"},
         "name": "File", "instructions": "File the routine documents."},
    ])
    route = _node(saved, "route")
    assert route["target"] == {"exit_region_id": _node(saved, "if")["then"]["id"]}


def test_a_for_each_over_a_list_with_gather_results_saves(harness):
    _result, saved, _model = _changed(harness, [
        {"op": "set_task_result", "task": "task_1", "kind": "list",
         "fields": [{"name": "title", "type": "text"}, {"name": "pages", "type": "number"}]},
        {"op": "add_step", "key": "new_1", "kind": "for_each", "place": {"after": "task_1"}},
        {"op": "set_for_each", "step": "new_1", "over": "task_1", "max_items": 50},
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "loop"}},
        {"op": "set_task_result", "task": "task_2", "kind": "list", "fields": [{"name": "problem", "type": "text"}]},
        {"op": "add_step", "key": "new_2", "kind": "collect", "place": {"after": "new_1"}},
        {"op": "set_gather", "step": "new_2", "from": "task_2"},
        {"op": "add_step", "key": "new_3", "kind": "task", "place": {"after": "new_2"},
         "name": "Summarize", "instructions": "Summarize every problem found."},
    ])
    loop = _node(saved, "for_each")
    gather = _node(saved, "collect")
    assert loop["iterable"] == {"kind": "input", "name": "items"} and loop["max_items"] == 50
    assert loop["inputs"][0]["source"]["node_id"] == "collect"
    assert gather["source"] == {"loop_id": loop["id"], "output": "results"}
    assert [output["name"] for output in loop["body"]["outputs"]] == ["results"]
    summary = _task_named(saved, "Summarize")
    assert summary["inputs"][0]["source"]["node_id"] == gather["id"]


def test_a_for_each_over_chosen_documents_saves(harness):
    result, saved, _model = _changed(harness, [
        {"op": "add_step", "key": "new_1", "kind": "for_each", "place": {"after": "task_1"}},
        {"op": "set_for_each", "step": "new_1", "documents": ["ref_1"]},
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "loop"}},
    ], references=[CHECKLIST])
    loop = _node(saved, "for_each")
    assert loop["iterable"] == {"kind": "documents", "documents": [
        {"scope_type": "personal", "document_id": CHECKLIST["id"]},
    ]}
    # The loop reads the attached document every run, so it is not reported as read only for context.
    assert result["context_documents"] == []


def test_a_repeat_until_saves(harness):
    answers = [{"name": "draft", "type": "text"}, {"name": "done", "type": "yes_no"}]
    _result, saved, _model = _changed(harness, [
        {"op": "set_task_result", "task": "task_1", "kind": "answers", "fields": answers},
        {"op": "add_step", "key": "new_1", "kind": "repeat_until", "place": {"after": "task_1"}},
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "loop"}},
        {"op": "set_task_result", "task": "task_2", "kind": "answers", "fields": answers},
        {"op": "set_repeat", "step": "new_1", "max_rounds": 5,
         "state": [{"name": "review", "start": "task_1", "next": "task_2"}],
         "stop_when": {"state": "review", "answer": "done", "value": True}, "results": ["review"]},
    ])
    repeat = _node(saved, "repeat_until")
    assert repeat["max_iterations"] == 5
    assert [(slot["name"], slot["next"], slot["output_contract"]["kind"]) for slot in repeat["state"]] == [
        ("review", "review_next", "json"),
    ]
    assert repeat["until"] == {"op": "eq", "left": {"input": "review", "path": "/done"}, "right": {"literal": True}}
    assert repeat["exports"] == [{"name": "review", "output": "review_next"}]


# ---------------------------------------------------------------------------------------------
# Plain lists
# ---------------------------------------------------------------------------------------------

def test_a_task_added_to_a_plain_list_keeps_it_a_plain_list(harness):
    _result, saved, _model = _changed(harness, [
        {"op": "add_step", "key": "new_1", "kind": "task", "place": {"after": "task_1"},
         "name": "Check", "instructions": "Check the documents."},
        {"op": "move_step", "step": "task_2", "place": {"at": "start"}},
        {"op": "remove_step", "step": "task_1"},
    ])
    assert saved["definition_version"] == 2 and "flow" not in saved
    assert [task["name"] for task in saved["tasks"]] == ["Review", "Check"]


def test_a_server_without_flows_keeps_the_plain_list(harness):
    errors = _correction(harness, NEW_DOCUMENTS_CHECK, options=OPTIONS)
    assert errors[0] == ("Operation 1 (add_step): This workspace cannot hold decisions or loops yet. "
                         "Explain that the steps stay a plain list.")


# ---------------------------------------------------------------------------------------------
# What the model sees
# ---------------------------------------------------------------------------------------------

def test_the_model_sees_each_step_with_its_place_and_setup(harness):
    result, saved, _model = _changed(harness, [
        *NEW_DOCUMENTS_CHECK,
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "yes"}},
    ])
    stored = wa.json_copy(saved)
    model = wa.ScriptedModel(wa.reply("explained", "It checks for new documents first."))
    bundle = _services(harness, model)
    with harness.guarded():
        wa.run(wa.request_body(stored=stored, instruction="What does this do?"), bundle, user_id=OWNER_ID)
    draft = model.envelope()["draft"]
    assert draft["format"] == "flow"
    flow = draft["flow"]
    assert [step["kind"] for step in flow] == ["task", "task", "if", "task"]
    decision = flow[2]
    assert decision["looks_at"] == flow[1]["node"]
    assert (decision["answer"], decision["is"], decision["value"]) == ("/are_there_any_new_documents", "eq", True)
    assert flow[1]["result"] == "answers"
    assert flow[1]["answers"] == [{"answer": "/are_there_any_new_documents", "type": "boolean"}]
    assert (flow[3]["inside"], flow[3]["path"]) == (decision["node"], "yes")
    assert "inside" not in flow[0]


# ---------------------------------------------------------------------------------------------
# Refusals for the correction round
# ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("operations, message", [
    ([{"op": "add_step", "key": "new_1", "kind": "if", "place": {"after": "task_1"}},
      {"op": "set_decision", "step": "new_1", "look_at": "task_2"}],
     "Operation 2 (set_decision): A decision can only look at a step that always runs before it."),
    ([*NEW_DOCUMENTS_CHECK,
      {"op": "set_decision", "step": "new_1", "look_at": "new_2", "answer": "urgent", "value": True}],
     "Operation 3 (set_decision): Choose one of the answers the draft lists for that step."),
    ([*NEW_DOCUMENTS_CHECK,
      {"op": "add_answer_check", "step": "new_1", "look_at": "new_2", "question": "Really?", "answer_type": "yes_no"}],
     "Operation 3 (add_answer_check): That step's result already has answers. Use set_decision with one of them."),
    ([*NEW_DOCUMENTS_CHECK,
      {"op": "set_decision", "step": "new_1", "look_at": "new_2", "answer": "are_there_any_new_documents",
       "is": "gt", "value": True}],
     "Operation 3 (set_decision): That comparison does not fit this answer: yes or no answers use is, choices use is or is not."),
    ([{"op": "add_step", "key": "new_1", "kind": "route", "place": {"at": "end"}},
      {"op": "set_skip_target", "step": "new_1", "to": "task_1"}],
     "Operation 2 (set_skip_target): Skip ahead can only go to a later step in the same path."),
    ([{"op": "add_step", "key": "new_1", "kind": "for_each", "place": {"at": "end"}},
      {"op": "set_for_each", "step": "new_1", "over": "task_1"}],
     "Operation 2 (set_for_each): A For each can loop over a step whose result is a list. Use set_task_result with "
     "kind list on that step first."),
    ([{"op": "add_step", "key": "new_1", "kind": "if", "place": {"after": "task_1"}},
      {"op": "move_step", "step": "new_1", "place": {"inside": "new_1", "path": "yes"}}],
     "Operation 2 (move_step): A step cannot be moved inside itself."),
    ([{"op": "add_step", "key": "new_1", "kind": "repeat_until", "place": {"after": "task_1"}},
      {"op": "set_repeat", "step": "new_1", "max_rounds": 150,
       "state": [{"name": "review", "start": "task_1", "next": "task_1"}],
       "stop_when": {"state": "review", "value": "done"}}],
     "Operation 2 (set_repeat): A Repeat until can run at most 100 rounds here (choices.max_repeat_rounds). Use "
     "that many or fewer, and say so in the reply if the user asked for more."),
    ([{"op": "set_task_result", "task": "task_1", "kind": "list", "fields": [{"name": "title", "type": "text"}]},
      {"op": "add_step", "key": "new_1", "kind": "for_each", "place": {"after": "task_1"}},
      {"op": "set_for_each", "step": "new_1", "over": "task_1"},
      {"op": "add_step", "key": "new_2", "kind": "route", "place": {"inside": "new_1", "path": "loop"}},
      {"op": "set_skip_target", "step": "new_2", "to": "end_of_path"}],
     "Operation 5 (set_skip_target): Skip to the end of a path cannot be used inside a loop. Skip to a later step "
     "in the loop instead."),
], ids=["a later step", "an unknown answer", "a check on answers", "a comparison that does not fit",
        "a skip backwards", "a loop over text", "a step inside itself", "more rounds than the limit",
        "the end of a loop's path"])
def test_a_step_set_up_wrongly_goes_back_to_the_model(harness, operations, message):
    errors = _correction(harness, operations)
    assert errors[0] == message


def test_the_model_is_told_the_repeat_round_limit(harness):
    _result, _saved, model = _changed(harness, [
        {"op": "add_step", "key": "new_1", "kind": "task", "place": {"after": "task_1"},
         "name": "Check", "instructions": "Check the summary."},
    ])
    assert model.envelope()["choices"]["max_repeat_rounds"] == 100


def test_step_changes_on_a_draft_that_already_fails_go_back_to_the_model(harness):
    """The save check stops at the draft's own problem, so it cannot vouch for the steps the reply changed."""
    _result, saved, _model = _changed(harness, [
        {"op": "set_task_result", "task": "task_1", "kind": "list", "fields": [{"name": "title", "type": "text"}]},
        {"op": "add_step", "key": "new_1", "kind": "for_each", "place": {"after": "task_1"}},
        {"op": "set_for_each", "step": "new_1", "over": "task_1"},
        {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "loop"}},
    ])
    draft = wa.editor_draft(saved)
    # An unconfigured Skip ahead at the start: the draft fails the save check before Ask AI changes anything.
    draft["flow"]["nodes"].insert(0, {
        "id": "unset-skip", "kind": "route",
        "condition": {"op": "eq", "left": {"literal": True}, "right": {"literal": True}},
        "target": {"node_id": ""},
    })
    # Removing the task the For each loops over leaves the loop with nothing to read.
    reply = wa.reply("changed", "Done.", [{"op": "remove_step", "step": "node_2"}])
    model = wa.ScriptedModel(reply, reply)
    bundle = _services(harness, model)
    body = wa.request_body(draft, stored=saved, instruction="Remove the first task.")
    with harness.guarded(), pytest.raises(WorkflowAssistError):
        wa.run(body, bundle, user_id=OWNER_ID)
    assert [step["kind"] for step in model.envelope()["draft"]["flow"]][:3] == ["route", "task", "for_each"]
    errors = model.envelope(1)["previous_attempt_errors"]
    assert errors[-1] == ("The draft already had this problem, so the steps you changed cannot be checked while "
                          "it stands. Fix it in the same reply, or leave the steps as they are and explain the "
                          "problem.")


def test_a_step_holding_an_approval_task_is_not_removed(harness):
    stored = _seed(harness)
    model = wa.ScriptedModel(wa.reply("changed", "Done.", [
        *NEW_DOCUMENTS_CHECK, {"op": "move_step", "step": "task_2", "place": {"inside": "new_1", "path": "yes"}},
    ]))
    bundle = _services(harness, model)
    with harness.guarded():
        result = wa.run(wa.request_body(stored=stored, instruction="Add a check."), bundle, user_id=OWNER_ID)
    _projection, saved = _save_as_checked(harness, stored, result["candidate"])
    approving = copy.deepcopy(saved)
    _task_named(approving, "Review")["approval"] = {"required": True, "message": "Check the findings."}
    approving = harness.save_personal("approval", approving, actor_user_id=OWNER_ID) or approving
    errors = _correction(harness, [{"op": "remove_step", "step": "node_3"}], stored=approving)
    assert errors[0] == ("Operation 1 (remove_step): A task in that step has an approval step, which only the user "
                         "can remove.")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
