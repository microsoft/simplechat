#!/usr/bin/env python3
# test_orchestration_run13_findings.py
"""
Functional test for the findings of the ninth test run (build 0.261.552).
Version: 1.0.426
Implemented in: 0.261.553; the image wording under the claim check in 1.0.8; the telemetry
instance refusal retired in 1.0.48

This test ensures that a loop over rows reads the run at most once per interval to ask whether it was
stopped, while a step boundary still asks every time; that a plan over its budget is told the
counts, so a smaller plan is a new finding; that a refused expression says which field broke
which rule and which names do not exist; that a program with a property its schema does not
define is told the property's name; that the reply states what was asked for and not the
check's reasoning; that the answer check is told what the other steps of the plan deliver;
that actions are named to the planner by short labels and restored; that no telemetry
function takes an instance argument, so none is left to refuse (until 1.0.48 an instance the
server did not have was refused as a request); that an attempt that fails the same steps
again for another reason is followed by another plan; and that a revised or edited plan is
told what its earlier results are.
"""

import io
import os
import sys
import types

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.orchestration_attempt_modules import attempt_source
from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

from functions_tabular_relational import normalize_relational_spec  # noqa: E402
from test_orchestration_dependency_runtime import runtime  # noqa: E402,F401 (fixture)
from test_tabular_relational_calculations import field, transform  # noqa: E402

REPOSITORY = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REACTIVE = {'enable_chat_orchestration_reactive_loop': True, 'enable_chat_orchestration_plan_revision': True}


def _read(*parts):
    with io.open(os.path.join(REPOSITORY, *parts), encoding="utf-8") as handle:
        return handle.read()


def _program(*steps, result, output):
    return {
        "version": "tabular-relate-v1",
        "datasets": [{"alias": "sales", "document_id": "sales"}],
        "steps": list(steps), "result": result, "output": output,
    }


def _findings(program):
    found = []
    normalize_relational_spec(program, findings=found)
    return found


# --- the stop check ---------------------------------------------------------------------

def test_a_loop_over_rows_reads_the_run_once_per_interval():
    from functions_tabular_relational import paced_stop_check

    clock = [100.0]
    reads = []

    def cancel_requested():
        reads.append(clock[0])
        return False

    check = paced_stop_check(cancel_requested, interval=1.0, monotonic=lambda: clock[0])
    assert [check() for _ in range(4000)] == [False] * 4000
    assert len(reads) == 1, "one program of five steps over 300 rows asked 3,921 times"
    clock[0] += 0.99
    check()
    assert len(reads) == 1
    clock[0] += 0.02
    check()
    assert len(reads) == 2
    assert (check.asked, check.answered) == (4002, 2)
    assert paced_stop_check(None) is None


def test_a_stop_is_seen_within_the_interval_and_then_kept():
    from functions_tabular_relational import STOP_CHECK_INTERVAL_SECONDS, paced_stop_check

    clock = [0.0]
    stopped = [False]
    check = paced_stop_check(lambda: stopped[0], interval=1.0, monotonic=lambda: clock[0])
    assert check() is False
    stopped[0] = True
    assert check() is False, "inside the interval the last answer stands"
    clock[0] = 1.0
    assert check() is True
    stopped[0] = False
    clock[0] = 50.0
    assert check() is True, "a stop, once seen, is never taken back"
    assert STOP_CHECK_INTERVAL_SECONDS <= 2.0, "a person's Stop should take effect at once"


def test_a_check_that_cannot_be_made_is_raised_every_time():
    from functions_tabular_relational import paced_stop_check

    def lost():
        raise RuntimeError("the lease is gone")

    check = paced_stop_check(lost, interval=60.0, monotonic=lambda: 0.0)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            check()
    assert check.answered == 0, "a failed check is never remembered as not stopped"


