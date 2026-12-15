#!/usr/bin/env python3
# test_orchestration_run25_table_reach.py
"""
Functional test for the documents that reach an answer step, read the same way at plan and run time.
Version: 1.0.242
Implemented in: 1.0.242

Run 25 (build 1.0.235), OAGT-04: an answer step read two agent steps, which read a table step. The
plan rule required the answer to declare the table (``tabular_requirement_required``); the run-time
check counted only each direct input's own sources, where an agent result names none, and refused
the step on all four attempts (``result_tabular_sources_incomplete``). The step's failure said only
``result_invalid``, and each revision's reworded instruction passed the repeat rule.

This test ensures that:
- for each shape of plan, the run-time check accepts a requirement exactly when the plan rule does:
  a table read directly, behind one or two agent steps or an action, behind a composed answer, and
  behind an earlier turn's result, composed part way or composed itself;
- every contract code raised while an answer step's inputs are prepared has an observation, with
  its facts, and every refusal of the tabular check states a rule or its document ids;
- a refused step's record holds the observation, the contract's code and a subject that does not
  change when the step renames its inputs;
- a revision that would meet the refused condition is refused after one failure when the failure
  states the same inputs fail the same way, whatever its instruction and input names, and one that
  changes what its inputs read is not;
- on OAGT-04's saved attempts (scrubbed fixture), attempt 1's plan passes the run-time check; with
  the lineage walk turned off it is refused, the planner's context holds the code and the ids, and
  the saved plans of attempts 2, 3 and 4 are refused as the same condition.
"""

import ast
import importlib
import inspect
import json
import os
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_orchestration_dependency_runtime import compose, runtime  # noqa: E402,F401 (fixture)
from test_orchestration_harness_routes import modules  # noqa: E402,F401 (fixture)

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'orchestration_run25_table_reach_saved_attempts.json'
SAVED = json.loads(FIXTURE.read_text(encoding='utf-8'))['attempts']
TABLE, REPORT = 'doc-2', 'doc-1'
OUTPUT_OF = {
    'tabular_analyze': ('analysis', 'structured-v1'), 'document_analyze': ('report', 'markdown-v1'),
    'agent_invoke': ('prepared', 'structured-v1'), 'action_invoke': ('prepared', 'structured-v1'),
    'compose': ('answer', 'markdown-v1'),
}


def _bound(step_id=None, output=None, alias=None):
    return {
        'binding': {
            'version': 'orchestration-input-binding-v1', 'step_id': step_id, 'output_name': output,
            'existing_result': alias,
        },
        'allow_partial': True,
    }


def _step(step_id, capability_id, *reads, documents=(), requirement=None):
    """One plan step; ``reads`` are step ids with their capability, or ``alias:`` names."""
    inputs = {}
    for index, read in enumerate(reads):
        if isinstance(read, str):
            inputs[f'input_{index}'] = _bound(alias=read)
        else:
            inputs[f'input_{index}'] = _bound(read['step_id'], OUTPUT_OF[read['capability_id']][0])
    name, kind = OUTPUT_OF[capability_id]
    arguments = {'document_ids': list(documents)} if documents else {}
    if capability_id == 'compose':
        arguments['instruction'] = f'Write {step_id}.'
    if requirement is not None:
        arguments['tabular_requirement'] = requirement
    return {
        'step_id': step_id, 'capability_id': capability_id, 'enabled': True, 'inputs': inputs,
        'role': 'gather' if capability_id in ('agent_invoke', 'action_invoke') else 'reason',
        'arguments': arguments, 'outputs': [{'name': name, 'kind': kind}], 'depends_on': [],
    }


