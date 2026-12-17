# test_elicitation_shape_table.py
#!/usr/bin/env python3
"""
Functional test for the question shapes the server admits and how the page collects each one.
Version: 1.0.224
Implemented in: 1.0.224

Run 24's TRE-14 asked for exactly three free-text items on a control that collected two, and
the form could only be declined. This test ensures that every row of ``ELICITATION_SHAPES`` is
admitted by the server, drawn by the V2 page as the row's control, filled by that control to the
row's minimum without an error, and accepted by the server's answer check; that a minimum a
control cannot reach is refused before the question is shown; and that no field shape outside
the table is admitted.
"""

import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from test_support.app_stubs import stubbed_app_imports  # noqa: E402
from test_support.versioning import assert_app_version_at_least  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]
V2 = ROOT / "application" / "v2_ui"
VALUES = {
    'string': ['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo'],
    'number': [1.5, 2.5, 3.5, 4.5, 5.5],
    'integer': [1, 2, 3, 4, 5],
    'boolean': [True, False],
}
CANDIDATES = [
    {'kind': 'document', 'id': f'document-{index}', 'label': f'Report {index}',
     'scope': {'kind': 'personal', 'id': None, 'name': 'My workspace'}}
    for index in range(1, 6)
]
# TRE-14 turn 2's second question as saved in run 24 (the run session's browser log): one
# free-text list, exactly three items, one suggestion and the person's own answer.
TRE14_FORM_TWO = {
    'message': 'Provide the remaining three item identifiers.',
    'clarification_context': {'reason': 'conversation_target', 'document_ids': []},
    'requested_schema': {
        'type': 'object',
        'properties': {'additional_item_ids': {
            'type': 'array', 'items': {'type': 'string'}, 'minItems': 3, 'maxItems': 3,
        }},
        'required': ['additional_item_ids'],
    },
    'ui_hints': {'fields': {'additional_item_ids': {
        'input': 'choices', 'allow_custom': True,
        'choices': [{'value': 'Enter the three identifiers', 'label': 'Enter the three identifiers'}],
    }}},
}


def _field(row, *, minimum=None, maximum=None):
    """A planner-written field and its ui hint for one row of the table."""
    values = VALUES[row['item_type'] or row['type']]
    value_rules = {'type': row['item_type'] or row['type']}
    if row['closed']:
        value_rules['enum'] = list(values)
    if row['format']:
        value_rules['format'] = row['format']
    rules = {'type': 'array', 'items': value_rules} if row['type'] == 'array' else dict(value_rules)
    if minimum is not None:
        rules['minItems'] = minimum
    if maximum is not None:
        rules['maxItems'] = maximum
    hint = None
    if row['input'] == 'choices':
        offered = values if row['closed'] else values[:1]
        hint = {'input': 'choices', 'allow_custom': not row['closed'],
                'choices': [{'value': value, 'label': value} for value in offered]}
    elif row['input'] == 'files':
        hint = {'input': 'files', 'candidate_ids': [candidate['id'] for candidate in CANDIDATES]}
    return rules, hint


def _question(name, rules, hint):
    return {
        'message': 'One more detail.',
        'clarification_context': {'reason': 'user_intent', 'document_ids': []},
        'requested_schema': {'type': 'object', 'properties': {name: rules}, 'required': [name]},
        'ui_hints': {'fields': {name: hint}} if hint else {},
    }


def _cases(schema, shapes):
    """Every row at each minimum the test asks of it: ``(case, refused_rule)``."""
    cases = []
    for row in shapes.ELICITATION_SHAPES:
        bounds = [(None, None)] if row['type'] != 'array' else [(1, None), (1, 1), (3, 3), (3, None)]
        for minimum, maximum in bounds:
            rules, hint = _field(row, minimum=minimum, maximum=maximum)
            case_id = f"{row['shape']}:{minimum}:{maximum}"
            try:
                question = schema.normalize_elicitation(
                    _question('answer', rules, hint), run_id='run-1', candidate_references=CANDIDATES,
                )
            except schema.PlanValidationError as error:
                cases.append(({'case_id': case_id, 'row': row}, error.rule))
                continue
            cases.append(({
                'case_id': case_id, 'row': row, 'question': question, 'name': 'answer',
                'minimum': max(minimum or 0, 1),
            }, None))
    return cases


