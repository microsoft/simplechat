#!/usr/bin/env python3
# test_generated_file_earlier_turn_results.py
"""
Functional test for naming an earlier turn's action results as a file's rows.
Version: 1.0.413
Implemented in: 1.0.319
An empty result is not a row (tracker #82): 1.0.413

In run 26 (NASA-02 turn 3) the request "put the exceptions in a CSV" followed a first turn whose
agent had read the battery telemetry (three parameter histories, the alarms, the events) and a
second turn about contact periods. The third turn's calls held one row result, a contact-register
row the chat's table step had filtered, and the agent could name only this turn's calls: that row
became the file.

The saved conversation's calls are rebuilt here with invented names. This test ensures that:
- an earlier turn's action results are marked with how many turns back they are, and context
  records, earlier file selections and failed calls are left out;
- what can be named lists this turn's results and each earlier turn's, with the turn to give;
- a named result of an earlier turn resolves to that turn's calls only, a turn that is out of
  range is refused, and the same function named from two turns says which row came from which;
- a selection also lists what could be named and was not;
- the file step resolves the same selection from this turn's calls and the earlier turns';
- the tool reads the earlier turns' results the invocation kept, and the route hands them over;
- the turn context lists what can be named when a file is owed;
- a result whose row list is empty (a filter that matched nothing) has no rows and is not
  listed as nameable (from 1.0.413; before, its own fields were read as one row).
"""

import ast
import csv
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

TESTS_DIR = Path(__file__).resolve().parent
APP_DIR = TESTS_DIR.parent / 'application' / 'single_app'
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(TESTS_DIR))

import functions_generated_file_exports as exports  # noqa: E402
from functions_conversation_context import (  # noqa: E402
    CONVERSATION_CONTEXT_MAX_JSON_CHARS,
    build_conversation_context_snapshot,
    serialize_conversation_context_snapshot,
)
from test_support.versioning import assert_app_version_at_least  # noqa: E402
from test_generated_file_several_named_results import (  # noqa: E402
    ALARMS, CALLED, EVENTS, HISTORY, WINDOW, _citation, _samples,
)

REQUEST = 'Put the exceptions in a CSV so the engineer can review them.'
REPLY = 'The exceptions are the warning samples, alarms and events of the reviewed window.'
MEMORY = {
    'plugin_name': 'fact_memory', 'function_name': 'search_facts', 'success': True,
    'function_result': {'facts': [{'value': 'a remembered fact'}]},
}
CONTEXT = {
    'plugin_name': 'SimpleChat', 'function_name': 'conversation_context', 'success': True,
    'function_result': {'application': {'name': 'SimpleChat'}, 'message_metadata': {'items': [1, 2]}},
}
REGISTER_ROW = {'contact_id': 'C-1', 'evidence_kind': 'earlier register only; not in the archive'}


def _register(function_name, rows):
    return {
        'plugin_name': 'TabularProcessingPlugin', 'function_name': function_name, 'success': True,
        'function_result': json.dumps({'filename': 'register.csv', 'data': rows, 'has_more': False}),
    }


# Turn 1 (two turns back): the agent's telemetry reads, three parameters as in run 26.
FIRST_TURN = [
    _register('filter_rows', []),
    MEMORY, CONTEXT,
    *(_citation('list_parameter_history', _samples(values, warnings), {'parameter': parameter, **WINDOW})
      for parameter, (values, warnings) in list(HISTORY.items())[:3]),
    _citation('list_events', EVENTS, dict(WINDOW)),
    _citation('list_alarms', ALARMS, dict(WINDOW)),
    {**_citation('list_alarms', ALARMS[:1], dict(WINDOW)), 'success': False},
]
# Turn 2 (one turn back): the contact periods, from the register.
SECOND_TURN = [_register('query_tabular_data', [{'contact_id': f'C-{index}'} for index in (1, 2, 3)]), MEMORY, CONTEXT]
# Turn 3 (this turn): the chat's table step found the register's one unusual row.
THIS_TURN = [_register('filter_rows', [REGISTER_ROW]), MEMORY, CONTEXT]
EARLIER = exports.earlier_turn_action_results([SECOND_TURN, FIRST_TURN])
EXCEPTIONS = [
    {'function_name': 'list_parameter_history', 'turn': 2, 'argument_columns': ['parameter'],
     'rows_where': {'column': 'monitoring_result', 'values': ['WARNING']}},
    {'function_name': 'list_alarms', 'turn': 2, 'rows_where': {'column': 'severity', 'values': ['WARNING']}},
    {'function_name': 'list_events', 'turn': 2, 'rows_where': {'column': 'severity', 'values': ['WARNING']}},
]


