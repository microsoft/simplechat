# test_generated_csv_uses_authorized_action_rows.py
#!/usr/bin/env python3
"""
Functional test for CSV artifacts built from the rows a reply names.
Version: 1.0.413
Implemented in: 0.260.007; the rows the reply names in 1.0.90; a list of results in 1.0.261

Two customer conversations asked a telemetry agent to retrieve BatteryVoltage1 and create a
CSV. The agent retrieved 900 authorized samples, but the published artifact held 3 rows in one
conversation and 2 rows of server discovery metadata in the other. From 0.260.007 the server
picked action rows itself, reached back to earlier turns for them, and decided from the
request's wording whether action rows could stand in for the reply. In run 18 (NASA-02 turn 3)
that choice found no rows it would write, so no CSV was made, and the reply said one was.

From 1.0.90 the file's rows are the rows the reply names: the table in the reply, or the rows of
one of the agent's own action results from this turn, named with
GeneratedFile.use_action_result. This test ensures that:
- a named result supplies every row it returned, its pages merged and the turn's discovery
  calls left out, in place of a pasted sample;
- a reply's table is the file when nothing is named, and action rows nobody named never are;
- a name the turn's calls do not resolve is a typed finding, and no rows come from elsewhere;
- a tabular result is named like any other, its own paging flag marking the file partial;
- a clarification turn publishes nothing, and an answered clarification resumes the request;
- the CSV guidance states the contract.
"""

import json
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_DIR = ROOT / 'application' / 'single_app'
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_support.versioning import assert_app_version_at_least  # noqa: E402

from functions_generated_file_exports import (  # noqa: E402
    NAMED_ACTION_RESULT_FUNCTION_NAME,
    NAMED_ACTION_RESULT_PLUGIN_NAME,
    build_generated_file_export,
    build_generated_file_output_guidance,
    find_named_action_result,
    resolve_named_action_results,
)

IMPLEMENTED_VERSION = '1.0.90'

TELEMETRY_COLUMNS = (
    'generation_time_utc',
    'reception_time_utc',
    'battery_voltage_1_v',
    'raw_value',
    'monitoring_result',
    'validity_status',
)
TELEMETRY_ROWS = [
    {
        # Each sample carries its own acquisition time, so two pages never hold the same row.
        'generation_time_utc': f'2026-08-19T15:{37 + index // 60:02d}:{index % 60:02d}.371000+00:00',
        'reception_time_utc': f'2026-08-19T15:{37 + index // 60:02d}:{index % 60:02d}.372000+00:00',
        'battery_voltage_1_v': 27 + (index % 5),
        'raw_value': 27 + (index % 5),
        'monitoring_result': 'CRITICAL',
        'validity_status': 'ACQUIRED',
    }
    for index in range(900)
]
TELEMETRY_FUNCTION_RESULTS = [{
    'plugin_name': 'YamcsPlugin',
    'function_name': 'list_parameter_history',
    'success': True,
    'function_result': {'row_count': 900, 'rows': TELEMETRY_ROWS},
}]
# The real turn also ran two discovery calls before paging the history.
FULL_TURN_FUNCTION_RESULTS = [
    {
        'plugin_name': 'YamcsPlugin',
        'function_name': 'list_instances',
        'success': True,
        'function_result': {'rows': [{'name': 'simulator', 'state': 'RUNNING'}]},
    },
    {
        'plugin_name': 'YamcsPlugin',
        'function_name': 'list_parameters',
        'success': True,
        'function_result': {'rows': [{'qualified_name': '/YSS/SIMULATOR/BatteryVoltage1', 'units': 'V'}]},
    },
    {
        'plugin_name': 'YamcsPlugin',
        'function_name': 'list_parameter_history',
        'success': True,
        'function_result': {'rows': TELEMETRY_ROWS[:450]},
    },
    {
        'plugin_name': 'YamcsPlugin',
        'function_name': 'list_parameter_history',
        'success': True,
        'function_result': {'rows': TELEMETRY_ROWS[450:]},
    },
]
TELEMETRY_QUESTION = (
    'grab BatteryVoltage1 over the last 15 minutes, provide high granularity and create a csv'
)

DISCOVERY_FUNCTION_RESULTS = FULL_TURN_FUNCTION_RESULTS[:2]
CLARIFICATION_REPLY = (
    'Should each CSV row represent an extracted BatteryVoltage1 telemetry sample, '
    'and which columns should it include, for example: generation time, voltage (V), '
    'monitoring result, and validity status?'
)


