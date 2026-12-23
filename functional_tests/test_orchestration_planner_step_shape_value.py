#!/usr/bin/env python3
# test_orchestration_planner_step_shape_value.py
"""
Functional test for the step-shape correction and the reply a failed planning leaves.
Version: 1.0.99
Implemented in: 1.0.99

This test ensures that a planner which wrote a plan step as something other than an object is
shown, in its correction, the value it wrote (bounded) and the shape a step has, that the value
never reaches the log, and that a turn whose planning fails carries its typed error (code and
rule) on its error frame, on the question the page shows it under, in the turn ledger and in the
planner's telemetry (run 19, FAA-02).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_planner import planner  # noqa: E402,F401 (fixture)
from test_orchestration_dependency_runtime import binding, compose, runtime  # noqa: E402,F401 (fixture)
from test_orchestration_plan_derivation_and_feedback import _plan  # noqa: E402
from test_orchestration_elicitation_routes import empty_history_runtime, plan_doc, sse_frames  # noqa: E402,F401
from test_orchestration_harness_routes import modules, real_http_harness  # noqa: E402,F401 (fixtures)
from test_support.workflow_step_preparers import workflow_step_preparers  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
V2_DIR = REPO_ROOT / "application" / "v2_ui"
LOGIC_CHECK_TS = REPO_ROOT / "functional_tests" / "test_orchestration_planning_failure_detail_logic.ts"


def _schema():
    return sys.modules['functions_orchestration_schema']


def test_a_string_step_is_shown_back_with_the_step_shape(planner):
    schema = _schema()
    written = json.dumps({'step_id': 'PRIVATE_STEP', 'capability_id': 'compose'})
    try:
        schema.validate_dependency_plan(
            {'steps': [compose(), written], 'final_response': binding('draft')},
            available_capability_ids=['compose'],
            workflow_step_preparers=workflow_step_preparers(),
        )
        raise AssertionError('A string step was accepted.')
    except schema.PlanValidationError as error:
        assert error.rule == 'step_shape_invalid'
        assert error.feedback['step_index'] == 1
        assert error.feedback['step_value_kind'] == 'string'
        assert error.feedback['step_value_written'] == written
        assert 'step_value_truncated' not in error.feedback
        shape = error.feedback['step_object_shape']
        assert shape['kind'] == 'object' and shape['required_fields'] == ['capability_id', 'step_id']
        assert set(shape['field_kinds']) <= schema.STEP_FIELDS
        # Diagnostics stay content-free; the correction carries the value.
        assert 'PRIVATE_STEP' not in repr(error.diagnostics)
        correction = planner.plan_repair_message(error)
        assert 'PRIVATE_STEP' in correction and 'step_object_shape' in correction


def test_a_long_value_is_bounded_and_says_so(planner):
    schema = _schema()
    feedback = schema.step_value_feedback('x' * (schema.PLAN_FEEDBACK_MAX_STEP_VALUE + 50))
    assert len(feedback['step_value_written']) == schema.PLAN_FEEDBACK_MAX_STEP_VALUE
    assert feedback['step_value_truncated'] is True
    assert feedback['step_value_length'] == schema.PLAN_FEEDBACK_MAX_STEP_VALUE + 50
    listed = schema.step_value_feedback(['draft'])
    assert listed['step_value_written'] == '["draft"]'


def test_the_planner_sees_its_string_step_and_the_log_does_not(planner, monkeypatch):
    written = json.dumps({'step_id': 'PRIVATE_SECOND', 'capability_id': 'compose'})
    (kind, plan), calls, logged = _plan(planner, [
        {'kind': 'plan', 'steps': [compose(), written], 'final_response': binding('draft')},
        {'kind': 'plan', 'steps': [compose()], 'final_response': binding('draft')},
    ], monkeypatch)
    assert kind == 'plan' and len(calls) == 2
    correction = calls[1]['messages'][-1]['content']
    assert 'PRIVATE_SECOND' in correction and '"required_fields"' in correction
    assert 'PRIVATE_SECOND' not in repr(logged)


def test_a_failed_planning_projects_its_typed_error_onto_the_question():
    """The question's public metadata carries the code and rule the page shows under its alert."""
    planning = __import__('functions_orchestration_planning')
    state = planning.new_planning_attempt(
        {'conversation_id': 'conversation-1', 'message': 'Break it down.'}, 'turn-1', 'submission-1',
    )
    state.update(
        status='failed', error='The request could not be planned. Please retry.',
        error_code='plan_structure_invalid', error_rule='step_shape_invalid', error_attempt=2,
    )
    question = {
        'id': 'question-1', 'conversation_id': 'conversation-1', 'role': 'user', 'content': 'Break it down.',
        'metadata': {'orchestration_turn_id': 'turn-1', planning.PLANNING_METADATA: state},
    }
    public = planning.public_planning_message(question)['metadata']['orchestration']
    assert public['planning_status'] == 'failed'
    assert public['planning_error'] == 'The request could not be planned. Please retry.'
    assert public['planning_error_code'] == 'plan_structure_invalid'
    assert public['planning_error_rule'] == 'step_shape_invalid'
    assert planning.PLANNING_METADATA not in planning.public_planning_message(question)['metadata']
    # A masked question drops every planning field, the typed ones included.
    masked = {**question, 'metadata': {**question['metadata'], 'masked': True}}
    hidden = planning.public_planning_message(masked)['metadata']['orchestration']
    assert not any(key.startswith('planning_') for key in hidden)


