#!/usr/bin/env python3
# test_orchestration_saved_runs_memory_change.py
"""
Functional test for saved runs that ended because a memory was saved.
Version: 1.0.423
Implemented in: 1.0.423

This test ensures that real runs of a deployment, which ended with "Saved step inputs changed" when
their person saved a memory in another conversation, now go on and finish. Each case is the plan and
the step states the application stored, with ids, names and text replaced
(``test_support/orchestration_saved_runs_memory_change_cases.json``).

The plan is run by the production executor to the state it was saved in, a memory is saved, and the
driver that met the comparison continues it: the scheduler, the route a form's answer goes through, or
the server's own next attempt. Real leases, checkpoints, retained results, file rendering and the
comparison run. What the workflow run, the action and the first draft of the files return is
doubled, and so are storage transport and the model. Inputs taken from earlier turns are left out.
"""

import importlib
import json
import os
import sys
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Blueprint, Flask

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_action_credentials_orchestration_continuation import configure_real_credentials  # noqa: E402
from test_action_personal_credentials import CredentialContainer, manifest  # noqa: E402
from test_orchestration_server_continuation_approval import _wait_for  # noqa: E402
from test_orchestration_waiting_run_holdings import ACTION, NEW_MEMORY, OLD_MEMORY, World  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402

CASES = json.loads(
    (Path(__file__).parent / 'test_support' / 'orchestration_saved_runs_memory_change_cases.json')
    .read_text(encoding='utf-8')
)['cases']
FOLLOWED = 'chat_turn_followed_after_a_failed_check'
WAITING = [name for name, case in CASES.items() if case['refused_by'] in ('scheduler', 'form_answer')]
WORKFLOW_SETTINGS = {
    'enable_chat_orchestration_workflow_runs': True, 'enable_chat_workflow_results': True,
    'enable_chat_orchestration_workflow_run_wait': True, 'allow_user_workflows': True,
    'enable_chat_orchestration_actions': True, 'chat_orchestration_max_steps': 12,
}
PLANNING = {
    'conversation_private': True, 'workflow_runs': {'ready': True},
    'catalog': {'workflows': [{'handle': 'wf-1', 'name': 'Saved workflow'}]},
    'handles': {'workflows': {'wf-1': {'id': 'workflow-1'}}},
}
FORM_ID = 'input-saved-run'
DECK = {
    'schema_version': 'prepared_slide_deck_v1', 'slide_count': 1, 'slides': [{
        'layout': 'title_and_content', 'title': 'Summary', 'shapes': [{
            'type': 'text_box', 'box': {'left': 0.5, 'top': 1.6, 'width': 6, 'height': 2},
            'paragraphs': [{'text': 'One finding.'}], 'font_size': 18,
        }],
    }],
}


