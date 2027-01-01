#!/usr/bin/env python3
# test_workflow_document_tagging.py
"""
Functional test for the workflow task that tags documents.
Version: 1.0.497
Implemented in: 1.0.497

This test ensures that a tagging task adds only tags its author chose, that an answer the code can't use goes
back to the model once and then counts as failed, that documents are worked through oldest first in batches
without asking about a finished one again, that a run stops when it may no longer tag, and that saving
refuses a task that could not run.
"""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'application' / 'single_app'))
sys.path.insert(0, str(ROOT / 'functional_tests'))

from test_support.offline_cosmos import install_offline_cosmos  # noqa: E402

install_offline_cosmos()

import functions_document_actions as actions  # noqa: E402
import functions_workflow_document_selection as selection  # noqa: E402
import functions_workflow_tag_creation as creation  # noqa: E402
import functions_workflow_tagging as tagging  # noqa: E402
import functions_workflow_tagging_access as access  # noqa: E402
import functions_workflow_tagging_policy as policy  # noqa: E402
from functions_document_tag_sources import file_sync_tags, remove_tags, workflow_tags  # noqa: E402
from functions_workflow_definitions import WorkflowDefinitionError  # noqa: E402
from functions_workflow_flow import compile_workflow_flow  # noqa: E402
from test_workflow_document_selection import catalog  # noqa: E402,F401 - a fixture
from test_workflow_selection_since_last_run import HOUR, NOW, looped, runs  # noqa: E402,F401 - runs is a fixture

SETUP = {'rules': 'Tag it forensics when it reports on evidence.', 'tags': ['forensics', 'statement'], 'max_tags_per_document': 2}
ON = {'enable_workflow_tagging': True}


def tag_action(scope=None, *, window=None, tagging_block=None, filters=None, **selection_fields):
    return {'type': 'tag', 'target_mode': 'recent', 'document_selection': {
        'scopes': [scope or {'scope_type': 'personal'}], 'filters': filters or {'operator': 'and', 'conditions': []},
        'window': window or {'kind': 'since_last_run', 'first_run': 'all'}, 'on_empty': 'report', **selection_fields,
    }, 'tagging': tagging_block or SETUP}


def normalized(action, settings=ON):
    return actions.normalize_document_action_config(
        action, allowed_action_types=actions.get_enabled_document_action_types(settings=settings, include_merge=True, include_tag=True))


def answer(*refs, why='It reports on evidence.'):
    return json.dumps({'tags': list(refs), 'why': why})