def resolve(named, calls=None):
    return exports.resolve_named_action_results([*THIS_TURN, *EARLIER] if calls is None else calls, named)


def selection(resolved):
    assert 'finding' not in resolved, resolved
    return {
        'plugin_name': 'GeneratedFile', 'function_name': 'use_action_result', 'success': True,
        'function_result': json.dumps({'selected': True, **{key: value for key, value in resolved.items() if key != 'rows'}}),
    }


def test_version():
    assert_app_version_at_least('1.0.319')


def test_earlier_results_are_marked_with_their_turn_and_context_is_left_out():
    assert [(call['function_name'], call['earlier_turn']) for call in EARLIER] == [
        ('query_tabular_data', 1),
        ('filter_rows', 2), *[('list_parameter_history', 2)] * 3, ('list_events', 2), ('list_alarms', 2),
    ]
    selected = selection(resolve([{'function_name': 'filter_rows'}]))
    assert exports.earlier_turn_action_results([[selected, *THIS_TURN]]) == [{**THIS_TURN[0], 'earlier_turn': 1}]
    # Three earlier turns at most, and a bounded number of calls.
    many = exports.earlier_turn_action_results([[THIS_TURN[0]]] * 5)
    assert [call['earlier_turn'] for call in many] == [1, 2, 3]
    crowded = exports.earlier_turn_action_results([[THIS_TURN[0]] * 100])
    assert len(crowded) == exports.NAMED_ACTION_RESULT_MAX_EARLIER_CALLS
    assert exports.earlier_turn_action_results(None) == []


def test_run_26_could_name_only_the_register_row():
    """This turn alone: the one nameable row result is the register row, as in the run."""
    nameable = exports.describe_nameable_results(THIS_TURN)
    assert [(item['turn'], item['function_name'], item['row_count']) for item in nameable] == [(0, 'filter_rows', 1)]


def test_what_can_be_named_lists_every_turn():
    nameable = exports.describe_nameable_results([*THIS_TURN, *EARLIER])
    assert [(item['turn'], item['function_name'], item['call_count'], item['row_count']) for item in nameable] == [
        (0, 'filter_rows', 1, 1),
        (1, 'query_tabular_data', 1, 3),
        # The second turn's filter matched nothing: it has no rows, so it cannot be named
        # (from 1.0.413; before, its file name and zero count were read as one row).
        (2, 'list_parameter_history', 3, 36),
        (2, 'list_events', 1, 6),
        (2, 'list_alarms', 1, 5),
    ]
    history = next(item for item in nameable if item['function_name'] == 'list_parameter_history')
    assert history['plugin_name'] == CALLED and history['calls_differ_by'] == ['parameter']
    # Every listed result resolves as it is listed.
    for item in nameable:
        assert resolve([item])['row_count'] == item['row_count'], item


def test_a_read_answered_not_there_holds_no_row():
    """A typed not-found result (1.0.316) is a successful call whose fields are no file row."""
    from functions_call_outcomes import not_found_result

    not_there = {
        'plugin_name': 'OpenApiPlugin', 'function_name': 'search_reports', 'success': True,
        'function_arguments': {'code': 'X-1'},
        'function_result': json.dumps(not_found_result('No matches found.', status_code=404, method='GET')),
    }
    found = {**not_there, 'function_arguments': {'code': 'X-2'}, 'function_result': json.dumps([{'report': 'R-1'}])}
    earlier = exports.earlier_turn_action_results([[not_there]])
    assert exports.describe_nameable_results([not_there, *earlier]) == []
    for calls, named in (([not_there], {}), (earlier, {'turn': 1})):
        refused = resolve([{'function_name': 'search_reports', **named}], calls=calls)
        assert refused['refused_results'][0]['error_code'] == 'result_has_no_rows'
    # Beside a call that returned data, only the data is a row.
    both = resolve([{'function_name': 'search_reports'}], calls=[not_there, found])
    assert both['row_count'] == 1 and both['rows'][0]['report'] == 'R-1'
    assert 'outcome' not in both['rows'][0]