class SavedRun(World):
    """One saved run, brought back to the state it was saved in."""

    def __init__(self, name):
        super().__init__()
        self.case = deepcopy(CASES[name])
        self.closing = None
        self.on_failure = None

    def setUp(self):
        super().setUp()
        self.settings.update(WORKFLOW_SETTINGS)
        self.actions = [ACTION, {**ACTION, 'action_ref': 'action:v1:global:other', 'id': 'other'}]
        for step in self.case['steps']:
            if step['arguments'].get('action_ref') == 'ACTION':
                step['arguments']['action_ref'] = ACTION['action_ref']
            if step['arguments'].get('agent_name') == 'AGENT':
                step['arguments']['agent_name'] = 'RecoveryAgent'
        if any(step['arguments'].get('document_ids') for step in self.case['steps']):
            documents = self.harness.native_io()
            documents.__enter__()
            self.closing = documents
        for module in (self.route, self.harness.execution, self.harness.bootstrap):
            if hasattr(module, 'resolve_action_catalog'):
                self.monkeypatch.setattr(module, 'resolve_action_catalog', lambda *a, **k: deepcopy(self.actions))
        executor = self.modules.executor
        application_adapter = executor._dependency_adapter
        saved = {row['step_id']: row for row in self.case['saved_steps']}
        self.waiting_step = next((key for key, row in saved.items() if row.get('wait')), None)
        self.form = self.case['refused_by'] == 'form_answer'
        if self.form:
            self.open_forms()

        def adapter(capability_id):
            if capability_id == 'render_file':
                return application_adapter(capability_id)

            def run(step, context, **kwargs):
                step_id = step['step_id']
                state = saved[step_id]
                if step_id == self.waiting_step and self.form:
                    return self.ask(step, context, kwargs)
                if step_id == self.waiting_step:
                    self.calls.append(step_id)
                    return self.wait_for(step, context)
                self.calls.append(step_id)
                if state['status'] == 'failed' and self.on_failure is not None:
                    # As saved: the step fails. Its person saves a memory before what follows starts.
                    happened, self.on_failure = self.on_failure, None
                    happened()
                    return self.modules.schema.build_step_result(
                        status='failed', failure=self.modules.schema.build_failure(state['failure']),
                    )
                if step_id != self.case['final_response']['step_id'] or state['status'] == 'failed':
                    return self.modules.schema.build_step_result(
                        task_result=self.commit(context.result_service, step, context.result_producer(step),
                                                context.result_input_fingerprint_for_step(step_id),
                                                context.result_guard_token_for_step(step_id)),
                        summary='Prepared.',
                    )
                return application_adapter(capability_id)(step, context, **kwargs)
            return run

        self.monkeypatch.setattr(executor, '_dependency_adapter', adapter)
        # A calculation step does not go through the adapters.
        self.monkeypatch.setattr(executor, '_native_step_bridge', lambda *args: SimpleNamespace(
            execute=adapter('tabular_analyze'),
        ))
        self.monkeypatch.setattr(self.harness.execution, '_dependency_adapter', adapter, raising=False)

    def doCleanups(self):
        try:
            if getattr(self, 'closing', None) is not None:
                self.closing.__exit__(None, None, None)
                self.closing = None
        finally:
            super().doCleanups()

    def open_forms(self):
        """The store of saved forms, and the route a person's answer continues its run through."""
        state = importlib.import_module('functions_action_credential_state')
        self.monkeypatch.setattr(state, '_container', CredentialContainer('user_id'))
        configure_real_credentials(self.harness, self.monkeypatch, manifest())
        routes = importlib.import_module('route_backend_user_input')
        for name, value in {
            'get_current_user_id': lambda: self.user_id, 'login_required': lambda function: function,
            'user_required': lambda function: function, 'close_person_wait_alerts': lambda **kwargs: 0,
        }.items():
            self.monkeypatch.setattr(routes, name, value)
        orchestration = importlib.import_module('route_backend_orchestration')
        self.monkeypatch.setattr(orchestration, 'cosmos_conversations_container', self.harness.conversations)
        self.monkeypatch.setattr(orchestration, 'cosmos_messages_container', self.harness.messages)
        self.monkeypatch.setattr(
            importlib.import_module('functions_authentication'), 'get_user_profile_image', lambda: None,
        )
        app = Flask('answered-form')
        app.secret_key = 'local-test-only'
        blueprint = Blueprint('answered-form', __name__)
        routes.register_route_backend_user_input(blueprint)
        app.register_blueprint(blueprint)
        self.form_client = app.test_client()
        with self.form_client.session_transaction() as browser:
            browser['user'] = {'oid': self.user_id, 'roles': ['User']}
            browser['action_credentials_csrf_token'] = 'fixture-token'

    def ask(self, step, context, kwargs):
        """The step asks its person, as the action did; once answered it returns its result."""
        state = importlib.import_module('functions_action_credential_state')
        owner = importlib.import_module('functions_user_input')
        adapters = importlib.import_module('functions_orchestration_adapters')
        stops = importlib.import_module('agent_interaction_contracts')
        try:
            form = owner.read_request(self.user_id, FORM_ID)
        except LookupError:
            self.calls.append(step['step_id'])
            form = state.create(self.user_id, {
                'id': FORM_ID, 'record_type': 'user_input_request', 'conversation_id': self.conversation_id,
                'status': 'pending', 'continuation': adapters._credential_step_continuation(step, context),
                'expires_at': time.time() + 86400,
            })
        if form['status'] != 'continuing':
            return adapters._credential_wait_result(stops.UserInputRequired({'id': FORM_ID}), kwargs.get('emit'))
        return self.modules.schema.build_step_result(task_result=self.commit(
            context.result_service, step, context.result_producer(step),
            context.result_input_fingerprint_for_step(step['step_id']),
            context.result_guard_token_for_step(step['step_id']),
        ), summary='Done.')

    def go_on(self):
        """What the run waits for is there, and whoever continued the real run continues it."""
        if not self.form:
            self.finish_wait()
            return self.tick()
        state = importlib.import_module('functions_action_credential_state')
        form = importlib.import_module('functions_user_input').read_request(self.user_id, FORM_ID)
        state.replace(self.user_id, form, {'status': 'answered', 'submission_id': 'answer-once'}, form['_etag'])
        response = self.form_client.post(
            f'/api/v2/user-input/{FORM_ID}/continue', json={'submission_id': 'answer-once'},
            headers={'X-CSRFToken': 'fixture-token'},
        )
        assert response.status_code == 200, response.get_data(as_text=True)
        response.get_data()
        return self.record()

    def wait_for(self, step, context):
        contracts = importlib.import_module('functions_orchestration_result_contracts')
        stamp = context.result_input_fingerprint_for_step(step['step_id'])
        self.pending = {'step': deepcopy(step), 'producer': context.result_producer(step), 'stamp': stamp}
        return self.modules.schema.build_step_result(
            status='waiting', task_result=contracts.TaskResult(self.pending['producer'], step['role'], 'pending', ()),
            wait={'kind': 'orchestration_result', 'input_fingerprint': stamp},
        )

    def commit(self, service, step, producer, stamp, token):
        """Retain one result of each kind the step declares."""
        results = importlib.import_module('functions_orchestration_results')
        complete = importlib.import_module('test_support.orchestration_results').complete
        values = {
            'markdown-v1': 'Prepared text.',
            'structured-v1': {
                'version': 'orchestration-gathered-content-v1', 'capability_id': step['capability_id'],
                'content_scope': 'reported_external_content', 'evidence': [], 'citations': [],
                'notes': ['The outside work finished.'], 'limitations': [],
            },
        }
        return service.persist_task_result(
            producer=producer, role=step['role'], status='complete', sources=[], origin='generated',
            outputs=[self.output(results.NamedOutput, output, values, complete(1)) for output in step['outputs']],
            guard_token=token, input_fingerprint=stamp,
        )

    @staticmethod
    def output(named, declared, values, complete):
        if declared['kind'] == 'records-v1':
            declared = {'columns': [{'name': 'Item_ID', 'value_type': 'string', 'nullable': False}], **declared}
            columns = importlib.import_module('functions_orchestration_result_contracts').RecordColumn
            return named(
                declared['name'], declared['kind'], [{column['name']: 'A' for column in declared['columns']}],
                complete, columns=tuple(columns.from_dict(column) for column in declared['columns']),
            )
        return named(
            declared['name'], declared['kind'],
            deepcopy(DECK if declared.get('profile') else values[declared['kind']]), complete,
        )

    def finish_wait(self):
        """The workflow run or the form answer the run waits for is there at the next continuation."""
        results = importlib.import_module('functions_orchestration_results')
        recover = results.OrchestrationResults.recover_task_result

        def committed(service, *, producer, input_fingerprint):
            found = recover(service, producer=producer, input_fingerprint=input_fingerprint)
            if found is None and producer.step_id == self.waiting_step:
                assert input_fingerprint == self.pending['stamp']
                self.commit(service, self.pending['step'], producer, input_fingerprint,
                            self.record()['execution_lease']['token'])
                found = recover(service, producer=producer, input_fingerprint=input_fingerprint)
            return found

        self.monkeypatch.setattr(results.OrchestrationResults, 'recover_task_result', committed)

    def _plan_document(self):
        plan = super()._plan_document()
        steps = []
        for step in self.case['steps']:
            steps.append({**deepcopy(step), 'title': step['step_id'], 'status': 'pending'})
        plan.update(steps=steps, final_response=deepcopy(self.case['final_response']))
        if self.case['workflow_run_waits']:
            plan['workflow_run_waits'] = deepcopy(self.case['workflow_run_waits'])
        return plan

    def start(self):
        plan = self.plan_attempt()
        record = self.runs.items[self.conversation_id, plan['run_id']]
        record['workflow_planning'] = deepcopy(PLANNING)
        self.sent = frames_of(self.run_attempt(plan))
        return self.record()

    def tick(self):
        scheduler_test = importlib.import_module('test_orchestration_harness_scheduler')
        self.outcome, _, _ = scheduler_test.tick(self.harness)
        return self.record()

    def states(self):
        return {row['step_id']: row['status'] for row in self.record()['execution_steps']}