def named(function_name, plugin_name='', success=True, selected=True):
    """The citation GeneratedFile.use_action_result leaves when the agent names a result."""
    return {
        'plugin_name': NAMED_ACTION_RESULT_PLUGIN_NAME,
        'function_name': NAMED_ACTION_RESULT_FUNCTION_NAME,
        'success': success,
        'function_result': json.dumps({
            'selected': selected, 'results': [{'function_name': function_name, 'plugin_name': plugin_name}],
        }),
    }


def resolve_one(function_results, function_name, plugin_name=''):
    """One named result, as the tool resolves it (a list of results from 1.0.261)."""
    return resolve_named_action_results(
        function_results, [{'function_name': function_name, 'plugin_name': plugin_name}],
    )


def build_sample_excerpt_reply(excerpt_row_count=3):
    """The reply that pasted real rows as a sample, as a Markdown table."""
    lines = [
        '| ' + ' | '.join(TELEMETRY_COLUMNS) + ' |',
        '| ' + ' | '.join('---' for _column in TELEMETRY_COLUMNS) + ' |',
    ]
    for row in TELEMETRY_ROWS[:excerpt_row_count]:
        lines.append('| ' + ' | '.join(str(row[column]) for column in TELEMETRY_COLUMNS) + ' |')
    return (
        'I retrieved **BatteryVoltage1** at 1 Hz. Samples: 900. Observed range 27 to 31 V.\n\n'
        + '\n'.join(lines) + '\n'
    )


def test_a_named_result_replaces_a_pasted_sample():
    """A named result is every row it returned, not the sample the reply pasted."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    sample_only = build_generated_file_export(
        TELEMETRY_QUESTION, build_sample_excerpt_reply(), function_results=TELEMETRY_FUNCTION_RESULTS,
    )
    # Nothing named: the file is the table the reply wrote, and says so.
    assert sample_only is not None and sample_only['row_count'] == 3
    assert sample_only['row_source'] == 'assistant response'
    assert 'passthrough_reason_code' not in sample_only

    export_payload = build_generated_file_export(
        TELEMETRY_QUESTION,
        build_sample_excerpt_reply(),
        function_results=TELEMETRY_FUNCTION_RESULTS + [named('list_parameter_history')],
    )
    assert export_payload is not None
    assert export_payload['row_count'] == len(TELEMETRY_ROWS)
    assert export_payload['row_source'] == 'structured function result'
    assert export_payload['passthrough_reason_code'] == 'named_action_result'
    assert list(export_payload['preview_rows'][0]) == list(TELEMETRY_COLUMNS)
    assert export_payload['rows_truncated'] is False


def test_a_reply_table_is_the_file_when_nothing_is_named():
    """A table the model composed is the file; the turn's action rows are not merged in."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    directory_results = [
        {
            'plugin_name': 'DirectoryPlugin',
            'function_name': 'list_people',
            'success': True,
            'function_result': {'value': [{'Name': 'Ada', 'Department': 'Engineering'}]},
        },
    ]
    export_payload = build_generated_file_export(
        'create a combined CSV',
        '| Name | Department |\n| --- | --- |\n| Assistant-selected | Finance |\n',
        function_results=directory_results,
    )
    assert export_payload is not None
    assert export_payload['row_source'] == 'assistant response'
    assert export_payload['row_count'] == 1


def test_action_rows_nobody_named_never_become_the_file():
    """Before 1.0.90 the server chose these rows itself; now no file is made from them."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    assert build_generated_file_export(
        'create a csv',
        'Retrieved the BatteryVoltage1 archive window and prepared the export.',
        function_results=TELEMETRY_FUNCTION_RESULTS,
    ) is None
    # No action rows and no table: nothing to write.
    assert build_generated_file_export('create a csv', 'Done.', function_results=[]) is None


def test_clarification_turn_publishes_no_artifact():
    """The turn that asks the schema clarification publishes no CSV."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    assert build_generated_file_export(
        'create a csv', CLARIFICATION_REPLY, function_results=DISCOVERY_FUNCTION_RESULTS,
    ) is None


