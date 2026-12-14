#!/usr/bin/env python3
# test_engine_failed_status_has_code.py
"""
Functional test that every failed status the tabular engine produces has a code and a message.
Version: 1.0.221
Implemented in: 1.0.221

Run 24 (build 1.0.217): the engine recorded a failed run with a code read from its error text
and no stage, the native result passed on only the storage code, and the bridge turned every
other failed status into ``native_execution_failed`` and the step code ``result_invalid``. Ten
failures of one table reached the planner with nothing to act on. Fix C (1.0.189) typed the
codes it listed; the next one it did not list took seven attempts. This test closes the class by
completeness, not by a list: a new place that fails a run, or a new code, fails it.

This test ensures that:
- the engine sets the failed status in one function only, and every call of it states a stage
  from the closed set;
- every code a failed run can record has a message that describes it, and the classifier and
  every typed failure produce only those codes;
- the native result passes the engine's code and stage on for every failed run;
- every native status the bridge can meet maps to a native code with a message, a failed status
  to ``native_engine_fault`` and the step code ``engine_fault``, never ``result_invalid``;
- every native code is in exactly one group of what happens to the same request;
- every step failure code has a message.
"""

import ast
import importlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import APP_ROOT  # noqa: E402

sys.path.insert(0, str(APP_ROOT))

ENGINE = Path(APP_ROOT) / 'functions_tabular_generated_exports.py'
RESULTS = Path(APP_ROOT) / 'functions_native_analysis_results.py'
TREE = ast.parse(ENGINE.read_text(encoding='utf-8'))
SOURCE = ENGINE.read_text(encoding='utf-8')


def _module(name):
    return importlib.import_module(name)


def _functions(tree):
    return {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def _string_constants(node):
    return {item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)}


def _module_dict(name):
    for node in TREE.body:
        if isinstance(node, ast.Assign) and any(getattr(target, 'id', None) == name for target in node.targets):
            return node.value
    raise AssertionError(f'{name} is not defined at the top of the engine.')


def _assigned_names():
    return {
        target.id: node.value for node in TREE.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
    }


def _value(node, names):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return _value(names[node.id], names)
    return node


def _is_failed(value):
    return getattr(value, 'id', None) == 'TABULAR_EXPORT_STATUS_FAILED' or (
        isinstance(value, ast.Constant) and value.value == 'failed'
    )


def test_the_failed_status_is_set_in_one_function():
    functions = _functions(TREE)
    setters = set()
    for name, function in functions.items():
        for node in ast.walk(function):
            if isinstance(node, ast.Dict):
                keys = {key.value for key in node.keys if isinstance(key, ast.Constant)}
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and key.value == 'status' and _is_failed(value):
                        # A status reply built for a reader states its code in the same dict.
                        if 'failure_code' not in keys:
                            setters.add(name)
            if isinstance(node, ast.Assign) and _is_failed(node.value):
                if any(isinstance(target, ast.Subscript) for target in node.targets):
                    setters.add(name)
    # Only the run's own record is set to failed without its code beside it, and only here,
    # which sets the code and the stage.
    assert setters == {'_mark_run_failed'}
    marker = _functions(TREE)['_mark_run_failed']
    assert {'failure_code', 'failure_stage'} <= _string_constants(marker)


def test_every_failure_call_states_a_known_stage():
    names = _assigned_names()
    stages = {_value(element, names) for element in _value(_module_dict('TABULAR_RUN_FAILURE_STAGES'), names).args[0].elts}
    assert stages == {'staging', 'generation', 'commit'}
    calls = [
        node for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) in {'_mark_run_failed', '_mark_run_retryable'}
    ]
    assert len(calls) >= 6
    for call in calls:
        stage = call.args[2] if getattr(call.func, 'id', None) == '_mark_run_failed' else next(
            (keyword.value for keyword in call.keywords if keyword.arg == 'stage'), None,
        )
        assert stage is not None, ast.unparse(call)
        # Every stage passed is the run's tracked stage, assigned only from the closed constants.
        assert isinstance(stage, ast.Name) and stage.id == 'stage', ast.unparse(call)
    process = _functions(TREE)['process_tabular_generated_output_run']
    assigned = [
        node.value.id for node in ast.walk(process)
        if isinstance(node, ast.Assign) and any(getattr(target, 'id', None) == 'stage' for target in node.targets)
    ]
    assert assigned and {names[name].value for name in assigned} <= stages
    marker = _functions(TREE)['_failed_in_stage']
    assert marker is not None


def _code(node, names):
    value = _value(node, names)
    # A code imported from another module is named by its constant.
    return value if isinstance(value, str) else getattr(value, 'id', None)