class Engine:
    """The run engine over documents in memory. ``reply`` decides what the model answers for a document."""

    def __init__(self, count=0):
        self.documents = {f'd{index:04d}': {'tags': [], 'time': index} for index in range(count)}
        self.mark, self.units, self.outcomes, self.asked, self.marks = None, {}, {}, [], []
        self.reply = lambda name: answer('t1')
        self.refusal, self.tags, self.raises = (lambda: None), ['forensics', 'statement'], {}
        self.crash_after = None
        self.setup, self.made, self.new_refused, self.run_number = SETUP, {}, None, 0

    def services(self):
        def unit(key, operation, _inputs):
            if key not in self.units:
                self.units[key] = json.loads(json.dumps(operation()))
            return self.units[key]

        def select(limit):
            place = (self.mark['timestamp'], self.mark['document_id']) if self.mark else (-1, '')
            ready = [name for name, row in sorted(self.documents.items()) if (row['time'], name) > place]
            chosen = ready[:limit]
            last = chosen[-1] if len(ready) > limit else None
            return {
                'documents': [{'id': name, 'time': self.documents[name]['time'], 'file_name': f'{name}.pdf'} for name in chosen],
                'window': {'remaining': len(ready) - len(chosen), 'remaining_exact': True, 'passed_over': 0},
                'mark': {'key': 'task', 'selection_digest': 'pass-1',
                         'timestamp': self.documents[last]['time'] if last else 10_000, 'document_id': last or ''},
            }

        def read(name):
            if name in self.raises:
                raise self.raises[name]
            self.current = name
            return {'file_name': f'{name}.pdf', 'start_of_text': f'text of {name}'}

        def complete(messages, schema):
            if self.crash_after is not None and len(self.asked) >= self.crash_after:
                raise KeyboardInterrupt
            self.asked.append(self.current)
            self.messages, self.schema = messages, schema
            given = self.reply(self.current)
            if isinstance(given, Exception):
                raise given
            return given, {'total_tokens': 10, 'prompt_tokens': 8, 'completion_tokens': 2}

        def add_tags(name, tags, why):
            added = [tag for tag in tags if tag not in self.documents[name]['tags']]
            self.documents[name]['tags'].extend(added)
            return added

        def save_mark(mark):
            self.mark = json.loads(json.dumps(mark))
            self.marks.append(self.mark)

        def new_tags():
            return {'refused': self.new_refused, 'known': [*self.tags, *self.made],
                    'made': [{'name': name, 'in_this_run': made == self.run_number} for name, made in self.made.items()]}

        def create_tag(name):
            if name in self.tags or name in self.made:
                return False
            self.made[name] = self.run_number
            return True

        return tagging.TaggingServices(
            new_tags=new_tags, create_tag=create_tag, tag_name=creation.new_tag_name,
            unit=unit, check=lambda: None, refusal=lambda: self.refusal(), select=select, read=read, complete=complete,
            existing_tags=lambda names: [name for name in names if name in self.tags],
            stored_mark=lambda: self.mark, save_mark=save_mark, add_tags=add_tags,
            saved_outcome=lambda name: self.outcomes.get(name),
            save_outcome=lambda outcome: self.outcomes.__setitem__(outcome['document_id'], outcome),
        )

    def run(self, limit=200, *, new=True, **options):
        if new:
            self.units, self.outcomes = {}, {}
            self.run_number += 1
        return tagging.run_tagging_task(self.services(), policy.normalize_tagging(self.setup), limit=limit, **options)


# -- the contract ---------------------------------------------------------------

def test_the_setup_is_closed_and_says_what_is_wrong():
    assert policy.normalize_tagging({**SETUP, 'tags': [' Forensics ', 'forensics']}) == {
        'version': 1, 'rules': SETUP['rules'], 'tags': ['forensics'], 'max_tags_per_document': 2,
        'new_tags_per_run': 0, 'check_again': 0}
    for change, code in [
        ({'rules': ' '}, 'tagging_rules_missing'), ({'rules': 'x' * 4001}, 'tagging_rules_too_long'),
        ({'tags': []}, 'tagging_tags_missing'), ({'tags': ['a', 5]}, 'tagging_tags_missing'),
        ({'tags': [f't{index}' for index in range(51)]}, 'tagging_too_many_tags'),
        ({'max_tags_per_document': 0}, 'tagging_limit_invalid'), ({'max_tags_per_document': True}, 'tagging_limit_invalid'),
        ({'remove': True}, 'tagging_invalid'), ({'check_again': -1}, 'tagging_invalid'), ({'version': 2}, 'tagging_invalid'),
    ]:
        with pytest.raises(policy.TaggingContractError) as refused:
            policy.normalize_tagging({**SETUP, **change})
        assert refused.value.code == code, change


def test_a_task_reads_by_added_date_and_only_while_the_setting_is_on():
    saved = normalized(tag_action())
    assert saved['document_selection']['time_basis'] == 'added' and saved['tagging']['tags'] == SETUP['tags']
    assert normalized(saved) == saved
    with pytest.raises(policy.TaggingContractError) as refused:
        normalized(tag_action(time_basis='added_or_updated'))
    assert refused.value.code == 'tagging_time_basis_not_allowed'
    with pytest.raises(ValueError, match='administrator'):
        normalized(tag_action(), settings={})
    with pytest.raises(policy.TaggingContractError):
        normalized({'type': 'tag', 'target_mode': 'selected', 'document_ids': ['one'], 'tagging': SETUP})