def test_the_engine_asks_once_for_a_small_program_and_still_stops():
    from functions_tabular_merge import TabularMergeLimits
    from functions_tabular_relational import TabularRelationalError, calculate_relational_sources

    columns = ("region", "amount")
    rows = [(index + 2, {"region": "east" if index % 2 else "west", "amount": str(index)}) for index in range(300)]
    program = _program(
        {"id": "kept", "op": "project", "input": "sales", "transform": transform(
            field("region", "sales.region"), field("amount", "sales.amount", value_type="number"),
        )},
        {"id": "by_region", "op": "aggregate", "input": "kept",
         "by": [{"column": "kept.region", "name": "region"}],
         "measures": [{"name": "total", "operation": "sum", "column": "kept.amount"}]},
        result="by_region", output=transform(
            field("region", "by_region.region"), field("total", "by_region.total", value_type="number"),
        ),
    )
    asked = []

    def not_stopped():
        asked.append(1)
        return False

    calculate_relational_sources(
        program, {"sales": (columns, rows, "Sheet1")}, limits=TabularMergeLimits(),
        cancel_requested=not_stopped, allow_unread=True,
    )
    assert len(asked) == 1, len(asked)
    with pytest.raises(TabularRelationalError) as raised:
        calculate_relational_sources(
            program, {"sales": (columns, rows, "Sheet1")}, limits=TabularMergeLimits(),
            cancel_requested=lambda: True, allow_unread=True,
        )
    assert raised.value.code == "relational_cancelled"


def test_between_pieces_of_work_the_run_is_asked_every_time(runtime):
    import functions_orchestration_executor as executor
    from functions_orchestration_recovery import CheckpointError

    answers = iter([False, False, True])
    probe = executor._make_cancel_probe(lambda: next(answers))
    assert [probe(), probe(), probe()] == [False, False, True], "a stop at a step boundary is seen at once"
    assert probe.asked == 3

    def lost():
        raise RuntimeError("the lease is gone")

    with pytest.raises(CheckpointError):
        executor._make_cancel_probe(lost)()
    assert executor._make_cancel_probe(None)() is False


# --- findings that say what to change ------------------------------------------------------

def test_a_plan_over_its_budget_is_told_the_counts(runtime):
    import functions_orchestration_planner as planner
    from functions_orchestration_schema import PLAN_BUDGET_EXCEEDED_CODE, PlanValidationError

    def refused(count):
        return planner.plan_repair_message(PlanValidationError(
            'The complete plan exceeds the available step budget.',
            code=PLAN_BUDGET_EXCEEDED_CODE, rule='plan_step_budget',
            feedback={'steps_in_the_plan': count, 'steps_a_plan_may_have': 30},
        ))

    first, second = refused(72), refused(60)
    assert '"steps_in_the_plan": 72' in first and '"steps_a_plan_may_have": 30' in first
    assert first != second, "a plan that came back smaller is a new finding, so planning goes on"
    schema = _read("application", "single_app", "functions_orchestration_schema.py")
    assert schema.count("'steps_in_the_plan': len(raw_steps)") == 1
    # From 1.0.158 a step over its document limit is told the names too. From 1.0.208 that is one
    # refusal, whether or not hand-off is offered, and a calculation has no document count.
    assert schema.count("'documents_the_step_names'") == 1


def test_an_expression_that_names_an_undefined_field_says_which(runtime):
    found = _findings(_program(
        {"id": "priced", "op": "derive", "input": "sales", "transform": transform(
            field("total", expression={"op": "add", "values": [{"field": "net"}, {"field": "tax"}]},
                  value_type="number"),
        )},
        result="priced", output=transform(field("total", "priced.total", value_type="number")),
    ))
    feedback = [error.feedback for error in found if (error.detail or {}).get("check") == "transform"]
    assert feedback, [(error.code, error.detail) for error in found]
    assert feedback[0]["field"] == "total"
    assert feedback[0]["rule_broken"].startswith("Tabular transformation")
    names = feedback[0].get("output_fields_it_uses_that_this_spec_does_not_define")
    if names is not None:
        assert names == ["net", "tax"] and feedback[0]["output_fields_this_spec_defines"] == ["total"]