class _World:
    """The real result service, executor context and answer adapter, with results kept in memory."""

    def __init__(self, runtime):  # noqa: F811
        self.runtime = runtime
        self.case = runtime.make([compose('answer')], ['The answer.'])
        self.context, self.fixture = self.case.context, self.case.fixture
        self.context.result_aliases = {}
        # The executor gives each running step its input fingerprint.
        self.context._result_input_fingerprint_for_step = lambda step_id: 'a' * 64

    @property
    def service(self):
        return self.context.result_service

    def plan(self, steps):
        self.fixture.runs['run-1']['plan']['steps'] = deepcopy(steps)

    def retain(self, step, *, run_id=None, earlier=None):
        """Keep one step's result as its producer does: its own sources, and its inputs as upstream."""
        producer = self.context.result_producer(step)
        if run_id is not None:
            producer = replace(producer, run_id=run_id)
        upstream = []
        for declared in step['inputs'].values():
            binding = declared['binding']
            if binding['existing_result']:
                upstream.append(self.context.result_aliases[binding['existing_result']])
            else:
                tasks = earlier if earlier is not None else self.context.task_results
                upstream.append(tasks[binding['step_id']].output(binding['output_name']))
        from test_support.orchestration_results import source

        sources = [
            source(document_id) for document_id in step['arguments'].get('document_ids') or ()
        ] if step['capability_id'] != 'compose' else []
        self.fixture.sources.update({item['document_id']: item for item in sources})
        outputs = [
            self.runtime.NamedOutput(
                item['name'], item['kind'],
                'Text.' if item['kind'] == 'markdown-v1' else {'version': 1, 'value': step['step_id']},
                self.runtime.complete(1),
            )
            for item in step['outputs'] if item['kind'] != 'records-v1'
        ]
        task = self.service.persist_task_result(
            producer=producer, role=step['role'], status='complete', outputs=outputs, sources=sources,
            origin='grounded' if sources or upstream else 'generated', guard_token='owned-execution-token',
            upstream=tuple(dict.fromkeys(upstream)),
        )
        (earlier if earlier is not None else self.context.task_results)[step['step_id']] = task
        return task

    def check(self, step):
        """The run-time check, as the answer step calls it. None, or the contract error."""
        readers = self.runtime.result_runtime.resolve_step_inputs(step, self.context)
        try:
            self.runtime.result_runtime.validate_tabular_requirement_readers(
                step, readers, self.service,
                plan_producers=frozenset(task.producer for task in self.context.task_results.values()),
            )
        except self.runtime.contracts.ResultContractError as error:
            return error
        return None

    def answer(self, step):
        return self.runtime.composition.adapter_compose(
            step, self.context, settings=self.case.settings, user_id='owner',
        )


@pytest.fixture
def world(runtime):  # noqa: F811
    return _World(runtime)


def _plan_rule(schema, steps, producers=None, documents=None):
    """The plan rule's finding for the plan, or None when it accepts it."""
    try:
        schema._validate_tabular_composition_requirements(
            {'steps': deepcopy(steps)}, {TABLE: 'tabular', REPORT: 'document'},
            result_producers=producers, result_documents=documents,
        )
    except schema.PlanValidationError as error:
        return error.rule
    return None


# One reading at both times ---------------------------------------------------------------


OVERVIEW = {'mode': 'overview', 'document_ids': [TABLE]}


def _shape(name, requirement=OVERVIEW):
    table = _step('table', 'tabular_analyze', documents=[TABLE])
    report = _step('report', 'document_analyze', documents=[REPORT])
    agent = _step('agent', 'agent_invoke', table, report)
    second = _step('second', 'agent_invoke', agent)
    action = _step('action', 'action_invoke', table)
    text = _step('text', 'compose', table, requirement=OVERVIEW)
    after_text = _step('after_text', 'agent_invoke', text)
    shapes = {
        'direct': ([table], table), 'one_agent': ([table, report, agent], agent),
        'two_agents': ([table, report, agent, second], second), 'action': ([table, action], action),
        'composed': ([table, text], text), 'agent_after_composed': ([table, text, after_text], after_text),
    }
    steps, read = shapes[name]
    return [*steps, _step('answer', 'compose', read, requirement=requirement)]