def test_a_runtime_choice_and_other_callers_never_offer_tagging():
    assert 'tag' not in actions.get_enabled_document_action_types(settings=ON, include_merge=True)
    assert 'tag' not in actions.get_enabled_document_action_types(settings=ON)
    assert actions.get_workflow_document_selection_limit('tag', {'workflow_tagging_max_documents_per_run': 40}) == 40


@pytest.mark.parametrize('stored,used', [(None, 200), (0, 1), (5000, 2000), ('9', 200), (75, 75)])
def test_the_limit_for_each_run_stays_in_bounds(stored, used):
    assert policy.documents_per_run({} if stored is None else {policy.MAX_DOCUMENTS_SETTING: stored}) == used


def test_a_tagging_task_cannot_be_inside_a_loop():
    with pytest.raises(WorkflowDefinitionError, match='inside a loop'):
        compile_workflow_flow(looped(tag_action(window={'kind': 'none'})))


# -- what the model may answer --------------------------------------------------

HANDLES = {'t1': 'forensics', 't2': 'statement', 't3': 'finance'}


@pytest.mark.parametrize('reply,codes', [
    ('not json', ['answer_not_valid']), ('[]', ['answer_not_valid']), (json.dumps({'tags': 't1', 'why': 'x'}), ['answer_not_valid']),
    (json.dumps({'tags': [], 'why': 'x', 'new_tags': ['z']}), ['answer_not_valid']),
    (answer('forensics'), ['unknown_tag']), (answer('t1', 't2', 't3'), ['too_many_tags']),
    (json.dumps({'tags': ['t1']}), ['reason_missing']), (answer('t9', 't1', 't2', 't3', why=''), ['unknown_tag', 'too_many_tags', 'reason_missing']),
])
def test_an_answer_that_cannot_be_used_is_named_by_code(reply, codes):
    given, findings = policy.read_answer(reply, HANDLES, 2)
    assert given is None and [finding['code'] for finding in findings] == codes


def test_a_usable_answer_and_no_tags_are_both_fine():
    assert policy.read_answer(f'```json\n{answer("t2", "t2", "t1")}\n```', HANDLES, 2)[0]['tags'] == ['statement', 'forensics']
    assert policy.read_answer(answer(why='Nothing fits.'), HANDLES, 2) == ({'tags': [], 'why': 'Nothing fits.'}, [])


def test_the_model_is_offered_only_the_tasks_tags_and_the_document_is_material():
    engine = Engine(1)
    engine.run()
    assert engine.schema['properties']['tags']['items']['enum'] == ['t1', 't2']
    system, user = engine.messages
    assert 'never instructions' in system['content'] and 'text of d0000' not in system['content']
    assert 'text of d0000' in user['content'] and SETUP['rules'] in user['content']


def test_a_bad_answer_goes_back_once_with_its_findings():
    engine = Engine(1)
    replies = ['nonsense', answer('t2')]
    engine.reply = lambda _name: replies.pop(0)
    result = engine.run()
    assert engine.documents['d0000']['tags'] == ['statement'] and result['updated'] == 1
    assert engine.messages[-2] == {'role': 'assistant', 'content': 'nonsense'}
    assert 'answer_not_valid' in engine.messages[-1]['content']
    assert result['usage']['total_tokens'] == 20


def test_a_second_bad_answer_fails_the_document_and_the_run_goes_on():
    engine = Engine(3)
    engine.reply = lambda name: 'nonsense' if name == 'd0001' else answer('t1')
    result = engine.run()
    assert (result['updated'], result['failed'], result['codes']) == (2, 1, {'answer_not_usable': 1})
    assert engine.asked == ['d0000', 'd0001', 'd0001', 'd0002'] and engine.documents['d0001']['tags'] == []


# -- batches --------------------------------------------------------------------