def test_a_malformed_branch_names_its_field(runtime):
    found = _findings(_program(
        {"id": "flagged", "op": "derive", "input": "sales", "transform": transform(
            field("ok", "sales.amount"),
            field("flag", expression={"op": "case", "branches": [{"when": True}], "else": 0}, value_type="number"),
        )},
        result="flagged", output=transform(field("flag", "flagged.flag", value_type="number")),
    ))
    feedback = [error.feedback for error in found if (error.detail or {}).get("check") == "transform"]
    assert feedback and feedback[0]["field"] == "flag" and feedback[0]["field_position"] == 1
    assert "branch" in feedback[0]["rule_broken"]


def test_a_program_wrapped_in_one_property_is_told_its_name(runtime):
    from functions_tabular_relational import TabularRelationalError

    with pytest.raises(TabularRelationalError) as raised:
        normalize_relational_spec({"revised_program": {"version": "tabular-relate-v1"}})
    problems = raised.value.feedback["schema_problems"]
    assert {"properties_the_schema_does_not_define": ["revised_program"]}.items() <= problems[0].items()
    assert len(problems) == len({repr(sorted(problem.items(), key=str)) for problem in problems}), (
        "the same missing properties were stated five times"
    )
    assert "revised_program" not in str(raised.value.detail), "the detail is logged; the name is not"


def test_a_row_that_cannot_be_evaluated_says_its_rule(runtime):
    import functions_orchestration_native_results as native
    from functions_tabular_transformations import TabularTransformationEvaluationError

    correction = native._evaluation_correction(
        TabularTransformationEvaluationError("Numeric value is invalid"),
    )
    assert correction["feedback"] == {"rule_broken": "Numeric value is invalid"}
    from functions_orchestration_turn_ledger import finding_has_detail

    assert finding_has_detail(correction) is True


def test_a_query_that_names_no_column_has_its_own_code(runtime, monkeypatch):
    import functions_native_tabular_compute as compute
    import functions_native_tabular_compute_callback as callback

    def unknown_name(*_args):
        raise NameError("name 'exception_flag' is not defined")

    monkeypatch.setattr(callback, "_pin_native_source", unknown_name)
    with pytest.raises(compute.NativeTabularComputeError) as raised:
        callback._prepare_native_source(None, {}, {}, "user")
    assert raised.value.code == "native_compute_query_name_unknown"
    assert "exception_flag" not in str(raised.value)
    bridge = _read("application", "single_app", "functions_orchestration_native_results.py")
    assert 'result["failure"]["repeats_on_retry"] = True' in bridge


# --- the answer check ---------------------------------------------------------------------

def test_the_reply_states_what_was_asked_not_how_the_check_reasoned(runtime):
    import functions_task_completeness as completeness

    report = {"delivered_with_gaps": True, "requirements": [
        {"id": "requested_content", "status": "missing", "requirement": "Address every explicit obligation.",
         "reason": "It does not place the required [[image:generate_header]] token on its own Markdown line."},
        {"id": "cite_rows", "status": "uncertain", "requirement": "Cite each row.", "reason": "Rows are `not` cited."},
        {"id": "supported_claims", "status": "satisfied", "requirement": "Support claims."},
    ]}
    note = completeness.unmet_requirements_note([report])
    assert note == (
        completeness.UNMET_NOTE_HEADING + "\n- Part of what you asked for may not be covered.\n- Cite each row."
    )
    assert "token" not in note and "image:" not in note and "Markdown line" not in note
    assert set(completeness.UNMET_NOTE_LINES) == {name for name, _ in completeness.NARRATIVE_OBLIGATIONS}