@pytest.mark.parametrize('name, reaches', [
    ('direct', True), ('one_agent', True), ('two_agents', True), ('action', True),
    ('composed', False), ('agent_after_composed', False),
])
def test_run_time_accepts_exactly_what_plan_time_accepts(world, runtime, name, reaches):  # noqa: F811
    steps = _shape(name)
    world.plan(steps)
    for step in steps[:-1]:
        world.retain(step)
    finding = _plan_rule(runtime.schema, steps)
    refused = world.check(steps[-1])
    assert (finding is None) is reaches, finding
    assert (refused is None) is reaches, refused and refused.code
    if not reaches:
        assert finding == 'tabular_requirement_sources_invalid'
        assert refused.code == 'result_tabular_sources_incomplete'
        assert refused.diagnostics['document_ids_not_reached'] == [TABLE]


@pytest.mark.parametrize('name', ['direct', 'one_agent', 'two_agents', 'action'])
def test_the_declaration_the_plan_rule_demands_is_one_the_run_accepts(world, runtime, name):  # noqa: F811
    # The plan without the declaration is refused for it: the rule that put it back in run 25.
    assert _plan_rule(runtime.schema, _shape(name, requirement=None)) == 'tabular_requirement_required'
    steps = _shape(name)
    world.plan(steps)
    for step in steps[:-1]:
        world.retain(step)
    assert world.check(steps[-1]) is None


def test_a_document_no_input_was_made_from_is_refused_at_both_times(world, runtime):  # noqa: F811
    steps = _shape('one_agent', {'mode': 'overview', 'document_ids': [TABLE, 'doc-9']})
    world.plan(steps)
    for step in steps[:-1]:
        world.retain(step)
    assert _plan_rule(runtime.schema, steps) == 'tabular_requirement_sources_invalid'
    refused = world.check(steps[-1])
    assert refused.code == 'result_tabular_sources_incomplete'
    assert refused.diagnostics == {
        'covered_document_ids': [REPORT, TABLE], 'document_ids_not_reached': ['doc-9'],
    }


@pytest.mark.parametrize('name, last, reaches', [
    ('one_agent', 'agent', True), ('agent_after_composed', 'after_text', True), ('composed', 'text', False),
])
def test_an_earlier_turns_result_is_read_the_same_way(world, runtime, name, last, reaches):  # noqa: F811
    # An earlier turn's result counts every document it was made from, a composed step of that turn
    # included; a composed answer bound directly is its text.
    services = importlib.import_module('functions_orchestration_services')
    digest = runtime.contracts.canonical_digest
    earlier_steps, earlier = _shape(name)[:-1], {}
    world.fixture.runs['run-0'] = {
        **deepcopy(world.fixture.runs['run-1']), 'id': 'run-0', 'plan': {'steps': deepcopy(earlier_steps)},
    }
    for step in earlier_steps:
        world.retain(step, run_id='run-0', earlier=earlier)
    step = next(item for item in earlier_steps if item['step_id'] == last)
    reference = earlier[last].output(OUTPUT_OF[step['capability_id']][0])
    world.context.result_aliases['kept'] = reference
    documents = services.result_documents_by_digest([{
        'plan': {'steps': earlier_steps}, 'created_at': '1',
        'task_results': {step_id: task.to_dict() for step_id, task in earlier.items()},
    }])[digest(reference.to_dict())]
    # The table's own reader is in this plan too, so the plan rule checks the requirement.
    answer = _step('answer', 'compose', 'kept', requirement=OVERVIEW)
    world.plan([answer])
    finding = _plan_rule(
        runtime.schema, [answer],
        {'kept': {'capability_id': step['capability_id'], 'output_name': reference.output_name, 'complete': True}},
        {'kept': documents},
    )
    refused = world.check(answer)
    if reaches:
        # An agent's kept result is no native reader, so an overview needs one; the reach is met.
        assert TABLE in documents and finding in (None, 'tabular_requirement_producer_invalid')
        assert refused is None
    else:
        assert finding == 'tabular_requirement_sources_invalid'
        assert refused.code == 'result_tabular_sources_incomplete'