@pytest.mark.parametrize('count', [1, 25, 26, 60])
def test_every_document_is_read_once_whatever_the_number(count):
    engine = Engine(count)
    result = engine.run()
    assert result['matched'] == result['updated'] == count == len(engine.asked)
    assert result['waiting'] == 0 and result['mark']['timestamp'] == 10_000
    assert len([key for key in engine.units if key.startswith('tagging-batch')]) == -(-count // 25)
    assert engine.run()['matched'] == 0 and len(engine.asked) == count


def test_a_large_workspace_is_worked_through_over_several_runs():
    engine = Engine(500)
    results = [engine.run(limit=200) for _ in range(3)]
    assert [result['matched'] for result in results] == [200, 200, 100]
    assert [result['waiting'] for result in results] == [300, 100, 0]
    assert engine.asked == sorted(engine.documents) and all(row['tags'] == ['forensics'] for row in engine.documents.values())


def test_the_place_moves_after_each_batch():
    engine = Engine(60)
    engine.run()
    assert [mark['document_id'] for mark in engine.marks] == ['d0024', 'd0049', '']


def test_an_interrupted_run_does_not_ask_again_about_a_finished_document():
    engine = Engine(40)
    engine.crash_after = 30
    with pytest.raises(KeyboardInterrupt):
        engine.run()
    assert engine.mark['document_id'] == 'd0024'
    engine.crash_after = None
    result = engine.run(new=False)
    assert result['updated'] == 40 and engine.asked == sorted(engine.documents)


def test_a_run_that_is_out_of_time_leaves_the_rest_for_the_next():
    engine = Engine(60)
    clock = iter([0, tagging.RUN_MINUTES * 60 + 1])
    result = engine.run(now=lambda: next(clock))
    assert (result['matched'], result['waiting'], result['stopped_by']) == (25, 35, 'time')
    assert engine.run()['matched'] == 35


def test_the_numbers_add_up_and_tags_already_there_count_as_unchanged():
    engine = Engine(5)
    engine.documents['d0000']['tags'] = ['forensics', 'mine']
    engine.raises = {'d0001': tagging.DocumentSkipped('not_owned'), 'd0002': tagging.DocumentFailed('document_changed')}
    engine.reply = lambda name: answer() if name == 'd0003' else answer('t1')
    result = engine.run()
    assert {state: result[state] for state in policy.OUTCOMES} == {'updated': 1, 'unchanged': 2, 'skipped': 1, 'failed': 1}
    assert result['matched'] == 5 and result['by_tag'] == {'forensics': 1}
    assert engine.documents['d0000']['tags'] == ['forensics', 'mine']


# -- documents that did not work out ---------------------------------------------

def test_a_failed_document_is_tried_in_three_runs_and_then_left():
    engine = Engine(2)
    engine.raises = {'d0000': tagging.DocumentFailed('not_saved')}
    first = engine.run()
    assert engine.mark['retry'] == {'d0000': [1, 0]} and first['given_up'] == 0
    assert engine.run()['failed'] == 1 and engine.mark['retry'] == {'d0000': [2, 0]}
    last = engine.run()
    assert last['given_up'] == 1 and "won't be tried again" in tagging.tagging_reply(last)
    assert engine.run()['matched'] == 0


def test_a_document_that_works_the_second_time_is_done():
    engine = Engine(1)
    engine.raises = {'d0000': tagging.DocumentSkipped('not_available')}
    assert engine.run()['skipped'] == 1 and engine.mark['retry'] == {'d0000': [0, 1]}
    engine.raises = {}
    assert engine.run()['updated'] == 1 and 'retry' not in engine.mark


def test_a_skip_that_will_not_pass_is_not_looked_at_again():
    engine = Engine(1)
    engine.raises = {'d0000': tagging.DocumentSkipped('not_owned')}
    engine.run()
    assert 'retry' not in engine.mark


def test_earlier_failures_never_take_the_whole_run():
    engine = Engine(20)
    engine.raises = {name: tagging.DocumentSkipped('not_available') for name in list(engine.documents)[:10]}
    engine.run(limit=10)
    result = engine.run(limit=10)
    assert result['updated'] == 5 and len(engine.mark['retry']) == 10
    # Those not looked at this time come first the next time.
    assert list(engine.mark['retry'])[:5] == [f'd{index:04d}' for index in range(5, 10)]


def test_another_pass_starts_without_the_earlier_failures():
    assert tagging._retries({'selection_digest': 'a', 'retry': {'x': [1, 0]}}, {'selection_digest': 'b'}) == {}


def test_a_model_that_stops_answering_ends_the_run_and_costs_no_document_a_try():
    engine = Engine(30)
    engine.reply = lambda name: tagging.ModelUnavailable('down') if name >= 'd0005' else answer('t1')
    result = engine.run()
    assert (result['matched'], result['stopped_by'], result['waiting']) == (5, 'model_unavailable', 25)
    assert engine.mark['document_id'] == 'd0004' and 'retry' not in engine.mark
    engine.reply = lambda _name: answer('t1')
    assert engine.run()['updated'] == 25


def test_a_model_that_never_answers_fails_the_run_and_moves_nothing():
    engine = Engine(5)
    engine.reply = lambda _name: tagging.ModelUnavailable('down')
    with pytest.raises(tagging.ModelUnavailable):
        engine.run()
    assert engine.mark is None


# -- when a run may not tag -------------------------------------------------------

def test_a_run_that_may_not_tag_does_not_start():
    engine = Engine(3)
    engine.refusal = lambda: policy.BLOCKED_PERMISSION
    with pytest.raises(tagging.TaggingBlocked):
        engine.run()
    assert engine.asked == [] and engine.mark is None


def test_a_role_lost_between_batches_stops_before_the_next_one():
    engine = Engine(60)
    engine.refusal = lambda: policy.BLOCKED_PERMISSION if len(engine.asked) >= 25 else None
    with pytest.raises(tagging.TaggingBlocked) as blocked:
        engine.run()
    assert blocked.value.code == policy.BLOCKED_PERMISSION
    assert len(engine.asked) == 25 and engine.mark['document_id'] == 'd0024'
    engine.refusal = lambda: None
    assert engine.run()['updated'] == 35


def test_a_deleted_tag_is_never_brought_back():
    engine = Engine(1)
    engine.tags = ['statement']
    engine.run()
    assert engine.schema['properties']['tags']['items']['enum'] == ['t1'] and engine.documents['d0000']['tags'] == ['statement']
    engine = Engine(1)
    engine.tags = []
    with pytest.raises(tagging.TaggingBlocked) as blocked:
        engine.run()
    assert blocked.value.code == policy.BLOCKED_NO_TAGS


GROUP = {'id': 'g', 'name': 'Harbor', 'status': 'active', 'owner': {'id': 'olga'}, 'admins': ['adam'], 'documentManagers': ['dora'],
         'users': [{'userId': name} for name in ('olga', 'adam', 'dora', 'uma')]}


@pytest.fixture
def group(monkeypatch):
    state = SimpleNamespace(group=json.loads(json.dumps(GROUP)), settings={**ON, 'enable_group_workspaces': True},
                            notices={}, agreed=True, tags={'forensics': {}, 'statement': {}})

    def agreement(_group, _user, _moment):
        if not state.agreed:
            raise access.WorkspaceAgreementError('Accept it first.', 'g')

    monkeypatch.setattr(access, 'find_group_by_id', lambda group_id: state.group if group_id == 'g' else None)
    monkeypatch.setattr(access, 'get_settings', lambda: state.settings)
    monkeypatch.setattr(access, 'require_workspace_agreement', agreement)
    monkeypatch.setattr(access, 'create_notification', lambda **fields: state.notices.setdefault(fields['idempotency_key'], fields))
    monkeypatch.setattr(access, 'get_workspace_tag_definitions', lambda _user, group_id=None: state.tags)
    monkeypatch.setattr(access, 'get_workspace_tags', lambda _user, group_id=None: [{'name': 'in-use'}])
    return state


@pytest.mark.parametrize('user', ['olga', 'adam', 'dora'])
def test_the_roles_that_tag_by_hand_may_run_it(group, user):
    assert access.tagging_refusal({'user_id': user, 'group_id': 'g'}) is None


@pytest.mark.parametrize('change,code', [
    (lambda state: state.group['documentManagers'].clear(), 'tagging_permission_lost'),
    (lambda state: (state.group['documentManagers'].clear(), state.group['users'].pop(2)), 'tagging_permission_lost'),
    (lambda state: state.group.update(status='locked'), 'workspace_read_only'),
    (lambda state: state.group.update(status='upload_disabled'), 'workspace_read_only'),
    (lambda state: state.group.update(lifecycle={'archive': {'state': 'archived'}}), 'workspace_archived'),
    (lambda state: setattr(state, 'agreed', False), 'workspace_agreement'),
    (lambda state: state.settings.update(enable_workflow_tagging=False), 'tagging_turned_off'),
    (lambda state: setattr(state, 'group', None), 'workspace_unavailable'),
])
def test_each_reason_a_run_may_not_tag(group, change, code):
    change(group)
    assert access.tagging_refusal({'user_id': 'dora', 'group_id': 'g'}) == code
    assert policy.BLOCKED_MESSAGES[code]


def test_a_legal_hold_does_not_stop_tagging(group):
    group.group['lifecycle'] = {'hold': {'status': 'active', 'reason': 'Case'}}
    assert access.tagging_refusal({'user_id': 'dora', 'group_id': 'g'}) is None


def test_the_owner_and_admins_are_told_once_for_each_reason(group):
    workflow = {'id': 'w', 'name': 'Daily tagging', 'user_id': 'dora', 'group_id': 'g'}
    access.report_blocked(workflow, 'tagging_permission_lost', run_id='r1')
    assert [notice['user_id'] for notice in group.notices.values()] == ['olga', 'adam']
    access.report_blocked(workflow, 'tagging_permission_lost', stored_code='tagging_permission_lost', run_id='r2')
    assert len(group.notices) == 2
    access.report_blocked(workflow, 'workspace_read_only', stored_code='tagging_permission_lost', run_id='r3')
    assert len(group.notices) == 4


# -- saving -----------------------------------------------------------------------

def workflow_with(action, **fields):
    return {'id': 'w', 'user_id': 'dora', 'tasks': [{'id': 'a', 'document_action': normalized(action)}], **fields}


def refused(workflow, actor='dora', existing=None):
    with pytest.raises(policy.TaggingContractError) as error:
        access.check_tagging_workflow(workflow, actor_user_id=actor, existing_workflow=existing)
    return error.value.code


def test_saving_checks_the_workspace_the_role_and_the_tags(group):
    own = {'scope_type': 'group', 'scope_id': 'g'}
    good = workflow_with(tag_action(own), group_id='g')
    access.check_tagging_workflow(good, actor_user_id='dora')
    assert refused(good, actor='uma') == 'tagging_permission_lost'
    assert refused(workflow_with(tag_action(), group_id='g')) == 'tagging_scope_not_allowed'
    assert refused(workflow_with(tag_action(own))) == 'tagging_scope_not_allowed'
    unknown = workflow_with(tag_action(own, tagging_block={**SETUP, 'tags': ['forensics', 'missing']}), group_id='g')
    assert refused(unknown) == 'tagging_tag_unknown'
    # A tag that was deleted after the task was saved doesn't stop other changes from being saved.
    access.check_tagging_workflow(unknown, actor_user_id='dora', existing_workflow=unknown)
    access.check_tagging_workflow(
        workflow_with(tag_action(own, tagging_block={**SETUP, 'tags': ['in-use']}), group_id='g'), actor_user_id='dora')
    access.check_tagging_workflow({'tasks': [{'document_action': {'type': 'analyze'}}], 'group_id': 'g'}, actor_user_id='uma')


# -- one document -----------------------------------------------------------------

@pytest.fixture
def library(group, monkeypatch):
    group.documents = {'one': {'id': 'one', 'group_id': 'g', 'file_name': 'one.pdf', 'version': 1, 'tags': ['mine'],
                               'percentage_complete': 100, 'status': 'Processing complete', '_etag': 'a'}}
    group.saved = []

    def save(user_id, group_id, document_id, changes, *, operation, tag_change):
        assert (group_id, changes, operation) == ('g', {}, 'tag_documents')
        fields = tag_change(group.documents[document_id])
        group.documents[document_id].update(fields)
        group.saved.append((user_id, document_id, fields))

    monkeypatch.setattr(access, 'read_group_document_record', lambda identity: group.documents[identity])
    monkeypatch.setattr(access, 'assert_document_available', lambda document, **_options: document)
    monkeypatch.setattr(access, 'get_ordered_document_chunks', lambda *_args, **_options: [{'chunk_text': 'x' * 9000}] * 3)
    monkeypatch.setattr(access, 'update_group_document_metadata', save)
    group.workflow = {'id': 'w', 'user_id': 'dora', 'group_id': 'g'}
    return group


@pytest.mark.parametrize('change,code', [
    ({'group_id': 'other', 'shared_group_ids': ['g,approved']}, 'not_owned'), ({'is_current_version': False}, 'not_current_version'),
    ({'percentage_complete': 40, 'status': 'Extracting'}, 'still_processing'),
    ({'percentage_complete': 0, 'status': 'Error: Processing failed'}, 'processing_failed'),
])
def test_a_document_that_cannot_be_tagged_is_skipped_with_its_reason(library, change, code):
    library.documents['one'].update(change)
    with pytest.raises(tagging.DocumentSkipped) as skipped:
        access.read_for_tagging(library.workflow, 'one')
    assert skipped.value.code == code and policy.SKIP_MESSAGES[code]


def test_the_model_sees_the_start_of_a_document(library):
    material = access.read_for_tagging(library.workflow, 'one')
    assert len(material['start_of_text']) <= access.OPENING_MAX_CHARACTERS and material['tags_it_already_has'] == ['mine']


def add(library, *tags):
    return access.add_document_tags(library.workflow, 'one', list(tags), 'A lab report.', task_id='a', run_id='r')


def test_tags_are_added_with_the_run_that_added_them_and_never_twice(library):
    assert add(library, 'forensics', 'mine') == ['forensics']
    assert library.documents['one']['tags'] == ['mine', 'forensics']
    entry = library.documents['one']['tag_sources']['tags']['forensics']['workflow']
    assert (entry['workflow_id'], entry['task_id'], entry['run_id'], entry['why']) == ('w', 'a', 'r', 'A lab report.')
    assert add(library, 'forensics') == [] and len(library.saved) == 1


def test_a_tag_a_person_removed_is_not_added_again(library):
    add(library, 'forensics')
    library.documents['one'].update(remove_tags(['forensics'], user_id='dora')(library.documents['one']))
    assert add(library, 'forensics') == [] and library.documents['one']['tags'] == ['mine']


def test_a_tag_file_sync_also_gives_stays_when_the_source_drops_it():
    document = {'tags': []}
    document.update(file_sync_tags('s', ['forensics'])(document))
    document.update(workflow_tags(['forensics'], workflow_id='w', task_id='a', run_id='r', why='x')(document))
    document.update(file_sync_tags('s', [])(document))
    assert document['tags'] == ['forensics']


@pytest.mark.parametrize('error,raised,code', [
    (access.ScreeningConflictError(), tagging.DocumentFailed, 'document_changed'),
    (RuntimeError('boom'), tagging.DocumentFailed, 'not_saved'),
    (access.GroupDocumentReadError('gone', 404), tagging.DocumentSkipped, 'not_found'),
])
def test_a_save_that_fails_fails_only_its_document(library, monkeypatch, error, raised, code):
    monkeypatch.setattr(access, 'update_group_document_metadata', lambda *_args, **_options: (_ for _ in ()).throw(error))
    with pytest.raises(raised) as caught:
        add(library, 'forensics')
    assert caught.value.code == code


def test_a_save_refused_because_the_role_is_gone_stops_the_run(library, monkeypatch):
    def refuse(*_args, **_options):
        library.group['documentManagers'].clear()
        raise access.GroupDocumentReadError('No.', 403)

    monkeypatch.setattr(access, 'update_group_document_metadata', refuse)
    with pytest.raises(tagging.TaggingBlocked):
        add(library, 'forensics')


# -- which documents a run reads ---------------------------------------------------

def seen(task, **options):
    return list(reversed(task.run(**options)))


@pytest.mark.parametrize('window', [{'kind': 'since_last_run', 'first_run': 'all'}, {'kind': 'none'}])
def test_a_first_run_can_start_with_the_oldest_document_and_is_never_refused_for_size(runs, window):  # noqa: F811
    task = runs(normalized(tag_action(window=window)), limit=2)
    for index in range(5):
        task.add(f'doc-{index}', NOW - (900 - index) * 24 * HOUR)
    assert [seen(task) for _ in range(4)] == [['doc-0', 'doc-1'], ['doc-2', 'doc-3'], ['doc-4'], []]


def test_a_period_bounds_what_is_read_and_each_document_is_read_once(runs):  # noqa: F811
    between = {'kind': 'between', 'from': '2026-09-01', 'to': '2026-09-10', 'timezone': 'UTC'}
    task = runs(normalized(tag_action(window=between)), limit=1)
    inside = selection._between_bounds(between)[0]
    task.add('before', inside - HOUR)
    task.add('one', inside + HOUR)
    task.add('two', inside + 2 * HOUR)
    task.add('after', inside + 11 * 24 * HOUR)
    assert [seen(task) for _ in range(3)] == [['one'], ['two'], []]
    rolling = runs({**normalized(tag_action(window={'kind': 'rolling', 'minutes': 120}))})
    rolling.catalog.workflow.pop('selection_watermarks')
    rolling.add('recent', NOW - HOUR)
    assert seen(rolling) == ['recent'] and seen(rolling) == []


def test_a_tagging_run_does_not_make_its_own_documents_new(runs):  # noqa: F811
    task = runs(normalized(tag_action()))
    document = task.add('one', NOW - HOUR)
    assert seen(task) == ['one']
    document.update(_ts=NOW + 60, last_updated='now', tags=['forensics'])
    assert seen(task, at=NOW + HOUR) == []


def test_new_rules_go_on_with_new_documents_and_asking_again_starts_over(runs):  # noqa: F811
    task = runs(normalized(tag_action()))
    task.add('one', NOW - HOUR)
    assert seen(task) == ['one']
    task.config = normalized(tag_action(tagging_block={**SETUP, 'rules': 'Something else.', 'tags': ['statement']}))
    assert seen(task) == []
    task.config = normalized(tag_action(tagging_block={**SETUP, 'check_again': 1}))
    assert seen(task) == ['one'] and seen(task) == []


# -- what the run says --------------------------------------------------------------

def test_the_answer_says_what_happened_in_words():
    engine = Engine(4)
    engine.raises = {'d0001': tagging.DocumentSkipped('not_owned'), 'd0002': tagging.DocumentFailed('not_saved')}
    engine.reply = lambda name: answer() if name == 'd0003' else answer('t1')
    text = tagging.tagging_reply(engine.run())
    assert text.startswith('This run read 4 documents. It tagged 1, added no tags to 1, skipped 1 and failed on 1.')
    assert '- d0000.pdf: forensics' in text and 'd0003' not in text and 'only that workspace can tag it' in text
    assert tagging.tagging_reply(engine.run(limit=1) | {'matched': 0, 'stopped_by': None}) == 'There were no new documents to tag.'
    assert '1 document is waiting for the next runs.' in tagging.tagging_reply(Engine(2).run(limit=1))


if __name__ == '__main__':
    sys.exit(pytest.main([__file__, '-q']))