def frames_of(response):
    from test_support.orchestration_recovery import frames
    return frames(response)


def test_version_includes_the_fix():
    assert_app_version_at_least('1.0.423')


def restored(run):
    """Run the saved plan to the state it was saved in."""
    assert run.start()['status'] == 'waiting', run.sent[-1]
    done = {row['step_id'] for row in run.case['saved_steps'] if row['status'] == 'completed'}
    for _ in range(6):  # Files are made by the scheduler, a few at a pass.
        if all(run.states().get(step_id) == 'completed' for step_id in done):
            return
        run.tick()
    raise AssertionError(run.states())


@pytest.mark.parametrize('name', WAITING)
def test_a_saved_waiting_run_goes_on_after_a_memory_is_saved(name):
    with SavedRun(name) as run:
        case = run.case
        assert case['failure'] == 'recovery_changed' and case['changed'] == ['memory_digest']
        restored(run)
        before, files = list(run.calls), run.harness.blobs.file_uploads
        assert files >= sum(step['capability_id'] == 'render_file' for step in case['steps'])
        run.memories = [OLD_MEMORY, NEW_MEMORY]
        waiting = run.tick()
        assert waiting['status'] == 'waiting', waiting.get('failure')
        ended = run.go_on()
        assert ended['status'] == 'completed', ended.get('failure')
        left = [row['step_id'] for row in case['saved_steps'] if row['status'] == 'waiting'][1:]
        assert run.calls == [*before, *left], 'Only what was left ran.'
        assert run.harness.blobs.file_uploads == files, 'No file was made again.'
        assert NEW_MEMORY in str(run.model.calls[-1])