def test_a_failed_planning_is_typed_on_the_frame_in_the_ledger_and_in_telemetry(
    empty_history_runtime, modules, monkeypatch,
):
    """Through the real plan route: a string step twice ends planning, and every record says why."""
    runtime = empty_history_runtime
    runtime.harness.settings['enable_chat_orchestration_turn_ledger'] = True
    ledger_module = sys.modules['functions_orchestration_turn_ledger']
    planner_module = sys.modules['functions_orchestration_planner']
    logged = []
    for module in (ledger_module, planner_module):
        original = module.log_event
        monkeypatch.setattr(module, 'log_event', lambda message, *args, _original=original, **kwargs: (
            logged.append((message, kwargs.get('extra') or {})), _original(message, *args, **kwargs),
        )[-1])
    written = json.dumps(plan_doc()['steps'][0])
    proposal = plan_doc()
    proposal['steps'] = [*proposal['steps'], written]
    runtime.harness.replies.extend([json.dumps(proposal)] * 3)
    response = runtime.client.post('/api/v2/orchestration/plan', json={
        'conversation_id': 'conversation-1', 'turn_id': 'shape-turn', 'message': 'Break it down.',
        'approval_mode': 'manual', 'planning_submission_id': 'submission-1',
    }, buffered=True)
    failure = next(frame for frame in sse_frames(response) if frame.get('error'))
    assert failure['code'] == 'plan_structure_invalid' and failure['error_rule'] == 'step_shape_invalid'
    assert failure['error_attempt'] == 2
    # The planner's correction showed it the string it wrote.
    assert len(runtime.harness.model_calls) == 2
    assert 'step_value_written' in json.dumps(runtime.harness.model_calls[1], default=str)
    turn = runtime.client.get(
        '/api/v2/orchestration/turns/shape-turn', query_string={'conversation_id': 'conversation-1'},
    ).get_json()['turn']
    assert turn['status'] == 'failed' and turn['error_code'] == 'plan_structure_invalid'
    assert turn['error_rule'] == 'step_shape_invalid'
    planned = [extra for message, extra in logged if 'could not be planned' in message]
    assert planned and planned[-1]['validation_rule'] == 'step_shape_invalid'
    assert planned[-1]['refusal_repeated'] is True and planned[-1]['step_value_kind'] == 'string'
    # The value is model-only: never in a log record.
    assert '"capability_id"' not in json.dumps(logged, default=str)
    recorded = [extra for message, extra in logged if message.endswith('Turn recorded.')]
    assert recorded and recorded[-1]['turn_outcome'] == 'plan_failed'
    ledger = ledger_module.read_turn_ledger(runtime.harness.runs, 'conversation-1', 'owner', 'shape-turn')
    ended = [entry for entry in ledger['entries'] if entry['kind'] == 'ended' and entry.get('author') == 'planner']
    assert ended and ended[-1]['outcome'] == 'failed'
    assert ended[-1]['code'] == 'plan_structure_invalid' and ended[-1]['rule'] == 'step_shape_invalid'


def test_the_page_shows_the_typed_error_under_the_alert():
    """Bundle and run the TypeScript logic check against the page's own module."""
    assert (V2_DIR / "node_modules").exists(), (
        "application/v2_ui/node_modules is absent; restore the existing frontend dependencies"
    )
    bundle = V2_DIR / "node_modules" / ".cache-planning-failure-detail-check.mjs"
    try:
        subprocess.run(
            [
                "npx", "--no-install", "esbuild", str(LOGIC_CHECK_TS), "--bundle", "--platform=node",
                "--format=esm", "--packages=external", "--define:import.meta.env={}",
                f"--outfile={bundle}", "--log-level=error",
            ],
            cwd=str(V2_DIR), check=True, shell=(sys.platform == "win32"),
        )
        result = subprocess.run(
            ["node", str(bundle)], cwd=str(V2_DIR), capture_output=True, text=True,
            shell=(sys.platform == "win32"),
        )
    finally:
        if bundle.exists():
            bundle.unlink()
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("  ok  ") == 3, result.stdout


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