def test_lineage_is_read_only_until_every_required_document_is_reached(world, monkeypatch):
    steps = _shape('direct')
    world.plan(steps)
    world.retain(steps[0])
    readers = world.runtime.result_runtime.resolve_step_inputs(steps[-1], world.context)
    opened = []
    monkeypatch.setattr(type(world.service), 'open_result', lambda *args, **kwargs: opened.append(args))
    world.runtime.result_runtime.validate_tabular_requirement_readers(steps[-1], readers, world.service)
    assert opened == []


# The observation -------------------------------------------------------------------------


PREPARATION_FUNCTIONS = (
    'resolve_step_inputs', 'validate_tabular_requirement_readers', '_reached_document_ids', '_calculation_incomplete',
)


def _raised(result_runtime):
    """Every contract error the preparation raises, as (code, names it states beside the code)."""
    found = []
    for name in PREPARATION_FUNCTIONS:
        for node in ast.walk(ast.parse(inspect.getsource(getattr(result_runtime, name)).lstrip())):
            if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'ResultContractError':
                found.append((node.args[0].value, {keyword.arg for keyword in node.keywords}))
    return found


def test_every_preparation_code_has_an_observation_with_its_facts(runtime):  # noqa: F811
    failures = sys.modules['functions_orchestration_failures']
    raised = _raised(runtime.result_runtime)
    assert len(raised) >= 10
    step = _step('answer', 'compose', _step('agent', 'agent_invoke'), requirement=OVERVIEW)
    for code, stated in raised:
        error = runtime.contracts.ResultContractError(code, rule='a_rule')
        observed = runtime.result_runtime.answer_preparation_refusal(step, {}, error)
        assert observed['code'] == failures.ANSWER_PREPARATION_REFUSED and observed['execution_code'] == code
        assert observed['inputs_read'] == [
            {'reads': 'plan_step', 'output_name': 'prepared', 'completeness': 'not_opened'},
        ]
        if code.startswith('result_tabular_'):
            # A refusal of the tabular check never names a code alone.
            assert code in failures.ANSWER_PREPARATION_FACTS, code
            assert stated & {'rule', 'diagnostics'}, code
            assert observed['required_document_ids'] == [TABLE]
            assert set(failures.ANSWER_PREPARATION_FACTS[code]) <= set(observed)
    assert set(failures.ANSWER_PREPARATION_FACTS) <= {code for code, _stated in raised}
    # The step record keeps it, so a revision can read it.
    assert failures.ANSWER_PREPARATION_REFUSED in runtime.executor._recorded_observation_codes()


def _refused_answer(world, **changes):
    steps = _shape('one_agent', {'mode': 'overview', 'document_ids': [TABLE, 'doc-9']})
    steps[-1].update(changes)
    world.plan(steps)
    for step in steps[:-1]:
        if step['step_id'] not in world.context.task_results:
            world.retain(step)
    return world.answer(steps[-1])


def test_a_refused_answer_step_says_what_it_was_refused_for(world, monkeypatch):
    logged = []
    monkeypatch.setattr(
        world.runtime.composition, 'log_event', lambda message, **kwargs: logged.append((message, kwargs.get('extra'))),
    )
    result = _refused_answer(world)
    assert result['status'] == 'failed' and world.case.model.calls == []
    failure, observation = result['failure'], result['observation']
    assert failure['code'] == 'result_invalid' and failure['repeats_on_retry'] is True
    assert failure['execution_code'] == 'result_tabular_sources_incomplete'
    assert observation == {
        'code': 'answer_preparation_refused', 'execution_code': 'result_tabular_sources_incomplete',
        'required_document_ids': [TABLE, 'doc-9'], 'covered_document_ids': [REPORT, TABLE],
        'document_ids_not_reached': ['doc-9'],
        'inputs_read': [{
            'reads': 'plan_step', 'capability_id': 'agent_invoke', 'output_name': 'prepared', 'completeness': 'complete',
        }],
        'input_names': ['input_0'],
    }
    [extra] = [extra for message, extra in logged if 'could not complete' in message]
    assert (extra['required_document_count'], extra['covered_document_count']) == (2, 2)
    assert 'doc-9' not in json.dumps(extra, default=str)
    # Another name for the input and another instruction: the same subject.
    agent = _bound('agent', 'prepared')
    renamed = _refused_answer(world, inputs={'another_name': agent})
    assert renamed['observation']['input_names'] == ['another_name']
    assert renamed['failure']['subject_sha256'] == failure['subject_sha256']
    # Another input: another subject.
    wider = _refused_answer(world, inputs={'a': agent, 'b': _bound('table', 'analysis')})
    assert wider['failure']['subject_sha256'] != failure['subject_sha256']