def _run_page(cases):
    """Fill each admitted case in the V2 page's answer builder; returns its outcome by case id."""
    npx = shutil.which("npx")
    assert npx, "The existing V2 Node toolchain is required."
    assert (V2 / "node_modules").is_dir(), "Restore the existing V2 dependencies before running this test."
    environment = dict(os.environ)
    environment["NODE_PATH"] = str(V2 / "node_modules")
    with tempfile.TemporaryDirectory(prefix="simplechat-shapes-") as directory:
        bundle = Path(directory) / "shapes.cjs"
        cases_in, outcomes_out = Path(directory) / "cases.json", Path(directory) / "outcomes.json"
        cases_in.write_text(json.dumps(cases), encoding="utf-8")
        built = subprocess.run(
            [npx, "--no-install", "esbuild", str(Path(__file__).with_suffix(".ts")),
             "--bundle", "--platform=node", "--format=cjs",
             "--define:import.meta.env={}", "--log-level=warning", f"--outfile={bundle}"],
            cwd=V2, env=environment, capture_output=True, text=True, shell=sys.platform == "win32",
        )
        assert built.returncode == 0, built.stdout + built.stderr
        checked = subprocess.run(
            ["node", str(bundle), str(cases_in), str(outcomes_out)],
            cwd=V2, env=environment, capture_output=True, text=True,
        )
        assert checked.returncode == 0, checked.stdout + checked.stderr
        return json.loads(outcomes_out.read_text(encoding="utf-8"))


def test_every_row_is_collected_by_the_page_at_its_minimum():
    """Each admitted row: the page draws its control, fills its minimum, and the server accepts it."""
    print("Testing every admitted question shape through the page...")
    assert_app_version_at_least("1.0.224")
    with stubbed_app_imports():
        import elicitation_shapes as shapes
        import functions_orchestration_schema as schema

        cases = _cases(schema, shapes)
        admitted = [case for case, refused in cases if refused is None]
        for case, refused in cases:
            if refused is None:
                continue
            row = case['row']
            # Only a closed list whose offered values are fewer than three is refused here.
            assert refused == shapes.ARRAY_MINIMUM_NOT_COLLECTABLE, (case['case_id'], refused)
            assert row['collects'] == shapes.ELICITATION_COLLECTS_OPTIONS, case['case_id']
        assert {case['row']['shape'] for case in admitted} == {
            row['shape'] for row in shapes.ELICITATION_SHAPES
        }, "Every row must be admitted at its smallest minimum"

        outcomes = _run_page(admitted)
        for case in admitted:
            outcome = outcomes[case['case_id']]
            assert outcome['kind'] == case['row']['control'], (case['case_id'], outcome['kind'])
            assert outcome['errors'] == {}, (case['case_id'], outcome['errors'])
            answer, errors = schema.validate_elicitation_response(case['question'], outcome['response'])
            assert errors == [], (case['case_id'], errors)
            value = answer['content'][case['name']]
            if case['row']['type'] == 'array':
                assert len(value) >= case['minimum'], (case['case_id'], value)
    print(f"Test passed! {len(admitted)} admitted cases collected by the page.")


