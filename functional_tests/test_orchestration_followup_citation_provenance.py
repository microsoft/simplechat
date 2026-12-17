# test_orchestration_followup_citation_provenance.py
"""Selected sourced answers retain provenance through formatting-only follow-ups.

Version: 1.0.262
Implemented in: 0.261.370

Real planning routes, retained results, composition and publication run with
offline provider/storage boundaries. No source search is repeated for formatting.
"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib
import json

from azure.core.exceptions import ServiceResponseError
import pytest

from test_orchestration_conversation_context_routes import (
    _compose_only_plan, _planned, _resolution, _run, frames, no_candidate_document_probe,
)
from test_orchestration_harness_routes import modules, real_http_harness
from test_orchestration_reason_render_pipeline import narrative_io
from test_support.orchestration_harness_execution import compose_step, decoded_frames, input_binding


__all__ = ['modules', 'real_http_harness', 'no_candidate_document_probe', 'narrative_io']

REQUEST = 'Reformat that comparison into a concise briefing table. Use our existing notes.'
ANSWER = (
    'The original limit is USD 125,000. (Source: Policy.md, Page: 2) [#document-1_2]\n\n'
    'The revised limit is USD 150,000. (Source: Update.md, Page: 3) [#target-1_3]'
)
TABLE = (
    '| Old | New |\n| --- | --- |\n'
    '| USD 125,000 (Source: Policy.md, Page: 2) [#document-1_2] '
    '| USD 150,000 (Source: Update.md, Page: 3) [#target-1_3] |'
)
HITS = [
    {
        'document_id': 'document-1', 'id': 'document-1_2', 'page_number': 2, 'chunk_sequence': 2,
        'file_name': 'Policy.md', 'chunk_text': 'The original limit is USD 125,000.',
    },
    {
        'document_id': 'target-1', 'id': 'target-1_3', 'page_number': 3, 'chunk_sequence': 3,
        'file_name': 'Update.md', 'chunk_text': 'The revised limit is USD 150,000.',
    },
]


@pytest.fixture
def harness(real_http_harness):
    return real_http_harness.harness


@pytest.fixture
def sourced_conversation(real_http_harness, harness, narrative_io, monkeypatch, request):
    searches = []

    def search(*args, **kwargs):
        searches.append((args, kwargs))
        return deepcopy(HITS)

    monkeypatch.setattr(importlib.import_module('functions_search'), 'hybrid_search', search)
    record = harness.create([
        {
            'step_id': 'search', 'capability_id': 'document_search',
            'arguments': {'query': 'Compare the limits.', 'doc_scope': 'personal',
                          'document_ids': ['document-1', 'target-1']},
        },
        compose_step(inputs={'passages': {'binding': input_binding('search', getattr(request, 'param', 'evidence')),
                                         'allow_partial': False}}),
    ], replies=[ANSWER], final_response=input_binding('prepare'))
    execution = harness.prepare()
    try:
        frames = execution.execute()
    finally:
        execution.close()
    done = decoded_frames(frames)[-1]
    assert done['status'] == 'completed', done
    saved = harness.runs.read_item(record['id'], 'conversation-1')
    message = harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')
    assert len(message['hybrid_citations']) == 2
    return {
        'runtime': real_http_harness, 'record': saved, 'message': message,
        'searches': searches, 'reads': narrative_io['reads'],
    }


# The resolver states which earlier outputs a follow-up is about (from 1.0.262). The sourced
# answer is the first listed turn's answer.
FIRST_ANSWER = [{'output': 'o1_1', 'relation': 'change'}]


def followup_plan(case, *, selected=None, reply=TABLE, turn_id='followup-turn', acts_on=FIRST_ANSWER):
    harness = case['runtime'].harness
    selected = [case['message']['id']] if selected is None else selected
    harness.replies = [
        _resolution(
            resolved_message=REQUEST, message_ids=selected, requires_retrieval=False, acts_on=acts_on,
        ),
        _compose_only_plan('Reformat the selected comparison, preserving its references.'),
        reply,
    ]
    return _planned(case['runtime'], REQUEST, turn_id=turn_id)


@pytest.mark.parametrize('selection', ['assistant', 'both'])
@pytest.mark.parametrize('sourced_conversation', ['evidence', 'prepared'], indirect=True)
def test_formatting_binds_selected_final_result_and_publishes_citations(sourced_conversation, selection):
    case = sourced_conversation
    harness = case['runtime'].harness
    selected = [case['message']['id']]
    if selection == 'both':
        selected.insert(0, case['record']['user_message_id'])
    before_reads = len(case['reads'])
    plan = followup_plan(case, selected=selected)
    step = next(step for step in plan['steps'] if step['capability_id'] == 'compose')
    assert step['arguments']['knowledge_basis'] == 'sources'
    assert len(step['inputs']) == 1
    binding = next(iter(step['inputs'].values()))['binding']
    stored = harness.runs.read_item(plan['run_id'], 'conversation-1')
    assert stored['result_aliases'][binding['existing_result']] == case['record']['final_response']
    events = _run(case['runtime'], plan)
    assert not any(event.get('error') for event in events), events
    payload = json.loads(harness.model_calls[-1]['messages'][-1]['content'])
    source = next(iter(payload['inputs'].values()))
    assert source['value'] == ANSWER
    assert {item['citation_id'] for item in source['document_citations']} == {hit['id'] for hit in HITS}
    assert any('copy its citation value verbatim' in m['content'] for m in harness.model_calls[-1]['messages'])
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    message = harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')
    assert saved['status'] == 'completed'
    assert message['content'] == TABLE
    assert {item['citation_id'] for item in message['hybrid_citations']} == {hit['id'] for hit in HITS}
    done = next(event for event in reversed(events) if event.get('hybrid_citations'))
    assert done['hybrid_citations'] == message['hybrid_citations']
    assert len(case['searches']) == 1
    assert not any(kind == 'chunks' for kind, _ in case['reads'][before_reads:])


def test_a_resolver_that_never_states_what_the_request_acts_on_still_gets_a_plan(sourced_conversation):
    """It is asked once more; the turn then goes on from its complete reply (from 1.0.262)."""
    case = sourced_conversation
    harness = case['runtime'].harness
    unstated = _resolution(
        resolved_message=REQUEST, message_ids=[case['message']['id']], requires_retrieval=False,
    )
    harness.replies = [
        unstated, unstated, _compose_only_plan('Reformat the selected comparison, preserving its references.'),
    ]
    before = len(harness.model_calls)
    plan = _planned(case['runtime'], REQUEST, turn_id='followup-turn')
    assert len(harness.model_calls) - before == 3
    step = next(step for step in plan['steps'] if step['capability_id'] == 'compose')
    stored = harness.runs.read_item(plan['run_id'], 'conversation-1')
    assert 'acts_on' not in stored['request_resolution']
    binding = next(iter(step['inputs'].values()))['binding']
    assert stored['result_aliases'][binding['existing_result']] == case['record']['final_response']


def _later_turns(harness, count):
    """Plain turns after the sourced one: a question and an answer each, and no run."""
    now = datetime.now(timezone.utc)
    for number in range(count):
        for second, role in enumerate(('user', 'assistant')):
            harness.messages.create_item({
                'id': f'later-{role}-{number}', 'conversation_id': 'conversation-1', 'role': role,
                'content': f'Later {role} text {number}.',
                'timestamp': (now + timedelta(microseconds=2 * number + second)).isoformat(),
            })


@pytest.mark.parametrize('later_turns, listed', [(4, True), (5, False)])
def test_an_answer_is_listed_for_the_resolver_only_while_its_turn_is_in_the_history(
    sourced_conversation, later_turns, listed,
):
    """The resolver names only what the history shows, so no older answer is ever acted on.

    The history never starts in the middle of a turn, and the turns listed are the history's.
    """
    case = sourced_conversation
    harness = case['runtime'].harness
    harness.settings['conversation_history_limit'] = 10
    _later_turns(harness, later_turns)
    stated = _resolution(
        resolved_message=REQUEST, message_ids=[f'later-assistant-{later_turns - 1}'],
        requires_retrieval=False, acts_on=FIRST_ANSWER,
    )
    plan = _compose_only_plan('Reformat the comparison.')
    harness.replies = [stated, plan, plan]
    before = len(harness.model_calls)
    planned = _planned(case['runtime'], REQUEST, turn_id='followup-turn')
    shown = json.loads(harness.model_calls[before]['messages'][1]['content'])
    assert case['message']['id'] in {item['id'] for item in shown['conversation']} or not listed
    outputs = [output['id'] for entry in shown['previous_source_requests'] for output in entry.get('outputs', [])]
    assert outputs == (['o1_1'] if listed else [])
    resolution = harness.runs.read_item(planned['run_id'], 'conversation-1')['request_resolution']
    assert [entry['kind'] for entry in resolution.get('acts_on', [])] == (['answer'] if listed else [])
    assert 'acts_on_not_offered' not in resolution


def _edited(message):
    return {**message, 'content': 'Edited source-free summary.'}


def _partly_masked(message):
    masked = [{'id': 'mask-1', 'start': 0, 'end': 12, 'text': message['content'][:12]}]
    return {**message, 'metadata': {**message['metadata'], 'masked_ranges': masked}}


def _masked(message):
    return {**message, 'metadata': {**message['metadata'], 'masked': True}}


def _blocked(message):
    return {**message, 'metadata': {**message['metadata'], 'content_moderation': {'removed': True}}}


@pytest.mark.parametrize('later_turns', [0, 12])
@pytest.mark.parametrize('change, kept', [
    (None, True), (_edited, False), (_partly_masked, False), (_masked, False), (_blocked, False), ('deleted', False),
])
def test_an_answer_is_checked_from_its_own_message_wherever_it_is(
    sourced_conversation, modules, later_turns, change, kept,
):
    """The same check for an answer in the history and for one far above it."""
    case = sourced_conversation
    harness = case['runtime'].harness
    _later_turns(harness, later_turns)
    message_id = case['message']['id']
    if change == 'deleted':
        harness.messages.delete_item(message_id, 'conversation-1')
    elif change is not None:
        harness.messages.upsert_item(change(deepcopy(case['message'])))
    acts_on = importlib.import_module('functions_orchestration_acts_on')
    runs = [case['record']]
    entries = acts_on.normalize_acts_on(
        FIRST_ANSWER, acts_on.resolver_outputs(runs, [{'run_id': case['record']['id']}]), 'follow_up',
    )
    answers = modules.route._answers_as_they_stand([message_id], 'conversation-1', 'owner')
    left, changed = acts_on.acts_on_as_shown(entries, runs, answers)
    assert [entry['kind'] for entry in left] == (['answer'] if kept else [])
    assert changed == (0 if kept else 1)


@pytest.mark.parametrize('names_a_message', [True, False])
def test_an_answer_that_cannot_be_read_costs_the_turn_nothing(
    sourced_conversation, modules, monkeypatch, names_a_message,
):
    """The check fails on its read; the turn is planned, and no plan is told to read that answer.

    A follow-up names no message only when it answers a form; the outputs it acts on are checked
    all the same.
    """
    case = sourced_conversation
    harness = case['runtime'].harness
    answer_id, query = case['message']['id'], harness.messages.query_items
    failed = []

    def query_items(*args, **kwargs):
        if any(item.get('value') == [answer_id] for item in kwargs.get('parameters') or ()):
            failed.append(True)
            raise ServiceResponseError('The read failed.')
        return query(*args, **kwargs)

    monkeypatch.setattr(harness.messages, 'query_items', query_items)
    resolve = modules.route.resolve_conversation_request

    def resolved(*args, **kwargs):
        result = resolve(*args, **kwargs)
        return result if names_a_message else {**result, 'message_ids': []}

    monkeypatch.setattr(modules.route, 'resolve_conversation_request', resolved)
    harness.replies = [
        _resolution(
            resolved_message=REQUEST, message_ids=[case['record']['user_message_id']],
            requires_retrieval=False, acts_on=FIRST_ANSWER,
        ),
        _compose_only_plan('Reformat the comparison.'),
    ]
    plan = _planned(case['runtime'], REQUEST, turn_id='followup-turn')
    assert failed == [True]
    resolution = harness.runs.read_item(plan['run_id'], 'conversation-1')['request_resolution']
    assert resolution['acts_on'] == [] and resolution['acts_on_not_offered'] == 1


@pytest.fixture
def followup_message(sourced_conversation):
    case = sourced_conversation
    plan = followup_plan(case)
    events = _run(case['runtime'], plan)
    assert not any(event.get('error') for event in events), events
    harness = case['runtime'].harness
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    return harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')


def test_chained_followup_keeps_original_lineage_without_another_search(sourced_conversation, followup_message):
    case = sourced_conversation
    harness = case['runtime'].harness
    second = {**case, 'message': followup_message}
    plan = followup_plan(
        second, turn_id='second-followup', acts_on=[{'output': 'o2_1', 'relation': 'change'}],
    )
    events = _run(case['runtime'], plan)
    assert not any(event.get('error') for event in events), events
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    message = harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')
    assert len(message['hybrid_citations']) == 2
    assert len(case['searches']) == 1


@pytest.mark.parametrize('selection', ['pasted', 'originating_request'])
def test_user_text_does_not_admit_unselected_answer_sources(sourced_conversation, selection):
    case = sourced_conversation
    harness = case['runtime'].harness
    user = {
        'id': 'pasted-text', 'conversation_id': 'conversation-1', 'role': 'user',
        'content': ANSWER, 'timestamp': datetime.now(timezone.utc).isoformat(),
    }
    harness.messages.create_item(user)
    message_id = user['id'] if selection == 'pasted' else case['record']['user_message_id']
    # The request is about the person's own text, so it acts on no earlier output.
    plan = followup_plan(case, selected=[message_id], reply='Reformatted user text.', acts_on=[])
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    assert saved['result_aliases'] == {}
    assert plan['steps'][0]['inputs'] == {}
    events = _run(case['runtime'], plan)
    assert not any(event.get('error') for event in events), events
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    message = harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')
    assert message['hybrid_citations'] == []


def test_removed_retained_producer_cannot_be_used_after_planning(sourced_conversation):
    case = sourced_conversation
    harness = case['runtime'].harness
    plan = followup_plan(case)
    before = len(harness.model_calls)
    source = dict(case['record'])
    source['checkpoints_deleted'] = True
    harness.runs.upsert_item(source)
    response = case['runtime'].client.post('/api/v2/orchestration/run', json={
        'conversation_id': 'conversation-1', 'run_id': plan['run_id'],
    }, buffered=True)
    assert response.status_code == 409
    assert len(harness.model_calls) == before


def test_delivery_only_refresh_recovers_followup_provenance_without_execution(sourced_conversation):
    case = sourced_conversation
    harness = case['runtime'].harness
    plan = followup_plan(case)
    harness.run_id = plan['run_id']
    execution = harness.prepare()
    try:
        result = harness.run_engine(execution)
        assert result['status'] == 'completed', result
        record = execution.lease.read()
        services = harness.services()
        before = len(harness.model_calls)
        with harness.publication_only(services):
            frames = harness.execution.refresh_harness_delivery(
                record, services=services, settings=harness.settings, lease=execution.lease,
            )
        done = decoded_frames(frames)[-1]
        assert done['status'] == 'completed', done
        assert done['full_content'] == TABLE
        assert {item['citation_id'] for item in done['hybrid_citations']} == {hit['id'] for hit in HITS}
        assert len(harness.model_calls) == before
        assert len(case['searches']) == 1
    finally:
        execution.close()


def test_plan_editor_replanning_preserves_selected_answer_association(sourced_conversation):
    case = sourced_conversation
    runtime = case['runtime']
    harness = runtime.harness
    plan = followup_plan(case)
    response = runtime.client.post(f"/api/v2/orchestration/runs/{plan['run_id']}/edit", json={
        'conversation_id': 'conversation-1', 'plan_id': plan['plan_id'],
    })
    assert response.status_code == 200, response.get_data(as_text=True)
    editor = response.get_json()['editor']
    revised = json.loads(_compose_only_plan('Reformat the selected answer into a shorter table.'))
    revised['revised_request'] = REQUEST
    harness.replies = [json.dumps(revised)]
    response = runtime.client.post(f"/api/v2/orchestration/runs/{plan['run_id']}/revisions", json={
        'conversation_id': 'conversation-1', 'expected_version': editor['version'],
        'submission_id': 'followup-edit-1', 'action': 'ask', 'edits': editor['edits'],
        'instruction': 'Make the table shorter without new retrieval.',
    }, buffered=True)
    events = frames(response)
    assert response.status_code == 200, events
    assert not any(event.get('error') for event in events), events
    revised_editor = next(event['editor'] for event in events if event.get('editor'))
    step = next(step for step in revised_editor['plan']['steps'] if step['capability_id'] == 'compose')
    assert len(step['inputs']) == 1
    assert step['arguments']['knowledge_basis'] == 'sources'
    assert len(case['searches']) == 1


def test_changed_historical_answer_cannot_reintroduce_its_original_text(sourced_conversation):
    case = sourced_conversation
    harness = case['runtime'].harness
    changed = dict(case['message'])
    changed['content'] = 'Edited source-free summary.'
    harness.messages.upsert_item(changed)
    plan = followup_plan(case, reply='Reformatted edited summary.')
    step = next(step for step in plan['steps'] if step['capability_id'] == 'compose')
    assert step['inputs'] == {}
    # The planner is not told to read the saved original in the edited answer's place.
    stored = harness.runs.read_item(plan['run_id'], 'conversation-1')
    assert stored['request_resolution']['acts_on'] == []
    assert stored['request_resolution']['acts_on_not_offered'] == 1
    events = _run(case['runtime'], plan)
    assert not any(event.get('error') for event in events), events
    prompt = json.dumps(harness.model_calls[-1]['messages'])
    assert 'Edited source-free summary.' in prompt
    assert 'The original limit is USD 125,000.' not in prompt
    saved = harness.runs.read_item(plan['run_id'], 'conversation-1')
    message = harness.messages.read_item(saved['assistant_message_id'], 'conversation-1')
    assert message['hybrid_citations'] == []


def test_edit_after_planning_prevents_execution_of_retained_source(sourced_conversation):
    case = sourced_conversation
    harness = case['runtime'].harness
    plan = followup_plan(case)
    before = len(harness.model_calls)
    changed = dict(case['message'])
    changed['metadata'] = {**changed['metadata'], 'masked': True}
    harness.messages.upsert_item(changed)
    response = case['runtime'].client.post('/api/v2/orchestration/run', json={
        'conversation_id': 'conversation-1', 'run_id': plan['run_id'],
    }, buffered=True)
    assert response.status_code == 409
    assert len(harness.model_calls) == before


def test_the_persons_earlier_messages_are_read_as_they_stand_and_only_theirs(
    sourced_conversation, modules, monkeypatch,
):
    """What the planner's rule on addresses compares with (from 1.0.268).

    The planner is also given the assistant's messages, and ones the application saved as the user's.
    """
    case = sourced_conversation
    harness = case['runtime'].harness
    _later_turns(harness, 1)
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    for number, metadata in enumerate(({'workflow': {'run_id': 'w1'}, 'source': 'workflow'}, {'masked': True})):
        harness.messages.create_item({
            'id': f'other-{number}', 'conversation_id': 'conversation-1', 'role': 'user',
            'content': 'Email bob@example.test.', 'metadata': metadata, 'timestamp': now.isoformat(),
        })
    seen, real = [], modules.route.plan_request

    def planner(message, context, *args, **kwargs):
        seen.append((context['person_words'], context['original_message']))
        return real(message, context, *args, **kwargs)

    monkeypatch.setattr(modules.route, 'plan_request', planner)
    followup_plan(case)
    (words, original), = seen
    texts = words['read_messages'](['later-user-0', 'later-assistant-0', 'other-0', 'other-1', case['message']['id']])
    assert texts == ['Later user text 0.']
    assert original == REQUEST and 'request' not in words
