# test_generated_structured_artifact_parity.py
#!/usr/bin/env python3
"""
Functional test for generated artifact parity across CSV, DOCX, PDF, JSON, and XML.
Version: 1.0.90
Implemented in: 0.260.010; rows from the result the agent names in 1.0.90

The CSV work in 0.260.007 through 0.260.009 left three gaps in the sibling
formats and one loose end:

  1. JSON and XML were built only by parsing the payload out of the assistant
     reply, so they could never use authorized action rows and never reached
     back to rows an earlier turn already gathered.
  2. The schema clarification gate lived inside the CSV branch, so a turn that
     asked a clarifying question could still publish a DOCX or PDF.
  3. DOCX and PDF guidance never forbade claiming that files cannot be created,
     which is the exact sentence that produced the truncated CSV.
  4. The DOCX and PDF passthrough reason code compared one row-source literal,
     so it was dropped when rows came from an earlier turn.

From 1.0.90 every format takes its rows from what the reply names: its own table or payload,
or one of the agent's action results from this turn named with GeneratedFile.use_action_result.
Earlier turns are not read, and the request's wording no longer decides.

This test ensures every generated file format resolves rows the same way and
refuses to publish on a clarification turn.
"""

import inspect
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
    build_structured_artifact_rows_payload,
)

IMPLEMENTED_VERSION = '1.0.90'

TELEMETRY_ROWS = [
    {'id': f'R-{index}', 'voltage': 27 + index % 5, 'state': 'CRITICAL'}
    for index in range(30)
]
TELEMETRY_FUNCTION_RESULTS = [{
    'plugin_name': 'YamcsPlugin',
    'function_name': 'list_parameter_history',
    'success': True,
    'function_result': {'row_count': len(TELEMETRY_ROWS), 'rows': TELEMETRY_ROWS},
}]
CLARIFICATION_REPLY = (
    'Should each row represent one telemetry sample, and which columns should it include?'
)


def named(function_name='list_parameter_history'):
    """The citation GeneratedFile.use_action_result leaves when the agent names a result."""
    return {
        'plugin_name': NAMED_ACTION_RESULT_PLUGIN_NAME,
        'function_name': NAMED_ACTION_RESULT_FUNCTION_NAME,
        'success': True,
        'function_result': json.dumps({'selected': True, 'function_name': function_name, 'plugin_name': ''}),
    }


NAMED_TELEMETRY = TELEMETRY_FUNCTION_RESULTS + [named()]


def assert_true(condition, message):
    if not condition:
        raise AssertionError(message)