def test_no_shape_outside_the_table_is_admitted():
    """The cross product of type, item type, enum, hint and format: a row or a refusal."""
    print("Testing that only table shapes are admitted...")
    with stubbed_app_imports():
        import elicitation_shapes as shapes
        import functions_orchestration_schema as schema

        reached = set()
        types = ['string', 'number', 'integer', 'boolean', 'array', 'object']
        for field_type, item_type, closed, input_kind, value_format in itertools.product(
            types, [None, *types], [False, True], [None, 'choices', 'files'], [None, 'time', 'date-time'],
        ):
            if (field_type == 'array') != (item_type is not None):
                continue
            value_type = item_type or field_type
            value_rules = {'type': value_type}
            if closed and value_type in VALUES:
                value_rules['enum'] = list(VALUES[value_type])
            if value_format:
                value_rules['format'] = value_format
            rules = {'type': 'array', 'items': value_rules} if field_type == 'array' else value_rules
            hint = None
            if input_kind == 'choices':
                hint = {'input': 'choices', 'allow_custom': not closed,
                        'choices': [{'value': str(value)} for value in VALUES.get(value_type, ['x'])]}
            elif input_kind == 'files':
                hint = {'input': 'files', 'candidate_ids': [CANDIDATES[0]['id']]}
            try:
                question = schema.normalize_elicitation(
                    _question('answer', rules, hint), run_id='run-1', candidate_references=CANDIDATES,
                )
            except schema.PlanValidationError:
                continue
            kept = question['requested_schema']['properties']['answer']
            row = shapes.shape_of(kept, (question['ui_hints'].get('fields') or {}).get('answer'))
            assert row is not None, ('admitted without a row', field_type, item_type, closed, input_kind, value_format)
            reached.add(row['shape'])
        assert reached == {row['shape'] for row in shapes.ELICITATION_SHAPES}, (
            "Every row must be reachable", sorted({row['shape'] for row in shapes.ELICITATION_SHAPES} - reached),
        )
    print("Test passed!")


def test_bounds_the_page_cannot_meet_are_refused_with_counts():
    """Contradicting bounds and a minimum above the offered values are refused, with counts."""
    print("Testing refused bounds...")
    with stubbed_app_imports():
        import elicitation_shapes as shapes
        import functions_orchestration_schema as schema

        refusals = {}
        for name, rules, hint in (
            ('contradicting', {'type': 'array', 'items': {'type': 'string'}, 'minItems': 3, 'maxItems': 2}, None),
            ('too_few_offered', {'type': 'array', 'items': {'type': 'string', 'enum': ['A', 'B']}, 'minItems': 3}, None),
            ('required_but_empty', {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 0}, None),
        ):
            try:
                schema.normalize_elicitation(_question(name, rules, hint), run_id='run-1')
            except schema.PlanValidationError as error:
                refusals[name] = (error.rule, error.diagnostics)
                continue
            raise AssertionError(f"{name} was admitted")
        assert refusals['contradicting'][0] == shapes.ARRAY_BOUNDS_CONTRADICT
        assert refusals['too_few_offered'][0] == shapes.ARRAY_MINIMUM_NOT_COLLECTABLE
        assert refusals['too_few_offered'][1]['collectable_count'] == 2
        assert refusals['too_few_offered'][1]['minimum'] == 3
        assert refusals['required_but_empty'][0] == shapes.ARRAY_BOUNDS_CONTRADICT
        for rule, detail in refusals.values():
            assert set(detail) == {'shape', 'minimum', 'maximum', 'collectable_count', 'field_index'}, detail
    print("Test passed!")


def test_tre14_form_two_is_collected_by_the_page():
    """Run 24's unanswerable form: admitted, and the page now collects its three items."""
    print("Testing TRE-14 form 2 from run 24...")
    with stubbed_app_imports():
        import functions_orchestration_schema as schema

        question = schema.normalize_elicitation(TRE14_FORM_TWO, run_id='run-1')
        assert question['clarification_reason'] == 'conversation_target'
        row = {'shape': 'several_suggested_or_own', 'control': 'suggestedMultiple', 'type': 'array'}
        case = {'case_id': 'tre14-form-2', 'row': row, 'question': question,
                'name': 'additional_item_ids', 'minimum': 3}
        outcome = _run_page([case])['tre14-form-2']
        assert outcome['errors'] == {}, outcome['errors']
        answer, errors = schema.validate_elicitation_response(question, outcome['response'])
        assert errors == [] and len(answer['content']['additional_item_ids']) == 3, (errors, answer)
    print("Test passed!")


if __name__ == "__main__":
    results = []
    for test in (
        test_every_row_is_collected_by_the_page_at_its_minimum,
        test_no_shape_outside_the_table_is_admitted,
        test_bounds_the_page_cannot_meet_are_refused_with_counts,
        test_tre14_form_two_is_collected_by_the_page,
    ):
        try:
            test()
            results.append(True)
        except Exception as error:
            print(f"Test failed: {error}")
            import traceback
            traceback.print_exc()
            results.append(False)
    sys.exit(0 if all(results) else 1)