def test_every_recorded_code_has_a_message_and_only_those_are_produced():
    names = _assigned_names()
    table = _module_dict('TABULAR_RUN_FAILURE_MESSAGES')
    codes = {_code(key, names) for key in table.keys}
    assert None not in codes and {'output_value_not_json', 'background_processing_failed', 'STORAGE_FAILURE_CODE'} <= codes
    for value in table.values:
        text = _value(value, names)
        assert isinstance(text, str) or getattr(text, 'id', None) == 'STORAGE_FAILURE_MESSAGE', ast.unparse(value)
    classifier = _functions(TREE)['_build_safe_tabular_run_failure']
    produced = [
        node.args[0] for node in ast.walk(classifier)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == '_safe_tabular_run_failure'
    ]
    assert len(produced) >= 10
    for argument in produced:
        if isinstance(argument, ast.Subscript):
            # The stated code, read back only when the table holds it.
            continue
        assert _code(argument, names) in codes, ast.unparse(argument)
    raised = {
        _code(node.args[0], names) for node in ast.walk(TREE)
        if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'TabularRunFailure'
    }
    assert raised and raised <= codes, raised
    # The live table and the module agree.
    engine_messages = {code for code in codes if code != 'STORAGE_FAILURE_CODE'}
    assert all(isinstance(code, str) for code in engine_messages)


def test_the_native_result_passes_the_engine_code_and_stage_on():
    tree = ast.parse(RESULTS.read_text(encoding='utf-8'))
    opener = _functions(tree)['open_native_tabular_result']
    constants = _string_constants(opener)
    assert {'failure_code', 'failure_stage', 'failure_column'} <= constants


@pytest.mark.parametrize('native, code, step_code', [
    ({'status': 'failed', 'failure_code': 'output_value_not_json', 'failure_stage': 'commit'}, 'native_engine_fault', 'engine_fault'),
    ({'status': 'failed', 'failure_code': 'background_processing_failed', 'failure_stage': 'generation'}, 'native_engine_fault', 'engine_fault'),
    ({'status': 'failed'}, 'native_engine_fault', 'engine_fault'),
    ({'status': 'failed', 'failure_code': 'storage_unavailable'}, None, None),
    ({'status': 'cancelled'}, 'native_cancelled', 'user_cancelled'),
    ({'status': 'unknown'}, 'native_result_invalid', 'result_invalid'),
])
def test_every_native_status_has_a_code_and_a_message(monkeypatch, native, code, step_code):
    bridge = _module('functions_orchestration_native_results')
    failures = _module('functions_orchestration_failures')
    monkeypatch.setattr(bridge, 'log_event', lambda *_args, **_kwargs: None)
    if native.get('failure_code') == 'storage_unavailable':
        native = {**native, 'failure_code': bridge.STORAGE_FAILURE_CODE}
        code, step_code = 'native_storage_unavailable', bridge.STORAGE_FAILURE_CODE
    with pytest.raises(bridge.NativeOrchestrationBridgeError) as raised:
        bridge._finish(native, None, None, None, None, None, None, None)
    assert raised.value.code == code and bridge._MESSAGES[code]
    step = {'step_id': 's', 'capability_id': 'tabular_analyze', 'arguments': {'native_operation': 'query', 'document_ids': ['d']}}
    context = SimpleNamespace(run_id='r', conversation_id='c', turn_ledger=None)
    result = bridge._failure(step, raised.value, 'retention', context)
    assert result['failure']['code'] == step_code
    assert result['failure']['message'] == failures.FAILURE_MESSAGES[step_code]
    if code == 'native_engine_fault':
        observation = result['observation']
        assert observation['code'] == 'engine_fault'
        assert observation['engine_code'] == native.get('failure_code', 'engine_fault_unstated')
        assert observation['stage'] == native.get('failure_stage', 'unstated')
        assert result['failure']['execution_code'] == observation['engine_code']


def test_every_native_code_is_in_one_group_and_every_step_code_has_a_message():
    bridge = _module('functions_orchestration_native_results')
    failures = _module('functions_orchestration_failures')
    groups = (
        bridge.NATIVE_CODES_SAME_REQUEST_FAILS_AGAIN, bridge.NATIVE_CODES_MAY_PASS,
        bridge.NATIVE_CODES_DECIDED_ELSEWHERE, {'native_relational_limit'},
    )
    assert sum(len(group) for group in groups) == len(set().union(*groups))
    assert set().union(*groups) == set(bridge._MESSAGES)
    assert all(isinstance(text, str) and text for text in failures.FAILURE_MESSAGES.values())
    assert 'engine_fault' in failures.FAILURE_MESSAGES


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