def test_the_battery_exceptions_of_the_first_turn_make_the_file():
    resolved = resolve(EXCEPTIONS)
    # 5 voltage, 2 charge and 3 margin warning samples, 5 alarms, 2 warning events.
    assert resolved['row_count'] == 17
    assert [(item['turn'], item['rows_held'], item['row_count']) for item in resolved['results']] == [
        (2, 36, 10), (2, 5, 5), (2, 6, 2),
    ]
    assert all('WARNING' in (row['monitoring_result'], row['severity']) for row in resolved['rows'])
    assert 'C-1' not in json.dumps(resolved['rows'])
    other = [(item['turn'], item['function_name']) for item in resolved['other_nameable_results']]
    assert other == [(0, 'filter_rows'), (1, 'query_tabular_data')]

    citations = [*THIS_TURN, selection(resolved), *EARLIER]
    assert exports.find_named_action_result(citations)['rows'] == resolved['rows']
    export = exports.build_generated_file_export(REQUEST, REPLY, function_results=citations)
    rows = list(csv.DictReader(io.StringIO(export['file_content'])))
    assert len(rows) == export['row_count'] == 17
    assert [row['parameter'] for row in rows[:10]] == (
        ['/Demo/Unit-1/voltage'] * 5 + ['/Demo/Unit-1/charge'] * 2 + ['/Demo/Unit-1/margin'] * 3
    )
    # Without the earlier turns' calls the selection no longer resolves, and no file is made.
    assert exports.find_named_action_result([*THIS_TURN, selection(resolved)])['finding'] == 'function_not_called'
    assert exports.build_generated_file_export(REQUEST, REPLY, function_results=[*THIS_TURN, selection(resolved)]) is None


def test_a_turn_is_named_exactly():
    # Named without its turn, a function of an earlier turn was not called this turn.
    refused = resolve([{'function_name': 'list_alarms'}])
    assert refused['refused_results'][0]['error_code'] == 'function_not_called'
    listed = {(item['turn'], item['function_name']) for item in refused['nameable_results']}
    assert (2, 'list_alarms') in listed
    assert resolve([{'function_name': 'list_alarms', 'turn': 1}])['refused_results'][0] == {
        'index': 0, 'error_code': 'function_not_called', 'function_name': 'list_alarms', 'turn': 1,
    }
    for turn in (4, -1, '2', 1.5, True):
        refused = resolve([{'function_name': 'list_alarms', 'turn': turn}])
        assert refused['refused_results'][0]['error_code'] == 'turn_not_available', turn
    assert resolve([{'function_name': 'filter_rows', 'turn': 0}])['row_count'] == 1


def test_one_function_from_two_turns_says_which_row_came_from_which():
    resolved = resolve([{'function_name': 'filter_rows'}, {'function_name': 'query_tabular_data', 'turn': 1}])
    assert resolved['row_count'] == 4
    both = resolve([{'function_name': 'filter_rows'}, {'function_name': 'filter_rows', 'turn': 1}],
                   calls=[*THIS_TURN, *exports.earlier_turn_action_results([THIS_TURN])])
    assert [row['source_result'] for row in both['rows']] == [
        'TabularProcessingPlugin.filter_rows', 'TabularProcessingPlugin.filter_rows (turn -1)',
    ]
    twice = resolve([{'function_name': 'list_alarms', 'turn': 2}, {'function_name': 'list_alarms', 'turn': 2}])
    assert twice['refused_results'][0]['error_code'] == 'result_named_twice'
    assert twice['refused_results'][0]['turn'] == 2


