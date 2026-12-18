#!/usr/bin/env python3
# test_workflow_runner_choice_snapshot.py
"""
Functional test for the snapshot a workflow run keeps of its runtime document choice.
Version: 1.0.286
Implemented in: 1.0.286

This test ensures that a workflow that is not durable, with a task whose document action is
"choose", captures its documents and its decision once through the real
`functions_workflow_runner` module. Before 1.0.286 the snapshot called `copy.deepcopy` in a
module that imports only `deepcopy`, so the first capture failed with NameError.

The runner module is imported as it is. Only the seams that reach Azure or settings storage are
replaced: the catalog containers (the shared loop-input fixture), the model client and the set of
enabled document actions. Nothing supplies a name the runner module itself does not have.
"""

import importlib
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

import test_orchestration_harness_execution as harness_execution  # noqa: E402
import test_workflow_document_selection as selection_tests  # noqa: E402
from test_workflow_document_picker_recent_targets import document_actions_over_stubs  # noqa: E402


# Register the shared fixtures explicitly; pytest injects them by parameter name.
catalog = selection_tests.catalog
initialized_application = harness_execution.initialized_application
__all__ = ['catalog', 'initialized_application']
action = selection_tests.action
ENABLED = {'none', 'analyze', 'search', 'comparison', 'merge'}


@pytest.fixture
def runner_module(initialized_application):
    # Imported over the offline application before the catalog fixture stubs its storage.
    return importlib.import_module('functions_workflow_runner')


def real_runner(runner, monkeypatch, catalog, decision):
    """The real runner module, run without a durable execution, with an offline model client."""
    calls = []

    def create(**parameters):
        calls.append(parameters)
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=json.dumps(decision), refusal=None))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    client.with_options = lambda **_options: client
    monkeypatch.setattr(runner, 'current_workflow_execution', lambda: None)
    monkeypatch.setattr(runner, '_raise_if_workflow_run_cancelled', lambda *_args: None)
    monkeypatch.setattr(runner, '_resolve_model_workflow_client', lambda *_args: (client, 'test-model', 'test'))
    monkeypatch.setattr(runner, 'get_settings', lambda: catalog.settings)
    monkeypatch.setattr(runner, 'get_enabled_document_action_types', lambda **_kwargs: set(ENABLED))
    monkeypatch.setattr(runner, '_get_recent_workflow_document_limit', lambda *_args: 10)
    workflow = {**catalog.workflow, 'active_task': {'id': 'one', 'instructions': 'Summarize the captured files.'},
                '_task_document_selection_snapshots': {}}
    return runner, workflow, calls


def selected_sources_action():
    return {'type': 'choose', 'target_mode': 'selected', 'document_ids': ['selected'],
            'document_sources': [{'scope_type': 'personal', 'document_id': 'selected'}]}


@pytest.mark.parametrize('capture', ['recent', 'selected'])
def test_non_durable_choice_is_captured_once_and_kept_apart_from_the_caller(runner_module, monkeypatch, catalog, capture):
    """Covers both snapshot writes: the decision (every capture) and the selected sources."""
    catalog.add_document('selected', _ts=int(time.time()))
    runner, workflow, calls = real_runner(runner_module, monkeypatch, catalog, {'action': 'analyze', 'summary': 'Read the files.'})
    config = action(kind='choose') if capture == 'recent' else selected_sources_action()
    snapshots = workflow['_task_document_selection_snapshots']
    with document_actions_over_stubs():
        first, summary = runner._resolve_workflow_runtime_choice(workflow, config, catalog.settings, 'run')
        expected_keys = {'document-choice:one'} | (
            {'document-choice-inputs:one'} if capture == 'selected' else set())
        saved_keys = set(snapshots)
        assert expected_keys <= saved_keys
        saved = json.dumps({key: snapshots[key]['inputs'] for key in expected_keys}, sort_keys=True, default=str)

        again, summary_again = runner._resolve_workflow_runtime_choice(workflow, config, catalog.settings, 'run')
        assert first['document_ids'] == again['document_ids'] == ['selected']
        assert summary == summary_again
        model_calls = len(calls)
        assert model_calls == 1, 'The second call reuses the saved decision.'

        # The caller's action and its source list are the objects the snapshot was built from.
        if capture == 'recent':
            config['document_selection']['scopes'].append({'scope_type': 'public', 'scope_id': 'public-1'})
        else:
            config['document_sources'][0]['document_id'] = 'changed'
        config['type'] = 'changed'
        after = json.dumps({key: snapshots[key]['inputs'] for key in expected_keys}, sort_keys=True, default=str)
        assert after == saved, "Changing the caller's inputs does not change the snapshot."


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