def test_the_check_is_told_what_other_steps_deliver(runtime):
    import functions_orchestration_composition as composition

    csv = {"kind": "file", "description": "A comment-disposition CSV.", "relation": "rendered_as"}
    note = {"kind": "answer", "description": "A short review note.", "relation": "delivers"}
    steps = [
        {"step_id": "prepare_rows", "enabled": True, "deliverable_context": [csv]},
        {"step_id": "write_note", "enabled": True, "deliverable_context": [note]},
        {"step_id": "render", "enabled": True, "deliverable_context": [csv]},
        {"step_id": "disabled", "enabled": False, "deliverable_context": [{"kind": "file", "description": "Off."}]},
    ]
    context = types.SimpleNamespace(plan_steps=steps, completeness_final_step="write_note")
    scope = composition._step_scope(steps[0], context)
    assert scope["this_step_prepares"] == [{"kind": "file", "description": "A comment-disposition CSV."}]
    assert scope["other_steps_of_the_plan_deliver"] == [{"kind": "answer", "description": "A short review note."}]
    assert "not required of this candidate" in scope["step_scope_rule"]
    assert composition._step_scope(steps[1], context) == {}, "the final step answers the whole request"
    alone = types.SimpleNamespace(plan_steps=[steps[0]], completeness_final_step=None)
    assert composition._step_scope(steps[0], alone) == {}
    source = _read("application", "single_app", "functions_orchestration_composition.py")
    assert "**_step_scope(step, context)," in source
    assert "{'image_representation': IMAGE_REPRESENTATION} if images else {}" in source
    assert not hasattr(composition, "IMAGE_PLACED_REPRESENTATION")
    # From 1.0.8 the check reads an image token where its author wrote it, as it reads a chart
    # token (loop proposal, item 51), and is told that the server places the image after it.
    # From 1.0.201 there is no other check, which read the images placed.
    assert "the token its author wrote" in composition.IMAGE_REPRESENTATION


# --- actions --------------------------------------------------------------------------------

def test_actions_are_named_to_the_planner_and_restored(runtime):
    from functions_orchestration_source_names import ActionNames, BoundaryNames, SourceNames

    telemetry = "action:v1:personal:MWNmODZmY2M:YzIxMjhkMjE"
    tickets = "action:v1:personal:MWNmODZmY2M:OTgzOWM5OTg"
    names = BoundaryNames(SourceNames.of(True, ["doc-a"]), ActionNames.of(True, [telemetry, tickets, telemetry]))
    sent = names.outbound({"actions": [{"action_ref": telemetry}, {"action_ref": tickets}],
                           "note": f"Copy {tickets} exactly.", "documents": ["doc-a"]})
    assert sent == {"actions": [{"action_ref": "act:1"}, {"action_ref": "act:2"}],
                    "note": "Copy act:2 exactly.", "documents": ["doc:1"]}
    reply = {"steps": [{"arguments": {"action_ref": "act:2", "document_ids": ["doc:1"]}},
                       {"arguments": {"action_ref": "act:9", "task": "Use act:1 for telemetry."}}]}
    restored = names.inbound(reply)
    assert restored["steps"][0]["arguments"] == {"action_ref": tickets, "document_ids": ["doc-a"]}
    assert restored["steps"][1]["arguments"]["action_ref"] == "act:9", "an unknown label is left for the check"
    off = BoundaryNames(SourceNames.of(False, ["doc-a"]), ActionNames.of(False, [telemetry]))
    assert not off and off.outbound({"action_ref": telemetry}) == {"action_ref": telemetry}
    planner = _read("application", "single_app", "functions_orchestration_planner.py")
    assert "ActionNames.of(by_name, [" in planner


def test_no_telemetry_function_takes_an_instance_to_refuse(runtime):
    # From 0.261.553 an instance argument the telemetry server did not have was refused as a
    # request. In run 16 a chat agent passed the spacecraft's name as the instance and stopped
    # at that refusal, so from 1.0.48 no function takes an instance: each reads the one the
    # action is configured for, and nothing is left to refuse. The schemas and the reads are
    # covered in test_yamcs_no_instance_argument.py.
    import ast

    tree = ast.parse(_read("application", "single_app", "semantic_kernel_plugins", "yamcs_plugin.py"))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "YamcsPlugin")
    methods = {node.name: node for node in owner.body if isinstance(node, ast.FunctionDef)}
    assert not {"_resolve_instance", "_refused_instance"} & set(methods)
    offered = [node for node in methods.values()
               if any("kernel_function" in ast.unparse(decorator) for decorator in node.decorator_list)]
    assert len(offered) == 11
    assert all("instance" not in [argument.arg for argument in node.args.args] for node in offered)
    # A function that refuses a call's arguments says so with this type, for any action; from
    # 1.0.48 Yamcs uses it for a parameter name it cannot address (test_yamcs_parameter_name_refusal.py).
    actions = _read("application", "single_app", "functions_orchestration_actions.py")
    assert "(error_type invalid_argument) performed nothing" in actions