def test_the_tool_reads_the_earlier_results_the_invocation_kept():
    import semantic_kernel_plugins.generated_file_plugin as plugin
    from functions_action_credentials import _continuation

    token = _continuation.set({'retained_agent_citations': list(THIS_TURN), 'earlier_turn_results': list(EARLIER)})
    services = plugin.user_input_services
    plugin.user_input_services = lambda: SimpleNamespace(capture_citations=None)
    try:
        calls = plugin.turn_action_results()
    finally:
        plugin.user_input_services = services
        _continuation.reset(token)
    assert calls[:len(THIS_TURN)] == THIS_TURN
    assert calls[len(THIS_TURN):] == EARLIER


def _source(name):
    return (APP_DIR / name).read_text(encoding='utf-8')


def test_the_route_hands_the_earlier_results_to_the_agent_and_the_file_step():
    route = _source('route_backend_chats.py')
    assert "'earlier_action_results': list(reversed(earlier_action_results))" in route
    assert 'earlier_turn_results = earlier_turn_action_results(' in route
    assert route.count('earlier_turn_results=earlier_turn_results,') == 1
    # The streaming route's owed-file step runs both exports from one call (from 1.0.413).
    assert route.count('function_results=[*agent_citations_list, *earlier_turn_results]') == 1
    assert 'file_function_results = [*(agent_citations or []), *(earlier_turn_results or [])]' in route
    user_input = _source('route_backend_user_input.py')
    assert 'earlier_turn_results=descriptor.get("earlier_turn_results")' in user_input
    runtime = ast.parse(_source('agent_delegation_runtime.py'))
    execution = next(node for node in runtime.body if isinstance(node, ast.ClassDef) and node.name == 'AgentExecution')
    text = ast.get_source_segment(_source('agent_delegation_runtime.py'), execution)
    assert 'descriptor["earlier_turn_results"] = deepcopy(self.earlier_turn_results)' in text


def test_the_turn_context_lists_what_can_be_named_when_a_file_is_owed():
    owed = {'format': 'csv', 'nameable_results': exports.describe_nameable_results([*THIS_TURN, *EARLIER])}
    snapshot = build_conversation_context_snapshot({'chat_context': {}}, application_version='1.0.319', owed_file=owed)
    listed = [(item['turn'], item['function_name']) for item in snapshot['owed_file']['nameable_results']]
    assert listed == [
        (0, 'filter_rows'), (1, 'query_tabular_data'), (2, 'list_parameter_history'),
        (2, 'list_events'), (2, 'list_alarms'),
    ]
    crowded = {'format': 'csv', 'nameable_results': [
        {'turn': 3, 'function_name': 'f' * 300, 'plugin_name': 'p' * 300, 'call_count': 10, 'row_count': 10_000,
         'columns': ['c' * 300] * 50, 'calls_differ_by': ['a' * 300] * 50}
        for index in range(40)
    ]}
    metadata = {f'field_{index}': 'x' * 1900 for index in range(80)}
    small = build_conversation_context_snapshot(metadata, application_version='1.0.319', owed_file=crowded)
    assert small['owed_file']['format'] == 'csv' and small['owed_file']['nameable_result_count'] == 40
    assert len(small['owed_file']['nameable_results']) == 20
    assert len(serialize_conversation_context_snapshot(small)) <= CONVERSATION_CONTEXT_MAX_JSON_CHARS


def test_an_empty_result_has_no_rows():
    """Tracker #82: an empty filter result is not one row of its own fields."""
    empty = {'filename': 'register.xlsx', 'data': [], 'total_matches': 0}
    assert exports._extract_function_result_rows(empty) == []
    assert exports._extract_function_result_rows({'filename': 'register.xlsx', 'rows': [{'a': 1}]}) == [{'a': 1}]
    # A record with no row list is still read as one row.
    assert exports._extract_function_result_rows({'contact_id': 'C-1', 'station': 'X'}) == [
        {'contact_id': 'C-1', 'station': 'X'},
    ]


if __name__ == '__main__':
    import pytest
    sys.exit(pytest.main([__file__, '-q']))