def test_named_pages_are_one_dataset_without_discovery_rows():
    """Every page of the named function, in call order; the turn's other calls are not rows."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    resolved = resolve_one(FULL_TURN_FUNCTION_RESULTS, 'list_parameter_history')
    assert resolved['row_count'] == len(TELEMETRY_ROWS) and resolved['results'][0]['call_count'] == 2
    assert resolved['rows'] == TELEMETRY_ROWS
    assert resolved['columns'] == list(TELEMETRY_COLUMNS)
    assert resolved['results'][0]['plugin_name'] == 'YamcsPlugin' and resolved['rows_truncated'] is False

    # A page that re-reads rows an earlier page gave adds only its new rows; repeats inside
    # one response are records the action counted, and stay.
    overlapping = [
        {**FULL_TURN_FUNCTION_RESULTS[2], 'function_result': {'rows': TELEMETRY_ROWS[:450]}},
        {**FULL_TURN_FUNCTION_RESULTS[3], 'function_result': {'rows': TELEMETRY_ROWS[400:]}},
    ]
    assert resolve_one(overlapping, 'list_parameter_history')['row_count'] == 900
    repeated = [{**FULL_TURN_FUNCTION_RESULTS[2], 'function_result': {'rows': [TELEMETRY_ROWS[0]] * 2}}]
    assert resolve_one(repeated, 'list_parameter_history')['row_count'] == 2


def test_a_name_the_turn_does_not_resolve_is_a_typed_finding():
    """Each finding is a closed code with typed detail; no rows are read from elsewhere."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    assert resolve_one(FULL_TURN_FUNCTION_RESULTS, ' ')['finding'] == 'function_name_missing'
    not_called = resolve_one(FULL_TURN_FUNCTION_RESULTS, 'get_parameter_values')
    assert not_called['finding'] == 'function_not_called'
    assert [(item['function_name'], item['row_count']) for item in not_called['nameable_results']] == [
        ('list_instances', 1), ('list_parameters', 1), ('list_parameter_history', 900),
    ]
    # A selection is never itself a result to name, and a failed call is not a result.
    failed = [{**TELEMETRY_FUNCTION_RESULTS[0], 'success': False}, named('list_parameter_history')]
    assert resolve_one(failed, 'list_parameter_history')['finding'] == 'function_not_called'
    assert resolve_one(failed, NAMED_ACTION_RESULT_FUNCTION_NAME)['finding'] == 'function_not_called'

    two_plugins = TELEMETRY_FUNCTION_RESULTS + [{
        **TELEMETRY_FUNCTION_RESULTS[0], 'plugin_name': 'BackupYamcsPlugin',
        'function_result': {'rows': TELEMETRY_ROWS[:5]},
    }]
    assert resolve_one(two_plugins, 'list_parameter_history')['refused_results'] == [{
        'index': 0, 'error_code': 'function_ambiguous', 'function_name': 'list_parameter_history',
        'plugin_names': ['YamcsPlugin', 'BackupYamcsPlugin'],
    }]
    chosen = resolve_one(two_plugins, 'list_parameter_history', 'BackupYamcsPlugin')
    assert chosen['row_count'] == 5 and chosen['results'][0]['plugin_name'] == 'BackupYamcsPlugin'

    prose = [{
        'plugin_name': 'NotesPlugin', 'function_name': 'summarize', 'success': True,
        'function_result': 'The voltage stayed critical for the whole window.',
    }]
    assert resolve_one(prose, 'summarize')['refused_results'][0]['error_code'] == 'result_has_no_rows'


def test_a_selection_that_no_longer_resolves_makes_no_file():
    """A named result the turn's calls do not hold makes no file, not one from the reply's table."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    function_results = TELEMETRY_FUNCTION_RESULTS + [named('list_events')]
    assert find_named_action_result(function_results)['finding'] == 'function_not_called'
    assert build_generated_file_export(
        TELEMETRY_QUESTION, build_sample_excerpt_reply(), function_results=function_results,
    ) is None


def test_only_the_last_successful_selection_names_the_rows():
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    function_results = FULL_TURN_FUNCTION_RESULTS + [
        named('list_parameters'),
        named('list_parameter_history'),
        named('list_instances', success=False),
        named('list_instances', selected=False),
    ]
    resolved = find_named_action_result(function_results)
    assert resolved['results'][0]['function_name'] == 'list_parameter_history' and resolved['row_count'] == 900
    assert find_named_action_result(FULL_TURN_FUNCTION_RESULTS) is None
    assert find_named_action_result(None) is None


def test_a_tabular_result_is_named_like_any_other():
    """NASA-02 turn 3: the agent filtered a spreadsheet; its rows are now nameable."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    filtered = [{'Requirement': f'REQ-{index}', 'Status': 'Exception'} for index in range(5)]
    tabular = [{
        'plugin_name': 'TabularProcessingPlugin', 'function_name': 'filter_rows', 'success': True,
        'function_result': json.dumps({
            'filename': 'requirements.xlsx', 'data': filtered, 'has_more': True, 'next_start_row': 5,
        }),
    }]
    export_payload = build_generated_file_export(
        'Put the exceptions in a CSV.', 'I filtered the exceptions.', function_results=tabular + [named('filter_rows')],
    )
    assert export_payload['row_count'] == 5 and export_payload['preview_rows'][0] == filtered[0]
    # The action said more rows remain past this page, so the file says it is partial.
    assert export_payload['rows_truncated'] is True
    assert 'covers only the rows it returned' in export_payload['summary']