def test_an_action_call_is_recorded_and_never_changes_its_result(runtime, monkeypatch):
    import functions_orchestration_actions as actions

    logged = []
    monkeypatch.setattr(actions, "log_event", lambda message, **facts: logged.append((message, facts["extra"])))
    recorded = []
    monkeypatch.setattr(
        actions, "record_in_step", lambda context, author, kind, finding=None, **facts: recorded.append(facts),
    )
    context = types.SimpleNamespace(conversation_id="c", turn_id="t", run_id="r")

    def call(value, name="list_parameter_history"):
        actions._note_function_result(
            context, types.SimpleNamespace(
                result=types.SimpleNamespace(value=value), function=types.SimpleNamespace(name=name),
            ), 1, {"type": "yamcs"},
        )

    call({"success": True, "rows": []})
    # Errors as a plugin returns them, typed as failed calls (from 1.0.329).
    call({"success": False, "error": "x", "error_type": "invalid_argument", "argument": "parameter",
          "code": "parameter_name_not_qualified", "outcome": "failed"})
    call({"success": False, "error": "x", "error_type": "Not A Token", "outcome": "failed"}, name="Some Model Text")
    assert [extra["function_outcome"] for _, extra in logged] == ["returned", "error", "error"]
    assert logged[0][1]["function_name"] == "list_parameter_history" and logged[0][1]["plugin_type"] == "yamcs"
    assert logged[2][1]["function_name"] is None and logged[2][1]["action_error_type"] is None
    assert [(item["rule"], item["outcome"]) for item in recorded] == [
        ("invalid_argument", actions.FINDING_ASKED_AGAIN), ("function_error", actions.FINDING_NOT_CORRECTABLE),
    ]
    monkeypatch.setattr(actions, "log_event", lambda *_args, **_facts: 1 / 0)
    call({"success": True})


# --- the next attempt -----------------------------------------------------------------------

def _record(run_id, code, **changes):
    record = {
        'id': run_id, 'conversation_id': 'conversation-1', 'status': 'failed', 'attempt_index': 1,
        'failure': {'code': code, 'capability_id': 'tabular_analyze'},
        'plan': {'steps': [
            {'step_id': 'calculate', 'capability_id': 'tabular_analyze'},
            {'step_id': 'answer', 'capability_id': 'compose'},
        ]},
        'execution_steps': [{'step_id': 'calculate', 'status': 'failed', 'failure': {'code': code}}],
    }
    record.update(changes)
    return record


def test_the_same_steps_failing_for_another_reason_are_followed_by_another_plan(runtime):
    import functions_orchestration_progress as progress

    recovery = {
        'eligible': True, 'reason_code': None, 'requires_confirmation': False,
        'retry_step_ids': ['calculate', 'answer'], 'reused_step_ids': [], 'can_revise_plan': True,
    }
    first = _record('run-1', 'result_invalid')
    second = _record('run-2', 'calculation_program_invalid', attempt_index=2, retry_of_run_id='run-1')
    decision, reason = progress.automatic_continuation(second, recovery, REACTIVE, parent=first)
    assert reason is None and decision['kind'] == 'revise_plan', (decision, reason)
    # With no other plan to follow with, the approved plan is tried again, as before.
    alone = {**recovery}
    alone.pop('can_revise_plan')
    decision, reason = progress.automatic_continuation(second, alone, REACTIVE, parent=first)
    assert reason is None and decision['kind'] == 'retry'
    # Different steps failed: the attempt moved, so it goes on.
    moved = _record('run-0', 'result_invalid')
    moved['execution_steps'] = [{'step_id': 'gather', 'status': 'failed', 'failure': {'code': 'step_failed'}}]
    decision, reason = progress.automatic_continuation(second, recovery, REACTIVE, parent={**moved, 'id': 'run-1'})
    assert reason is None and decision['kind'] == 'retry'


# --- earlier results in a revised or edited plan -------------------------------------------