def test_the_server_follows_a_saved_failed_run_after_a_memory_is_saved():
    """The answer step failed, the server decided to follow it, and could not prepare the attempt."""
    with SavedRun(FOLLOWED) as run:
        run.settings.update(
            enable_chat_orchestration_reactive_loop=True, enable_chat_orchestration_one_turn=True,
            chat_orchestration_max_recovery_rounds=1,
        )
        run.on_failure = lambda: setattr(run, 'memories', [OLD_MEMORY, NEW_MEMORY])
        first = run.start()
        assert first['status'] == 'failed' and first['failure']['code'] == run.case['failure'], first.get('failure')

        def followed():
            child_id = run.record().get('latest_attempt_run_id')
            child = run.record(child_id) if child_id else None
            return child if child and child['status'] in ('completed', 'failed', 'waiting') else None

        child = _wait_for(followed, seconds=40, what='the next attempt')
        for _ in range(6):
            if child['status'] != 'waiting':
                break
            run.tick()
            child = run.record(child['id'])
        assert child['status'] == 'completed', child.get('failure')
        assert child['attempt_index'] == 2 and child['server_continuation'] is not None
        assert run.calls == ['step1', 'step2', 'step2'], 'The step that had finished is reused.'
        assert run.harness.blobs.file_uploads >= 3


@pytest.mark.parametrize('name, change, code', [
    ('chat_turn_waiting_for_a_workflow', 'settings', 'settings_changed'),
    ('chat_turn_waiting_for_a_workflow', 'shared', 'context_unavailable'),
    ('chat_turn_waiting_for_a_form_after_six_files', 'action', 'action_changed'),
])
def test_a_saved_waiting_run_still_ends_when_something_is_taken_from_it(name, change, code):
    with SavedRun(name) as run:
        restored(run)
        if change == 'settings':
            run.settings['enable_group_workspaces'] = True
        elif change == 'action':
            run.actions = run.actions[1:]
        else:
            conversation = run.harness.conversations.read_item(run.conversation_id, run.conversation_id)
            run.harness.conversations.upsert_item({**conversation, 'collaboration_conversation_id': 'shared-1'})
        ended = run.go_on() if run.form else run.tick()
        assert ended['status'] == 'failed' and ended['failure']['code'] == code, ended.get('failure')
        assert run.detail(ended['id'])['recovery']['eligible'] is False


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