def test_answering_the_clarification_publishes_the_named_rows():
    """The answered clarification resumes the CSV request; its rows are the ones it names.

    From 1.0.413 the turn's request-intent record carries the CSV forward (the read is given the
    clarification and the previous reply's file outcome); the route passes it as the owed format.
    """
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    pending_format = 'csv'
    export_payload = build_generated_file_export(
        'yes, one row per sample',
        'Understood, one row per sample.',
        function_results=TELEMETRY_FUNCTION_RESULTS + [named('list_parameter_history')],
        pending_output_format=pending_format,
    )
    assert export_payload is not None and export_payload['row_count'] == len(TELEMETRY_ROWS)
    # Earlier turns are not read: with nothing named and no table, no file.
    assert build_generated_file_export(
        'yes, one row per sample', 'Understood, one row per sample.', function_results=[],
        pending_output_format=pending_format,
    ) is None


def test_the_owed_format_decides_over_the_wording():
    """The format the caller owes is the file written, whatever the wording names (1.0.413)."""
    assert_app_version_at_least('1.0.413')
    export_payload = build_generated_file_export(
        'actually make it a pdf',
        'Understood, one row per sample.',
        function_results=TELEMETRY_FUNCTION_RESULTS + [named('list_parameter_history')],
        pending_output_format='csv',
    )
    assert export_payload is not None and export_payload['output_format'] == 'csv'


def test_csv_guidance_states_the_contract():
    """The CSV guidance says where the file's rows come from, and how to name a result."""
    assert_app_version_at_least(IMPLEMENTED_VERSION)
    csv_guidance = build_generated_file_output_guidance('create a csv')
    assert "The file's rows are the rows you name, and only those" in csv_guidance
    assert 'GeneratedFile.use_action_result' in csv_guidance
    assert 'With neither, no file is made, and the saved reply says so.' in csv_guidance
    assert 'cannot create or attach files' in csv_guidance
    assert 'do not say a file is attached' in csv_guidance
    assert 'ask exactly one concise clarification' in csv_guidance
    assert build_generated_file_output_guidance('summarize the selected sources') == ''


def run_tests() -> bool:
    tests = [
        test_a_named_result_replaces_a_pasted_sample,
        test_a_reply_table_is_the_file_when_nothing_is_named,
        test_action_rows_nobody_named_never_become_the_file,
        test_clarification_turn_publishes_no_artifact,
        test_named_pages_are_one_dataset_without_discovery_rows,
        test_a_name_the_turn_does_not_resolve_is_a_typed_finding,
        test_a_selection_that_no_longer_resolves_makes_no_file,
        test_only_the_last_successful_selection_names_the_rows,
        test_a_tabular_result_is_named_like_any_other,
        test_answering_the_clarification_publishes_the_named_rows,
        test_the_owed_format_decides_over_the_wording,
        test_csv_guidance_states_the_contract,
    ]

    results = []
    for test in tests:
        print(f'\nRunning {test.__name__}...')
        try:
            test()
            print(f'{test.__name__} passed')
            results.append(True)
        except Exception as exc:
            print(f'{test.__name__} failed: {exc}')
            traceback.print_exc()
            results.append(False)

    passed = sum(1 for result in results if result)
    print(f'\nResults: {passed}/{len(tests)} tests passed')
    return all(results)


if __name__ == '__main__':
    sys.exit(0 if run_tests() else 1)