def test_a_revised_plan_is_told_what_its_earlier_results_are(runtime):
    import functions_orchestration_services as services

    reference = types.SimpleNamespace(producer=types.SimpleNamespace(run_id="run-1", step_id="read_comments"))
    runs = [{"id": "run-1", "created_at": "2026-12-03T16:00:00Z", "plan": {"steps": [
        {"step_id": "read_comments", "capability_id": "document_search",
         "arguments": {"document_ids": ["memo"], "native_section": "comments"}},
    ]}}]
    described = []

    # From 1.0.224 the describer is also given the answers that read each result.
    def detail(run, given, documents, shown_in=None):
        described.append((run["id"], documents))
        return {"produced_by": "document_search", "native_section": "comments", "output_name": "prepared",
                "item_count": 3}

    original = services._result_detail
    services._result_detail = detail
    try:
        facts = services.describe_result_aliases(
            {"saved_a": reference, "saved_gone": types.SimpleNamespace(
                producer=types.SimpleNamespace(run_id="run-9", step_id="x"),
            )}, runs,
        )
    finally:
        services._result_detail = original
    assert facts["documents"] == {"saved_a": ["memo"]}
    assert facts["details"]["saved_a"]["produced_by"] == "document_search"
    assert described == [("run-1", ["memo"])]
    editing = _read("application", "single_app", "functions_orchestration_plan_editing.py")
    assert "planner_context['retained_result_details'] = facts.get('details') or {}" in editing
    route = attempt_source()
    # The plan revision after a failed attempt (_revise_failed_plan), the person's revision of a
    # plan (orchestration_revise_plan) and, from 1.0.145, the planner's decision about a gap an
    # answer states (_decide_gap), and from 1.0.177 the check of that revised plan
    # (validate_edited_plan), so an edited plan counts the documents behind earlier results.
    assert route.count("result_alias_facts=_result_alias_facts(conversation_id, user_id),") == 4


def test_an_input_whose_producer_is_not_found_says_what_it_named():
    schema = _read("application", "single_app", "functions_orchestration_schema.py")
    assert "'the_input_names': {" in schema and "'earlier_results_offered': sorted(result_producers or {})[:40]," in schema


def test_one_run_of_a_program_is_timed():
    native = _read("application", "single_app", "functions_orchestration_native_results.py")
    assert '"[ORCHESTRATION_NATIVE] Calculation program evaluated."' in native
    assert native.count("evaluation.log(") == 2
    kept = _read("application", "single_app", "functions_appinsights.py")
    for name in ("evaluationoutcome", "functionname", "plugintype", "functionoutcome", "actionerrortype"):
        assert f'"{name}"' in kept


# --- an action that only reads may run again ------------------------------------------------

def test_read_only_is_the_actions_own_type_never_the_plans_word(runtime):
    from functions_action_manifest import READ_ONLY_ACTION_TYPES, action_is_read_only

    assert action_is_read_only({"type": "yamcs"}) and action_is_read_only({"type": " Yamcs "})
    assert action_is_read_only({"metadata": {"type": "yamcs"}})
    for other in ({"type": "msgraph"}, {"type": "openapi"}, {"type": "snowflake"}, {"type": ""}, {}, None, "yamcs",
                  {"type": "servicenow", "execution_intent": "gather", "read_only": True}):
        assert action_is_read_only(other) is False, other
    assert READ_ONLY_ACTION_TYPES == frozenset({"yamcs", "documentsearch", "documentsearchplugin", "search"}), (
        "a type is added only after its plugin is read"
    )
    plugin = _read("application", "single_app", "semantic_kernel_plugins", "yamcs_plugin.py")
    assert "_validate_read_only_statement(statement)" in plugin, "its one SQL function refuses a write"