def test_a_real_agent_result_holds_its_inputs_as_upstream_and_no_document_of_its_own(modules):  # noqa: F811
    # What the cases above keep for an agent step is what the retention code writes.
    from test_orchestration_external_sources import ExternalSourceWorld
    from test_support.orchestration_results import source

    result_runtime = importlib.import_module('functions_orchestration_result_runtime')
    with ExternalSourceWorld('agent_invoke') as external:
        provider = external.provider()
        service = external.service(provider)
        table = replace(external.fixture.producer, step_id='table', capability_id='tabular_analyze')
        external.fixture.add_producer(table)
        external.fixture.sources[TABLE] = source(TABLE)
        results = importlib.import_module('functions_orchestration_results')
        from test_support.orchestration_results import complete
        kept = service.persist_task_result(
            producer=table, role='reason', status='complete', sources=[source(TABLE)], origin='grounded',
            outputs=[results.NamedOutput('analysis', 'structured-v1', {'version': 1}, complete(1))],
            guard_token='server-attempt-token',
        )
        context = SimpleNamespace(
            result_service=service, integration_input_readers={'table': service.open_result(kept.output('analysis'))},
            result_producer=lambda step: external.fixture.producer,
            result_guard_token_for_step=lambda step_id: 'server-attempt-token',
            result_input_fingerprint_for_step=lambda step_id: None,
            external_source_admission=lambda **kwargs: provider.admit_gather_result(
                **kwargs, selector=external.agent_selector,
            ),
        )
        task = result_runtime.retain_gather_result(
            external.run['plan']['steps'][0], context,
            {'status': 'completed', 'notes': ['The review.'], 'citations': [], 'evidence': []}, source_manifest=[],
        )
        reader = service.open_result(task.output('prepared'))
        assert reader.lineage_sources() == []
        assert reader.upstream_references() == (kept.output('analysis'),)
        answer = _step('answer', 'compose', _step('gather', 'agent_invoke'), requirement=OVERVIEW)
        result_runtime.validate_tabular_requirement_readers(
            answer, {'input_0': reader}, service, plan_producers=frozenset({task.producer, table}),
        )


# The repeat rule and the saved attempts ----------------------------------------------------


def _saved_world(runtime, attempt):  # noqa: F811
    world = _World(runtime)
    steps = deepcopy(attempt['plan']['steps'])
    world.plan(steps)
    for step in steps[:-1]:
        world.retain(step)
    return world, steps[-1]


def _without_the_walk(monkeypatch, runtime):  # noqa: F811
    """The run-time reading before 1.0.242: a direct input's own sources only."""
    monkeypatch.setattr(runtime.result_runtime, 'reach_follows', lambda capability_id: False)


def _as_this_build_records_it(monkeypatch, runtime, attempt):  # noqa: F811
    """The saved attempt with its refused answer step's row as this build records it."""
    _without_the_walk(monkeypatch, runtime)
    world, answer = _saved_world(runtime, attempt)
    result = world.answer(answer)
    attempt = deepcopy(attempt)
    row = attempt['steps'][-1]
    assert row['failure']['code'] == result['failure']['code'] == 'result_invalid'
    row['failure'], row['observation'] = result['failure'], result['observation']
    return attempt