def test_json_and_xml_use_the_named_action_rows():
    """A JSON or XML reply that names an action result is serialized from its rows."""
    print('Testing JSON/XML named rows...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    json_payload = build_structured_artifact_rows_payload('json', function_results=NAMED_TELEMETRY)
    xml_payload = build_structured_artifact_rows_payload('xml', function_results=NAMED_TELEMETRY)

    assert_true(json_payload is not None, 'Expected a JSON payload from authorized action rows.')
    assert_true(
        json_payload['row_count'] == len(TELEMETRY_ROWS),
        'Expected every authorized row in the JSON artifact.',
    )
    assert_true(json_payload['file_content'].lstrip().startswith('['), 'Expected a JSON array payload.')
    assert_true(xml_payload is not None, 'Expected an XML payload from authorized action rows.')
    assert_true(
        '<GeneratedRows>' in xml_payload['file_content'],
        'Expected the shared generated-rows XML root.',
    )
    assert_true(
        json_payload['passthrough_reason_code'] == 'named_action_result'
        and json_payload['row_source'] == 'structured function result',
        'Expected the named result to be the declared row source.',
    )


def test_earlier_turns_are_never_read_for_rows():
    """No format reaches back to rows an earlier turn gathered (from 1.0.90)."""
    print('Testing that no earlier turn is read...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    for builder in (build_structured_artifact_rows_payload, build_generated_file_export):
        assert_true(
            'prior_function_results_loader' not in inspect.signature(builder).parameters,
            f'{builder.__name__} still takes a loader for earlier turns.',
        )
    assert_true(
        build_structured_artifact_rows_payload('json', function_results=[]) is None,
        'Expected no JSON rows when nothing this turn was named.',
    )


def test_row_fallback_is_limited_to_structured_formats():
    """CSV, DOCX, and PDF keep their own renderers; the fallback must not claim them."""
    print('Testing structured row fallback scope...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    for output_format in ('csv', 'docx', 'pdf', '', None):
        assert_true(
            build_structured_artifact_rows_payload(output_format, function_results=NAMED_TELEMETRY) is None,
            f'Expected {output_format!r} to be handled by its own renderer.',
        )


def test_rows_are_never_chosen_without_a_name():
    """Action rows become JSON or XML only when named; the request's wording is not read."""
    print('Testing that unnamed rows are not chosen...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    assert_true(
        build_structured_artifact_rows_payload('json', function_results=TELEMETRY_FUNCTION_RESULTS) is None,
        'Expected action rows nobody named to stay out of the artifact.',
    )
    assert_true(
        build_structured_artifact_rows_payload(
            'json', function_results=TELEMETRY_FUNCTION_RESULTS + [named('list_events')],
        ) is None,
        'Expected a name the turn does not resolve to give no rows.',
    )


def test_clarification_turn_publishes_no_artifact_in_any_format():
    """A clarifying question must not publish a CSV, DOCX, or PDF."""
    print('Testing clarification gate across formats...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    for question in ('create a csv', 'create a word document', 'create a pdf'):
        assert_true(
            build_generated_file_export(
                question,
                CLARIFICATION_REPLY,
                function_results=TELEMETRY_FUNCTION_RESULTS,
            ) is None,
            f'Expected no artifact for a clarification turn on: {question}',
        )


def test_docx_and_pdf_still_publish_a_normal_answer():
    """The clarification gate must not suppress ordinary document requests."""
    print('Testing DOCX/PDF normal publication...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    for question in ('create a word document', 'create a pdf'):
        export_payload = build_generated_file_export(
            question,
            'Here is the summary of the retrieved samples.',
            function_results=TELEMETRY_FUNCTION_RESULTS,
        )
        assert_true(export_payload is not None, f'Expected an artifact for: {question}')
        assert_true(
            export_payload['row_count'] == 0,
            f'Expected no table rows nobody named for: {question}',
        )
        named_payload = build_generated_file_export(
            question,
            'Here is the summary of the retrieved samples.',
            function_results=NAMED_TELEMETRY,
        )
        assert_true(
            named_payload['row_count'] == len(TELEMETRY_ROWS),
            f'Expected the named rows to be embedded for: {question}',
        )


def test_docx_and_pdf_carry_the_named_result_reason_code():
    """A document built from a named result says so in its provenance."""
    print('Testing DOCX/PDF named-result reason code...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    export_payload = build_generated_file_export('create a word document', '', function_results=NAMED_TELEMETRY)

    assert_true(export_payload is not None, 'Expected a DOCX artifact from the named rows.')
    assert_true(
        export_payload['row_source'] == 'structured function result',
        'Expected the named result as the DOCX row source.',
    )
    assert_true(
        export_payload.get('passthrough_reason_code') == 'named_action_result',
        'Expected the named-result reason code on the DOCX artifact.',
    )


def test_docx_and_pdf_guidance_states_the_publication_contract():
    """DOCX and PDF must not be left able to claim they cannot create files."""
    print('Testing DOCX/PDF guidance parity...')
    assert_app_version_at_least(IMPLEMENTED_VERSION)

    for question in ('create a word document', 'create a pdf'):
        guidance = build_generated_file_output_guidance(question)
        assert_true(
            'attaches the file after generation' in guidance,
            f'Expected the publication contract in guidance for: {question}',
        )
        assert_true(
            'cannot create or attach files' in guidance,
            f'Expected the no-refusal rule in guidance for: {question}',
        )
        assert_true(
            'do not invent rows' in guidance,
            f'Expected the existing no-invented-rows rule to survive for: {question}',
        )
        assert_true(
            "The file's table rows are the rows you name, and only those" in guidance
            and 'GeneratedFile.use_action_result' in guidance,
            f'Expected the rows contract in guidance for: {question}',
        )


def run_tests() -> bool:
    tests = [
        test_json_and_xml_use_the_named_action_rows,
        test_earlier_turns_are_never_read_for_rows,
        test_row_fallback_is_limited_to_structured_formats,
        test_rows_are_never_chosen_without_a_name,
        test_clarification_turn_publishes_no_artifact_in_any_format,
        test_docx_and_pdf_still_publish_a_normal_answer,
        test_docx_and_pdf_carry_the_named_result_reason_code,
        test_docx_and_pdf_guidance_states_the_publication_contract,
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