def test_the_executor_records_a_step_of_a_read_only_action(runtime):
    import functions_orchestration_executor as executor

    step = {"step_id": "read_telemetry", "capability_id": "action_invoke", "arguments": {}, "role": "gather",
            "title": "Read telemetry", "enabled": True, "depends_on": [], "inputs": {}, "outputs": []}
    reading = types.SimpleNamespace(run_id="run-1", read_only_action_steps={"read_telemetry"})
    record = executor._step_record(reading, step, 0, "failed", {"failure": {"code": "action_results_missing"}},
                                   "2026-12-03T18:32:41Z", "2026-12-03T18:32:56Z", 15000)
    assert record["action_read_only"] is True and record["effects_uncertain"] is False
    acting = types.SimpleNamespace(run_id="run-1", read_only_action_steps=set())
    record = executor._step_record(acting, step, 0, "running", {}, "2026-12-03T18:32:41Z", None, 0)
    assert "action_read_only" not in record and record["effects_uncertain"] is True
    # Read from the action's stored record, where the action is run (from 1.0.249).
    actions = _read("application", "single_app", "functions_orchestration_actions.py")
    assert "if on_read_only is not None and action_is_read_only(manifest):" in actions


def test_a_read_only_action_runs_again_without_confirmation(runtime):
    import functions_orchestration_progress as progress
    import functions_orchestration_recovery as recovery

    failed = {"step_id": "read_telemetry", "capability_id": "action_invoke", "status": "failed",
              "effects_uncertain": True, "failure": {"code": "action_results_missing"}}
    assert recovery._effects_uncertain(failed) is True
    assert recovery._effects_uncertain({**failed, "action_read_only": True}) is False
    assert recovery.read_only_action_step_ids([{**failed, "action_read_only": True}, failed, None]) == {"read_telemetry"}
    assert recovery.read_only_action_step_ids(
        [{"step_id": "write", "capability_id": "compose", "action_read_only": True}],
    ) == frozenset(), "only an action step carries the fact"

    def record(**step):
        return {
            'id': 'run-1', 'conversation_id': 'conversation-1', 'status': 'failed', 'attempt_index': 1,
            'failure': {'code': 'action_results_missing', 'capability_id': 'action_invoke'},
            'plan': {'steps': [
                {'step_id': 'read_telemetry', 'capability_id': 'action_invoke'},
                {'step_id': 'answer', 'capability_id': 'compose'},
            ]},
            'execution_steps': [{
                'step_id': 'read_telemetry', 'capability_id': 'action_invoke', 'status': 'failed',
                'failure': {'code': 'action_results_missing'}, **step,
            }],
        }

    offered = {'eligible': True, 'reason_code': None, 'requires_confirmation': False,
               'retry_step_ids': ['read_telemetry', 'answer'], 'reused_step_ids': []}
    assert progress.automatic_continuation(record(), offered, REACTIVE) == (None, 'external_effect')
    decision, reason = progress.automatic_continuation(record(action_read_only=True), offered, REACTIVE)
    assert reason is None and decision['kind'] == 'retry'
    # The fact on a step of another kind changes nothing for an action that can act.
    mixed = record()
    mixed['execution_steps'].append({'step_id': 'answer', 'capability_id': 'compose', 'action_read_only': True})
    assert progress.automatic_continuation(mixed, offered, REACTIVE) == (None, 'external_effect')


def test_a_step_whose_every_call_returned_an_error_fails(runtime):
    import functions_orchestration_actions as actions

    def failed(value):
        return actions._function_result_outcome(value) == "failed"

    # An error a plugin returns is typed a failed call (from 1.0.329); a result no plugin typed is
    # the service's own data, whatever its keys.
    assert failed({"success": False, "error": "x", "outcome": "failed"}) and failed({"error": "blocked", "outcome": "failed"})
    assert failed('{"success": false, "error": "x", "outcome": "failed"}')
    assert not failed({"success": False, "error": "x"})
    assert not failed({"success": True, "rows": []}) and not failed({"rows": []})
    assert not failed("plain text") and not failed(None) and not failed(["x"])
    source = _read("application", "single_app", "functions_orchestration_actions.py")
    assert "not m365_step and CALL_RETURNED not in outcomes and CALL_NOT_FOUND not in outcomes" in source
    # Only a step that made no call, because its person did not give a value, is left out (from 1.0.269).
    assert "and (outcomes or not not_given)" in source
    assert "rule='function_results_all_errors'," in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
