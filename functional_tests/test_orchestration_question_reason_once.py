# test_orchestration_question_reason_once.py
#!/usr/bin/env python3
"""
Functional test for one question per point in a turn.
Version: 1.0.232
Implemented in: 1.0.224

Run 24's TRE-14 asked a second question for the items after the first answer had said which
("the first five in the order your previous answer listed them"). This test ensures that every
planner question states its typed reason, that a question whose reason an answer of this turn
already has is refused with that answer as the finding, that a question of another reason is
still asked, that the refusal is logged with its reason code, and that an answered record keeps
the question's reason.
"""

import json
import logging
import os
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import pytest  # noqa: E402

from test_orchestration_document_planning_recovery import (  # noqa: E402,F401
    LEFT, modules, planning, proposal, real_http_harness, run_plan, source_runtime,
)
from test_support.versioning import assert_app_version_at_least  # noqa: E402


# TRE-14 turn 2's answer to its first question in run 24 (the run session's results file): the
# two items the form offered and the person's own words about the rest. Identifiers are the
# test set's own data.
TRE14_FORM_ONE_ANSWER = {
    'elicitation_id': 'ask_form_one', 'revision': 0,
    'question': 'Identify the five exact exception or transaction items to start with.',
    'action': 'accept', 'clarification_reason': 'conversation_target',
    'answer': {'item_ids': [
        'N7-PO11', 'N7-PO13', 'The first five exceptions in the order your previous answer listed them.',
    ]},
    'context': {},
}


def _question(reason, field='additional_item_ids'):
    return {
        'kind': 'elicitation', 'message': 'Provide the remaining three item identifiers.',
        **({'clarification_context': {'reason': reason, 'document_ids': []}} if reason else {}),
        'requested_schema': {
            'type': 'object',
            'properties': {field: {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1}},
            'required': [field],
        },
    }


def _guidance(planning):
    """What the planner was told after each refused reply, in order."""
    told = []
    for call in planning.harness.model_calls:
        messages = call.get('messages') if isinstance(call, dict) else None
        for message in messages or ():
            if message.get('role') == 'user' and 'Validation reason: question_reason' in str(message.get('content')):
                told.append(message['content'])
    return told


def test_second_question_of_an_answered_reason_is_refused_with_the_answer(planning, caplog):
    """TRE-14: the second question is refused, the planner is shown form 1's answer, and plans."""
    print("Testing a second question on an answered point...")
    assert_app_version_at_least("1.0.224")
    with caplog.at_level(logging.INFO, logger=planning.logger.name):
        kind, plan = run_plan(
            planning, [_question('conversation_target'), proposal([LEFT])],
            context_updates={'clarifications': [TRE14_FORM_ONE_ANSWER]},
        )
    assert kind == 'plan', kind
    assert len(planning.harness.model_calls) == 2
    told = _guidance(planning)
    assert len(told) == 1 and 'question_reason_already_answered' in told[0], told
    feedback = json.loads(told[0].split('What was refused, by name: ', 1)[1])
    assert feedback == {'reason': 'conversation_target', 'answered': [{
        'elicitation_id': 'ask_form_one', 'action': 'accept', 'answer': TRE14_FORM_ONE_ANSWER['answer'],
    }]}, feedback
    # One fixed message for every refusal by reason; the rule is in extra (from 1.0.232).
    refused = [record for record in caplog.records
               if str(getattr(record, 'sc_message', '')) == '[ORCHESTRATION_PLANNER] Refused a question by its typed reason.']
    assert refused, "The refusal must be logged"
    # Telemetry carries the reason code and rule, never the answer.
    assert getattr(refused[0], 'sc_reason', None) == 'conversation_target'
    assert getattr(refused[0], 'sc_validation_rule', None) == 'question_reason_already_answered'
    assert 'N7-PO11' not in json.dumps({k: str(v) for k, v in refused[0].__dict__.items() if k.startswith('sc_')})
    print("Test passed!")


def test_a_declined_answer_also_closes_its_point(planning):
    print("Testing a declined answer...")
    declined = {**TRE14_FORM_ONE_ANSWER, 'action': 'decline', 'answer': {}}
    kind, _plan = run_plan(
        planning, [_question('conversation_target'), proposal([LEFT])],
        context_updates={'clarifications': [declined]},
    )
    assert kind == 'plan'
    feedback = json.loads(_guidance(planning)[0].split('What was refused, by name: ', 1)[1])
    assert feedback['answered'] == [{'elicitation_id': 'ask_form_one', 'action': 'decline'}], feedback
    print("Test passed!")


@pytest.mark.parametrize('answered', [
    # Another reason is another point.
    {**TRE14_FORM_ONE_ANSWER, 'clarification_reason': 'user_intent'},
    # An answer saved before 1.0.224 has no reason and matches nothing.
    {key: value for key, value in TRE14_FORM_ONE_ANSWER.items() if key != 'clarification_reason'},
])
def test_a_question_of_another_reason_is_asked(planning, answered):
    print("Testing a question of another reason...")
    kind, question = run_plan(
        planning, [_question('conversation_target', field='item_ids')],
        context_updates={'clarifications': [answered]},
    )
    assert kind == 'elicitation', kind
    assert question['clarification_reason'] == 'conversation_target'
    assert _guidance(planning) == []
    print("Test passed!")


def test_a_question_without_a_reason_is_refused(planning):
    print("Testing a question without a typed reason...")
    kind, _plan = run_plan(planning, [_question(None), proposal([LEFT])])
    assert kind == 'plan'
    told = _guidance(planning)
    assert len(told) == 1 and 'question_reason_required' in told[0], told
    feedback = json.loads(told[0].split('What was refused, by name: ', 1)[1])
    assert 'conversation_target' in feedback['allowed_values']
    print("Test passed!")


def test_an_answered_record_keeps_the_question_reason(planning):
    print("Testing the answered record...")
    from functions_orchestration_context import answered_question_record

    question = {'elicitation_id': 'ask_1', 'revision': 0, 'message': 'Which items?',
                'clarification_reason': 'conversation_target'}
    record = answered_question_record(question, {'action': 'accept', 'content': {'a': ['x']}}, {})
    assert record['clarification_reason'] == 'conversation_target'
    assert 'clarification_reason' not in answered_question_record(
        {**question, 'clarification_reason': None}, {'action': 'accept', 'content': {}}, {},
    )
    print("Test passed!")