def _revision(attempts, number):
    successor = importlib.import_module('functions_orchestration_plan_successor')
    current = attempts[number - 1]
    return successor.PlanRevision(
        {'plan': current['plan'], 'attempt_index': current['attempt_index']}, current['steps'],
        {row['step_id'] for row in current['steps'] if row['status'] == 'completed'},
        earlier=[(attempt['plan'], attempt['steps']) for attempt in attempts[:number - 1]],
    )


def test_oagt04_saved_plan_passes_and_was_refused_without_the_walk(runtime, monkeypatch):  # noqa: F811
    world, answer = _saved_world(runtime, SAVED[0])
    assert _plan_rule(runtime.schema, SAVED[0]['plan']['steps']) is None
    assert world.check(answer) is None
    result = world.answer(answer)
    assert result['status'] == 'completed' and len(world.case.model.calls) == 1, result['failure']
    _without_the_walk(monkeypatch, runtime)
    refused = world.check(answer)
    assert refused.code == 'result_tabular_sources_incomplete'


def test_oagt04_planner_is_told_the_code_and_the_ids(runtime, monkeypatch):  # noqa: F811
    attempt = _as_this_build_records_it(monkeypatch, runtime, SAVED[0])
    [failed] = _revision([attempt], 1).context()['failed_steps']
    assert failed['failure']['execution_code'] == 'result_tabular_sources_incomplete'
    assert failed['observation']['required_document_ids'] == [TABLE]
    assert failed['observation']['covered_document_ids'] == []
    assert [read['capability_id'] for read in failed['observation']['inputs_read']] == ['agent_invoke'] * 2


@pytest.mark.parametrize('number', [2, 3, 4])
def test_oagt04_each_saved_revision_is_refused_as_the_same_condition(runtime, monkeypatch, number):  # noqa: F811
    schema = runtime.schema
    attempts = [_as_this_build_records_it(monkeypatch, runtime, attempt) for attempt in SAVED[:number - 1]]
    revision = _revision(attempts, number - 1)
    with pytest.raises(schema.PlanValidationError) as refused:
        revision.check(deepcopy(SAVED[number - 1]['plan']))
    assert refused.value.rule == 'failed_request_repeated', refused.value.feedback
    [again] = refused.value.feedback['steps_that_repeat_a_failed_request']
    assert again['step_id'] == SAVED[number - 1]['plan']['steps'][-1]['step_id']
    assert again['same_condition_as'] == [attempt['plan']['steps'][-1]['step_id'] for attempt in attempts]
    assert again['times'] == number - 1
    assert again['execution_code'] == 'result_tabular_sources_incomplete'
    assert again['observation']['document_ids_not_reached'] == [TABLE]


def test_oagt04_the_saved_rows_alone_name_no_condition():
    # As saved by build 1.0.235: no observation, and no request equal to another.
    revision = _revision(deepcopy(SAVED), 3)
    assert revision.repeated_requests(deepcopy(SAVED[3]['plan'])) == []


def test_a_revision_that_changes_what_its_inputs_read_is_not_a_repeat(runtime, monkeypatch):  # noqa: F811
    attempt = _as_this_build_records_it(monkeypatch, runtime, SAVED[0])
    revision = _revision([attempt], 1)
    changed = deepcopy(SAVED[1]['plan'])
    changed['steps'][-1]['inputs']['table'] = _bound('step2', 'analysis')
    assert revision.repeated_requests(changed) == []
    other = deepcopy(SAVED[1]['plan'])
    other['steps'][-1]['arguments']['tabular_requirement']['document_ids'] = [REPORT]
    assert revision.repeated_requests(other) == []


def test_a_refusal_that_does_not_say_it_repeats_is_counted_twice(runtime, monkeypatch):  # noqa: F811
    first, second = (
        _as_this_build_records_it(monkeypatch, runtime, attempt) for attempt in SAVED[:2]
    )
    for attempt in (first, second):
        attempt['steps'][-1]['failure'].pop('repeats_on_retry')
    assert _revision([first], 1).repeated_requests(deepcopy(SAVED[1]['plan'])) == []
    [again] = _revision([first, second], 2).repeated_requests(deepcopy(SAVED[2]['plan']))
    assert again['times'] == 2


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
